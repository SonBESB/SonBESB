"""Catalogo de bombas normalizadas (VOGT serie N / NM) y selector contra la curva del sistema.

Los datos viven en ``data_sources/pump_catalog/vogt_serie_n_nm.json`` y se generaron con
``tools/extract_vogt_catalog.py`` a partir del trazo vectorial del PDF del fabricante. Ese archivo
declara su fuente, sus condiciones (agua a 20 C, 1000 kg/m3) y su estado de revision: son datos
digitalizados, pendientes de revision humana, no la curva certificada.

Decisiones de diseno (cada una evita un error de seleccion):

* Los puntos cubren solo el tramo grueso de cada curva = rango de funcionamiento RECOMENDADO por el
  fabricante (catalogo, pagina 34). El punto de operacion se busca unicamente dentro de ese rango, donde
  hay datos reales. Si el sistema cruza fuera de el no se extrapola un polinomio: se informa que no
  hay punto de operacion recomendado.
* La eficiencia por punto se deriva de P2 (eta = rho g Q H / P2) con las curvas a densidad 1000. Como
  eta es propiedad de la bomba, la potencia para otra densidad se recalcula con rho real
  (P = rho g Q H / eta), no se copia la P2 del catalogo.
* La curva de cada rodete se interpola linealmente entre sus puntos reales (sin ajuste polinomial).
* Un rodete sin curva de potencia validada entrega Q y H pero NO potencia: no se inventa una eficiencia.
  (Un modelo puede tener potencia validada solo para algunos de sus rodetes.)
* Las curvas son de agua limpia a 20 C y 1 cSt: para liquidos viscosos hay que corregir H, Q y eta; aqui
  no se hace y se advierte.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Callable

from core.hydraulics.operating_point import solve_operating_point

CATALOG_DIR = Path(__file__).resolve().parents[2] / "data_sources" / "pump_catalog"
CATALOG_PATH = CATALOG_DIR / "vogt_serie_n_nm.json"  # compatibilidad: catalogo original
GRAVITY_M_S2 = 9.80665
NPSH_SAFETY_MARGIN_M = 0.5  # el catalogo pide al menos 0,5 m (pagina 33)

# Catalogo VOGT, pagina 19: "Margenes de seguridad segun ISO 5199" -> (potencia de bomba necesaria hasta [kW], motor [kW])
ISO5199_MOTOR_TABLE: tuple[tuple[float, float], ...] = (
    (0.18, 0.25), (0.27, 0.37), (0.40, 0.55), (0.55, 0.75), (0.81, 1.1), (1.1, 1.5), (1.7, 2.2), (2.3, 3.0),
    (3.2, 4.0), (4.3, 5.5), (6.1, 7.5), (9.1, 11.0), (12.8, 15.0), (15.9, 18.5), (19.0, 22.0), (26.0, 30.0),
    (32.5, 37.0), (40.0, 45.0), (49.0, 55.0), (68.0, 75.0), (81.0, 90.0), (100.0, 110.0), (120.0, 132.0),
    (145.0, 160.0), (181.0, 200.0), (227.0, 250.0), (286.0, 315.0), (322.0, 355.0), (364.0, 400.0),
)


def suggested_motor_kw(shaft_power_kw: float) -> float | None:
    """Motor normalizado sugerido (ISO 5199) para una potencia al eje; None si excede la tabla."""
    for pump_up_to, motor in ISO5199_MOTOR_TABLE:
        if shaft_power_kw <= pump_up_to + 1e-9:
            return motor
    return None


@dataclass(frozen=True)
class CatalogPoint:
    q_m3_h: float
    h_m: float
    p2_kw: float | None = None
    eta: float | None = None  # fraccion 0-1, derivada de P2

    @property
    def q_l_s(self) -> float:
        return self.q_m3_h / 3.6


@dataclass(frozen=True)
class CatalogImpeller:
    label: str  # "/140" (VOGT) o "A" (Calpeda)
    diameter_mm: int | None
    recommended_range_m3_h: tuple[float, float]
    points: tuple[CatalogPoint, ...]
    shutoff_head_m: float | None = None  # altura a Q = 0 impresa en el catalogo (si la trae)
    motor_kw: float | None = None  # motor del fabricante para ese rodete (si el catalogo lo indica)

    @property
    def display(self) -> str:
        if self.label.startswith("/"):
            return f"{self.label[1:]} mm"
        return f"{self.label} (Ø{self.diameter_mm} mm)" if self.diameter_mm else f"rodete {self.label}"

    @property
    def eta_points(self) -> tuple[CatalogPoint, ...]:
        return tuple(p for p in self.points if p.eta is not None)

    @property
    def has_efficiency(self) -> bool:
        return len(self.eta_points) >= 3

    def efficiency_at(self, q_m3_h: float) -> float | None:
        """Eficiencia (0-1) interpolada SOLO donde el catalogo la define; None fuera de ese tramo."""
        pts = self.eta_points
        if len(pts) < 3 or not (pts[0].q_m3_h - 1e-9 <= q_m3_h <= pts[-1].q_m3_h + 1e-9):
            return None
        return _interp([p.q_m3_h for p in pts], [p.eta for p in pts], q_m3_h)

    @property
    def best_efficiency(self) -> float | None:
        return max((p.eta for p in self.eta_points), default=None)


@dataclass(frozen=True)
class CatalogModel:
    model: str
    series: str
    rpm: int
    poles: int | None
    page: int
    status: str  # "completo" | "solo_curva_H"
    warnings: tuple[str, ...]
    impellers: tuple[CatalogImpeller, ...]
    npsh: tuple[tuple[float, float], ...]  # (Q m3/h, NPSH m)
    manufacturer: str = "VOGT"

    @property
    def key(self) -> str:
        return f"{self.model} · {self.rpm} rpm"

    @property
    def full_key(self) -> str:
        return f"{self.manufacturer} {self.model} · {self.rpm} rpm"


@dataclass(frozen=True)
class Catalog:
    sources: tuple[dict, ...]
    models: tuple[CatalogModel, ...]
    pending_pages: tuple[dict, ...]

    @property
    def source(self) -> dict:  # compatibilidad: primera fuente
        return self.sources[0]

    @property
    def manufacturers(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(m.manufacturer for m in self.models))


def _load_one(path: Path) -> tuple[dict, list[CatalogModel], list[dict]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    maker = raw["fuente"].get("fabricante", "VOGT")
    models = []
    for m in raw["modelos"]:
        impellers = tuple(
            CatalogImpeller(
                label=r["etiqueta"], diameter_mm=r.get("diametro_mm"), recommended_range_m3_h=tuple(r["rango_recomendado_m3_h"]),
                points=tuple(
                    CatalogPoint(p["q_m3_h"], p["h_m"], p.get("p2_kw"), (p["eta_pct"] / 100.0) if p.get("eta_pct") is not None else None)
                    for p in r["puntos"]
                ),
                shutoff_head_m=r.get("cierre_h_m"), motor_kw=r.get("motor_kw"),
            )
            for r in m["rodetes"]
        )
        models.append(
            CatalogModel(
                model=m["modelo"], series=m["serie"], rpm=m["rpm"], poles=m.get("polos"), page=m["pagina"], status=m["estado"],
                warnings=tuple(m.get("avisos", [])), impellers=impellers,
                npsh=tuple((p["q_m3_h"], p["npsh_m"]) for p in m.get("npsh", [])), manufacturer=maker,
            )
        )
    pending = [dict(p, fabricante=maker) for p in raw.get("paginas_pendientes", [])]
    return raw["fuente"], models, pending


@lru_cache(maxsize=2)
def load_catalog(path: str | None = None) -> Catalog:
    """Carga un catalogo (``path``) o todos los JSON de data_sources/pump_catalog."""
    files = [Path(path)] if path else sorted(CATALOG_DIR.glob("*.json"))
    sources, models, pending = [], [], []
    for f in files:
        src, mods, pend = _load_one(f)
        sources.append(src)
        models.extend(mods)
        pending.extend(pend)
    return Catalog(sources=tuple(sources), models=tuple(models), pending_pages=tuple(pending))


def _interp(xs: list[float], ys: list[float], x: float) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    for i in range(1, len(xs)):
        if x <= xs[i]:
            return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / (xs[i] - xs[i - 1])
    return ys[-1]


def npsh_required_m(model: CatalogModel, q_m3_h: float) -> float | None:
    """NPSH requerido del modelo al caudal dado (curva unica del catalogo; sumar >= 0,5 m de margen)."""
    if not model.npsh:
        return None
    return _interp([q for q, _ in model.npsh], [n for _, n in model.npsh], q_m3_h)


@dataclass(frozen=True)
class SelectionRow:
    model: CatalogModel
    impeller: CatalogImpeller
    flow_m3_s: float
    head_m: float
    efficiency: float | None
    shaft_kw: float | None
    electrical_kw: float | None
    motor_kw: float | None  # motor normalizado SUGERIDO (ISO 5199) para la potencia al eje calculada
    npsh_required_m: float | None
    flow_excess_pct: float | None  # (Q operacion - Q requerido) / Q requerido
    efficiency_vs_best: float | None  # eta en el punto / eta maxima de la curva de ese rodete
    warnings: tuple[str, ...] = ()
    catalog_motor_kw: float | None = None  # motor que el fabricante indica para ese rodete

    @property
    def flow_l_s(self) -> float:
        return self.flow_m3_s * 1000.0


@dataclass(frozen=True)
class SelectionResult:
    rows: tuple[SelectionRow, ...]
    discarded: dict = field(default_factory=dict)  # motivo -> cantidad


def operating_point_in_range(impeller: CatalogImpeller, system_head_fn: Callable[[float], float]):
    """Cruce con el sistema DENTRO del rango recomendado, o (None, motivo).

    La curva de la bomba se interpola linealmente entre los puntos del catalogo (14 por rodete): no se ajusta un
    polinomio, porque algunas curvas con "joroba" (p. ej. 32-250) se desvian hasta ~3 % de un cubico.
    """
    q = [p.q_m3_h / 3600.0 for p in impeller.points]
    h = [p.h_m for p in impeller.points]

    def pump_head(flow_m3_s: float) -> float:
        return _interp(q, h, flow_m3_s)

    op = solve_operating_point(pump_head, system_head_fn, q_min=q[0], q_max=q[-1])
    if op.found:
        return op, None
    margin_lo = pump_head(q[0]) - system_head_fn(q[0])
    return None, ("sobrada" if margin_lo > 0 else "corta")


def select_pumps(
    catalog: Catalog,
    system_head_fn: Callable[[float], float],
    density_kg_m3: float,
    design_flow_m3_s: float | None = None,
    motor_efficiency: float = 0.92,
    series: str | None = None,
    rpms: tuple[int, ...] | None = None,
    include_partial: bool = True,
    manufacturers: tuple[str, ...] | None = None,
) -> SelectionResult:
    """Evalua cada rodete del catalogo contra la curva del sistema.

    Devuelve solo los que tienen punto de operacion dentro del rango recomendado; si hay caudal
    requerido, ademas deben entregar al menos ese caudal. ``discarded`` cuenta por motivo lo que
    quedo fuera (para que el usuario sepa que se filtro y por que).
    """
    rows: list[SelectionRow] = []
    discarded = {"sin cruce en el rango recomendado (bomba sobrada: entrega mas que el sistema pide)": 0,
                 "sin cruce en el rango recomendado (bomba corta: no alcanza la altura requerida)": 0,
                 "entrega menos que el caudal requerido": 0}
    for model in catalog.models:
        if series and model.series != series:
            continue
        if manufacturers and model.manufacturer not in manufacturers:
            continue
        if rpms and model.rpm not in rpms:
            continue
        for imp in model.impellers:
            if not include_partial and not imp.has_efficiency:
                continue  # "solo con potencia validada": se decide por rodete (un modelo puede tener solo algunos)
            op, reason = operating_point_in_range(imp, system_head_fn)
            if op is None:
                key = ("sin cruce en el rango recomendado (bomba sobrada: entrega mas que el sistema pide)" if reason == "sobrada"
                       else "sin cruce en el rango recomendado (bomba corta: no alcanza la altura requerida)")
                discarded[key] += 1
                continue
            q_m3_s = op.flow_m3_s
            if design_flow_m3_s is not None and q_m3_s < design_flow_m3_s * (1.0 - 1e-9):
                discarded["entrega menos que el caudal requerido"] += 1
                continue
            eta = best = shaft = electrical = motor = None
            warnings: list[str] = []
            if imp.has_efficiency:
                eta = imp.efficiency_at(q_m3_s * 3600.0)
                if eta is None:
                    warnings.append("El punto de operacion cae fuera del tramo con eficiencia del catalogo: no se calcula potencia.")
                else:
                    best = eta / imp.best_efficiency
                    shaft = density_kg_m3 * GRAVITY_M_S2 * q_m3_s * op.head_m / eta / 1000.0
                    electrical = shaft / motor_efficiency
                    motor = suggested_motor_kw(shaft)
                    if best < 0.85:
                        warnings.append(f"Opera al {best * 100:.0f} % de la eficiencia maxima de su curva.")
                    if imp.motor_kw and shaft > imp.motor_kw + 1e-9:
                        warnings.append(
                            f"La potencia al eje ({shaft:.2f} kW) SUPERA el motor que el fabricante indica para este rodete ({imp.motor_kw:g} kW)."
                        )
            else:
                warnings.append("Sin curva de potencia validada para este rodete: no se calcula potencia ni eficiencia.")
            if model.status != "completo":
                pass  # el aviso ya viene en model.warnings
            rows.append(
                SelectionRow(
                    model=model, impeller=imp, flow_m3_s=q_m3_s, head_m=op.head_m, efficiency=eta, shaft_kw=shaft,
                    electrical_kw=electrical, motor_kw=motor, npsh_required_m=npsh_required_m(model, q_m3_s * 3600.0),
                    flow_excess_pct=((q_m3_s / design_flow_m3_s - 1.0) * 100.0) if design_flow_m3_s else None,
                    efficiency_vs_best=best, warnings=tuple(warnings), catalog_motor_kw=imp.motor_kw,
                )
            )
    rows.sort(key=lambda r: (r.electrical_kw is None, r.electrical_kw if r.electrical_kw is not None else r.flow_m3_s))
    return SelectionResult(rows=tuple(rows), discarded=discarded)


def to_pump_points(impeller: CatalogImpeller) -> list[dict]:
    """Filas Q (L/s), H (m), eta (%) para la tabla de curva de la aplicacion.

    La aplicacion exige eta en TODOS los puntos o en ninguno: si el rodete tiene eficiencia solo en parte de
    sus puntos (le falta el de menor caudal), se entregan solo los puntos que la tienen. Si el catalogo trae la
    altura de cierre (Q = 0) y el rodete no tiene eficiencia, se antepone: asi la altura de cierre de la
    comprobacion de presion es un dato del fabricante y no una extrapolacion.
    """
    use_eta = impeller.has_efficiency
    pts = impeller.eta_points if use_eta else impeller.points
    rows = [
        {"Q (L/s)": round(p.q_l_s, 3), "H (m)": round(p.h_m, 2), "eta (%)": round(p.eta * 100.0, 1) if use_eta else 0.0}
        for p in pts
    ]
    if not use_eta and impeller.shutoff_head_m is not None:
        rows.insert(0, {"Q (L/s)": 0.0, "H (m)": round(impeller.shutoff_head_m, 2), "eta (%)": 0.0})
    return rows
