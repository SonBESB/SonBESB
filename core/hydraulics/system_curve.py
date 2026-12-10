"""Curva de sistema (carga estatica + friccion + singulares) para tramos
en serie.

Mismo modelo que PiezoCalc (tramos en serie, bomba al inicio, dos
depositos abiertos) pero cada punto de la curva se calcula con friccion
real (Colebrook-White + viscosidad real, ver friction.py) en vez de
Swamee-Jain con agua fija, y las perdidas singulares nunca quedan en 0
por defecto ni se aplican con un factor arbitrario silencioso.

PiezoCalc tambien ofrece un modo rapido para cuando todavia no se conoce
el detalle de accesorios: estimar las perdidas singulares como un % de
las perdidas por friccion del tramo, en vez de sumar K por pieza. Se
porta aqui como `PipeSegment.minor_loss_fraction` (None = modo
detallado por accesorio, el de siempre; un valor = modo porcentaje).
Es una estimacion gruesa de anteproyecto, no un calculo de accesorios
reales — se declara asi en la UI.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from core.hydraulics.friction import GRAVITY_M_S2, FlowRegime, colebrook_white, darcy_weisbach_head_loss_m, reynolds_number
from core.hydraulics.minor_losses import minor_loss_head_m, total_minor_loss_coefficient


def pressure_to_head_m(pressure_bar: float, density_kg_m3: float, g: float = GRAVITY_M_S2) -> float:
    """Convierte una presion (bar) a su carga equivalente (m) para una densidad dada."""
    return pressure_bar * 1e5 / (density_kg_m3 * g)


def pressure_boundary_head_m(
    available_bar: float, required_bar: float, density_kg_m3: float, g: float = GRAVITY_M_S2
) -> float:
    """Carga equivalente (m) que se suma al desnivel geometrico cuando el
    sistema no descarga a presion atmosferica en ambos extremos: p.ej. un
    tie-in a una red existente a `available_bar` que debe entregar a
    `required_bar` en el destino (una sala de proceso, un cabezal presurizado).

    Positivo exige mas carga a la bomba; negativo indica que la presion ya
    disponible en el origen cubre parte o toda la presion requerida en el
    destino. 0/0 (ambos extremos abiertos a la atmosfera) da 0, sin efecto
    sobre el desnivel.

    Esta suma (desnivel geometrico + esta carga) es valida como "desnivel
    efectivo" para resolver el punto de equilibrio bomba-sistema (ver
    evaluate_system/build_system_curve), pero NO debe reutilizarse como si
    fuera la elevacion real en un perfil de presion fisico: ese calculo
    necesita el desnivel geometrico y la presion de entrada por separado
    (ver pressure_to_head_m), nunca esta mezcla. Mezclarlos ahi hace que el
    perfil "ilustrativo" reporte presiones negativas espurias que no
    reflejan la instalacion real.
    """
    return pressure_to_head_m(required_bar, density_kg_m3, g) - pressure_to_head_m(available_bar, density_kg_m3, g)


def k_from_head_loss(head_loss_m: float, flow_m3_s: float, area_m2: float, g: float = 9.80665) -> float:
    """K equivalente de un equipo cuya ficha da la perdida de carga a un caudal de referencia.

    dH = K v^2 / (2 g) con v = Q/A  =>  K = 2 g dH A^2 / Q^2. Supone que la perdida crece con Q^2: es una aproximacion
    valida cerca del caudal de la ficha (un lecho de resina como el de un ablandador no es puramente cuadratico).
    """
    if flow_m3_s <= 0 or area_m2 <= 0:
        raise ValueError("El caudal de referencia y el area deben ser mayores que cero.")
    if head_loss_m < 0:
        raise ValueError("La perdida de carga no puede ser negativa.")
    return 2.0 * g * head_loss_m * area_m2**2 / flow_m3_s**2


@dataclass(frozen=True)
class PipeSegment:
    label: str
    length_m: float
    inside_diameter_mm: float
    roughness_mm: float
    fitting_counts: dict[str, int] = field(default_factory=dict)
    minor_loss_fraction: float | None = None
    # Equipos instalados en el tramo (ablandador, filtro, medidor...): (nombre, K). Se SUMAN a las perdidas
    # singulares, tanto en modo "detallar accesorios" como en modo "% de la friccion". Cada K esta referido a la
    # velocidad v = Q/A de ESTE tramo (con su diametro interior).
    equipment: tuple[tuple[str, float], ...] = ()

    @property
    def equipment_k(self) -> float:
        return sum(k for _, k in self.equipment)

    @property
    def inside_diameter_m(self) -> float:
        return self.inside_diameter_mm / 1000.0

    @property
    def roughness_m(self) -> float:
        return self.roughness_mm / 1000.0

    @property
    def area_m2(self) -> float:
        return math.pi * (self.inside_diameter_m**2) / 4.0

    @property
    def minor_loss_coefficient(self) -> float:
        return total_minor_loss_coefficient(self.fitting_counts)


def minor_fraction_from_loss(segment: "PipeSegment", loss_m: float, flow_m3_s: float, density_kg_m3: float, viscosity_pa_s: float) -> float:
    """Convierte una perdida singular conocida (m) a un caudal en la fraccion de la friccion del tramo a ese caudal.

    fraccion = loss / hf(Q_ref). La fraccion resultante se mantiene fija en el modo "% de la friccion": en otros caudales
    es una aproximacion buena en regimen turbulento (accesorios y friccion crecen de forma parecida, ~Q^2) y peor en regimen
    laminar o de transicion.
    """
    if flow_m3_s <= 0:
        raise ValueError("El caudal de referencia debe ser mayor que cero.")
    if loss_m < 0:
        raise ValueError("La perdida no puede ser negativa.")
    bare = replace(segment, fitting_counts={}, minor_loss_fraction=0.0, equipment=())
    hf = evaluate_segment(bare, flow_m3_s, density_kg_m3, viscosity_pa_s).friction_head_loss_m
    if hf <= 0:
        raise ValueError("La friccion del tramo a ese caudal es cero (longitud nula): no se puede expresar como % de la friccion.")
    return loss_m / hf


@dataclass(frozen=True)
class SegmentEvaluation:
    label: str
    flow_m3_s: float
    velocity_m_s: float
    reynolds: float
    regime: FlowRegime
    friction_factor: float
    friction_converged: bool
    friction_note: str
    friction_head_loss_m: float
    minor_head_loss_m: float  # accesorios + equipos (asi los totales y balances existentes siguen siendo correctos)
    equipment_head_loss_m: float = 0.0  # parte de minor_head_loss_m que corresponde a equipos (ablandador, filtro...)

    @property
    def total_head_loss_m(self) -> float:
        return self.friction_head_loss_m + self.minor_head_loss_m


def evaluate_segment(segment: PipeSegment, flow_m3_s: float, density_kg_m3: float, viscosity_pa_s: float) -> SegmentEvaluation:
    velocity = flow_m3_s / segment.area_m2
    reynolds = reynolds_number(velocity, segment.inside_diameter_m, density_kg_m3, viscosity_pa_s)
    friction = colebrook_white(reynolds, segment.roughness_m, segment.inside_diameter_m)
    hf = darcy_weisbach_head_loss_m(velocity, segment.inside_diameter_m, segment.length_m, friction.friction_factor)
    if segment.minor_loss_fraction is not None:
        hs = segment.minor_loss_fraction * hf
    else:
        hs = minor_loss_head_m(velocity, segment.minor_loss_coefficient)
    h_equipment = minor_loss_head_m(velocity, segment.equipment_k)
    hs += h_equipment
    return SegmentEvaluation(
        label=segment.label,
        flow_m3_s=flow_m3_s,
        velocity_m_s=velocity,
        reynolds=reynolds,
        regime=friction.regime,
        friction_factor=friction.friction_factor,
        friction_converged=friction.converged,
        friction_note=friction.note,
        friction_head_loss_m=hf,
        minor_head_loss_m=hs,
        equipment_head_loss_m=h_equipment,
    )


@dataclass(frozen=True)
class SystemPoint:
    flow_m3_s: float
    static_head_m: float
    total_head_m: float
    segment_evaluations: tuple[SegmentEvaluation, ...]


def evaluate_system(
    segments: list[PipeSegment],
    flow_m3_s: float,
    static_head_m: float,
    density_kg_m3: float,
    viscosity_pa_s: float,
) -> SystemPoint:
    evaluations = tuple(evaluate_segment(seg, flow_m3_s, density_kg_m3, viscosity_pa_s) for seg in segments)
    total_head = static_head_m + sum(e.total_head_loss_m for e in evaluations)
    return SystemPoint(
        flow_m3_s=flow_m3_s, static_head_m=static_head_m, total_head_m=total_head, segment_evaluations=evaluations
    )


def build_system_curve(
    segments: list[PipeSegment],
    static_head_m: float,
    density_kg_m3: float,
    viscosity_pa_s: float,
    flow_range_m3_s: list[float],
) -> list[SystemPoint]:
    """Evalua la curva de sistema en cada Q de flow_range_m3_s.

    Q=0 se salta (velocidad indefinida en la formula de friccion) y se
    reemplaza por el punto (0, static_head_m) directamente — sin friccion
    a caudal nulo, coherente con la fisica del problema.
    """
    points: list[SystemPoint] = []
    for q in flow_range_m3_s:
        if q <= 0:
            points.append(SystemPoint(flow_m3_s=0.0, static_head_m=static_head_m, total_head_m=static_head_m, segment_evaluations=()))
            continue
        points.append(evaluate_system(segments, q, static_head_m, density_kg_m3, viscosity_pa_s))
    return points
