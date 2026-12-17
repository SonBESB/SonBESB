"""Especificacion de la bomba REQUERIDA por un sistema (sin elegir todavia una bomba comercial).

Calcula, a partir de la curva del sistema, lo que debe cumplir cualquier bomba candidata: punto de diseno, partida y corte
del presostato, altura a caudal cero, caudal maximo por velocidad y una curva de bomba REFERENCIAL.

Basado en el modulo ``bomba_requerida.py`` entregado por el usuario (metodo de su Rev. 0). Los supuestos de ese metodo se
conservan y se declaran como constantes, porque NO son leyes fisicas sino criterios de diseno:

* ``CUT_MARGIN_M``: el cierre minimo es el corte + 2 m (margen para que el presostato alcance el corte).
* ``REF_CLOSURE_EXTRA_M``: la curva referencial cierra 6 m sobre el corte (o en el maximo admisible).
* ``VSD_REF_FACTOR``: con variador (sin presostato) la curva referencial cierra a 1,3 x la altura de diseno.
* La curva referencial es H = H0 - k Q^2 (forma tipica de multietapa); NO es un modelo comercial.

Unidades: caudal en L/s, altura en m, potencia en kW.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

GRAVITY_M_S2 = 9.80665
CUT_MARGIN_M = 2.0
REF_CLOSURE_EXTRA_M = 6.0
VSD_REF_FACTOR = 1.3


def inside_diameter_m(outside_diameter_mm: float, wall_mm: float, fouling_per_wall_mm: float = 0.0) -> float:
    """DI libre = DE - 2 e - 2 incrustacion (la incrustacion reduce el diametro por ambas paredes)."""
    di = (outside_diameter_mm - 2.0 * wall_mm - 2.0 * fouling_per_wall_mm) / 1000.0
    if di <= 0:
        raise ValueError("El diametro interior resultante no es positivo: revisa diametro exterior, espesor e incrustacion.")
    return di


@dataclass(frozen=True)
class RequiredPumpSpec:
    design_flow_ls: float
    design_head_m: float  # altura de partida (punto de diseno)
    cut_head_m: float | None  # altura de corte del presostato (None con variador)
    shutoff_min_m: float | None  # cierre minimo para alcanzar el corte
    shutoff_max_m: float
    shutoff_ref_m: float  # cierre de la curva referencial
    curve_k: float  # H = shutoff_ref - k Q^2  (Q en L/s)
    cut_flow_ls: float | None
    max_flow_ls_by_velocity: float
    shaft_kw: float
    issues: tuple[str, ...]

    @property
    def feasible(self) -> bool:
        return not self.issues

    def reference_head_m(self, flow_ls: float) -> float:
        return self.shutoff_ref_m - self.curve_k * flow_ls**2


def required_pump_spec(
    design_flow_ls: float,
    design_head_m: float,
    pressure_switch_differential_m: float,
    max_shutoff_head_m: float,
    discharge_di_m: float,
    max_velocity_m_s: float,
    efficiency: float,
    density_kg_m3: float,
) -> RequiredPumpSpec:
    """Requisitos de la bomba. ``pressure_switch_differential_m`` = 0 significa variador (sin presostato)."""
    if design_flow_ls <= 0:
        raise ValueError("El caudal de diseno debe ser mayor que cero.")
    if not 0.0 < efficiency <= 1.0:
        raise ValueError("La eficiencia debe estar entre 0 y 100 %.")
    if discharge_di_m <= 0 or max_velocity_m_s <= 0:
        raise ValueError("El diametro interior y la velocidad maxima deben ser mayores que cero.")
    if pressure_switch_differential_m < 0:
        raise ValueError("El diferencial del presostato no puede ser negativo.")

    issues: list[str] = []
    has_switch = pressure_switch_differential_m > 0
    cut_head = design_head_m + pressure_switch_differential_m if has_switch else None
    shutoff_min = cut_head + CUT_MARGIN_M if has_switch else None
    if has_switch:
        shutoff_ref = min(cut_head + REF_CLOSURE_EXTRA_M, max_shutoff_head_m)
    else:
        shutoff_ref = design_head_m * VSD_REF_FACTOR

    if shutoff_ref <= design_head_m:
        # la curva referencial no baja desde el cierre hasta el punto de diseno: no existe bomba con esa restriccion
        issues.append(
            f"La altura maxima a caudal cero ({max_shutoff_head_m:g} m) no supera la altura de diseno ({design_head_m:.1f} m): "
            "ninguna bomba puede cumplir."
        )
        k = 0.0
    else:
        k = (shutoff_ref - design_head_m) / design_flow_ls**2

    cut_flow = None
    if has_switch and k > 0:
        cut_flow = math.sqrt(max(shutoff_ref - cut_head, 0.0) / k)
    if has_switch and shutoff_min > max_shutoff_head_m:
        issues.append(
            "No existe bomba que cumpla: el cierre minimo para alcanzar el corte supera el maximo admisible. "
            "Baja el diferencial, usa variador o una reductora."
        )

    area = math.pi * discharge_di_m**2 / 4.0
    max_flow_ls = max_velocity_m_s * area * 1000.0
    if max_flow_ls < design_flow_ls:
        issues.append(
            f"A {max_velocity_m_s:g} m/s la descarga solo admite {max_flow_ls:.2f} L/s, menos que el caudal de diseno "
            f"({design_flow_ls:.2f} L/s): aumenta el diametro o la velocidad permitida."
        )
    shaft_kw = density_kg_m3 * GRAVITY_M_S2 * (design_flow_ls / 1000.0) * design_head_m / efficiency / 1000.0
    return RequiredPumpSpec(
        design_flow_ls=design_flow_ls, design_head_m=design_head_m, cut_head_m=cut_head, shutoff_min_m=shutoff_min,
        shutoff_max_m=max_shutoff_head_m, shutoff_ref_m=shutoff_ref, curve_k=k, cut_flow_ls=cut_flow,
        max_flow_ls_by_velocity=max_flow_ls, shaft_kw=shaft_kw, issues=tuple(issues),
    )
