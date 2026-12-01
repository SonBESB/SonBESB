"""Comparacion de bombas candidatas contra la MISMA curva del sistema.

Cada candidata trae su propia curva Q-H (y opcionalmente eficiencia por
punto), su ajuste polinomial, su velocidad nominal y una lista opcional de
velocidades alternativas (VDF). Para cada (bomba, velocidad) se resuelve el
punto de operacion con el mismo `solve_operating_point` y las mismas leyes
de afinidad (`scale_by_affinity`) que el resto de la aplicacion; aqui no hay
formulas hidraulicas nuevas, solo orquestacion y banderas de advertencia.

Banderas que se calculan (y por que importan para elegir equipo):

* ``extrapolated``: el punto de operacion cae fuera del rango Q de los datos
  ingresados (con la velocidad ya escalada). El ajuste polinomial no es una
  medicion fuera de ese rango, asi que ese resultado NO debe usarse para
  comprar.
* ``efficiency_vs_best``: eficiencia en el punto / eficiencia maxima de la
  curva (solo si la curva trae eficiencia por punto). Un valor bajo indica
  que la bomba opera lejos de su mejor punto.
* ``status``: texto explicito; si no hay interseccion se dice por que, nunca
  se inventa un caudal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from core.hydraulics.affinity import PumpCurve, scale_by_affinity, twin_parallel, twin_series
from core.hydraulics.curve_fit import PolynomialFit, fit_polynomial
from core.hydraulics.operating_point import explain_no_intersection, solve_operating_point
from core.hydraulics.power import compute_power

MAX_CANDIDATES = 5
MAX_EXTRA_SPEEDS = 3
# Por debajo de esta fraccion de la eficiencia maxima de la curva se avisa.
LOW_EFFICIENCY_FRACTION = 0.75


@dataclass(frozen=True)
class PumpCandidate:
    name: str
    curve: PumpCurve  # una bomba, a velocidad nominal
    degree: int
    motor_efficiency: float  # 0-1
    flat_efficiency: float | None = None  # 0-1; solo si la curva no trae eta por punto
    nominal_rpm: float | None = None
    extra_rpms: tuple[float, ...] = ()
    n_parallel: int = 1
    n_series: int = 1


@dataclass(frozen=True)
class ScenarioResult:
    pump: str
    scenario: str
    rpm: float | None
    speed_ratio: float
    found: bool
    status: str
    flow_m3_s: float | None = None
    head_m: float | None = None
    efficiency: float | None = None
    hydraulic_w: float | None = None
    shaft_w: float | None = None
    electrical_w: float | None = None
    extrapolated: bool = False
    efficiency_vs_best: float | None = None
    fit: PolynomialFit | None = field(default=None, compare=False)
    q_data_max_m3_s: float | None = None
    warnings: tuple[str, ...] = ()


def _scenarios(candidate: PumpCandidate) -> list[tuple[str, float, float | None]]:
    """[(etiqueta, phi, rpm)] — nominal primero."""
    out: list[tuple[str, float, float | None]] = [("Nominal", 1.0, candidate.nominal_rpm)]
    if candidate.extra_rpms:
        if not candidate.nominal_rpm or candidate.nominal_rpm <= 0:
            raise ValueError(f"{candidate.name}: para usar velocidades alternativas indica la velocidad nominal (rpm).")
        for rpm in candidate.extra_rpms:
            if rpm <= 0:
                raise ValueError(f"{candidate.name}: la velocidad debe ser mayor que cero (recibido {rpm:g} rpm).")
            out.append((f"{rpm:g} rpm", rpm / candidate.nominal_rpm, rpm))
    return out


def _build_curve(candidate: PumpCandidate, phi: float, label: str) -> PumpCurve:
    curve = candidate.curve
    if phi != 1.0:
        curve = scale_by_affinity(curve, phi, label=label)
    if candidate.n_parallel > 1:
        curve = twin_parallel(curve, candidate.n_parallel, label=label)
    if candidate.n_series > 1:
        curve = twin_series(curve, candidate.n_series, label=label)
    return PumpCurve(points=curve.points, label=label)


def evaluate_candidate(
    candidate: PumpCandidate,
    system_head_fn: Callable[[float], float],
    density_kg_m3: float,
) -> list[ScenarioResult]:
    """Punto de operacion de una candidata en cada velocidad."""
    results: list[ScenarioResult] = []
    for label, phi, rpm in _scenarios(candidate):
        curve = _build_curve(candidate, phi, label)
        q_pts = [p.flow_m3_s for p in curve.points]
        h_pts = [p.head_m for p in curve.points]
        try:
            fit = fit_polynomial(q_pts, h_pts, candidate.degree)
        except ValueError as exc:
            results.append(ScenarioResult(candidate.name, label, rpm, phi, False, f"CURVA INVALIDA: {exc}"))
            continue

        q_bound = max(q_pts) * 1.2
        op = solve_operating_point(fit.evaluate, system_head_fn, q_min=0.0, q_max=q_bound)
        if not op.found:
            results.append(
                ScenarioResult(
                    candidate.name, label, rpm, phi, False,
                    "SIN INTERSECCION: " + explain_no_intersection(fit.evaluate(0.0), system_head_fn(0.0), q_bound * 1000.0),
                    fit=fit, q_data_max_m3_s=max(q_pts),
                )
            )
            continue

        eta_pts = [p.efficiency for p in curve.points]
        has_eta_curve = all(e is not None for e in eta_pts)
        warnings: list[str] = []
        efficiency_vs_best: float | None = None
        if has_eta_curve:
            ordered = sorted(zip(q_pts, eta_pts))
            eta = _interp([a for a, _ in ordered], [b for _, b in ordered], op.flow_m3_s)
            best = max(eta_pts)
            if best and best > 0:
                efficiency_vs_best = eta / best
        elif candidate.flat_efficiency is not None:
            eta = candidate.flat_efficiency
        else:
            results.append(
                ScenarioResult(
                    candidate.name, label, rpm, phi, False,
                    "SIN EFICIENCIA: ingresa eta para todos los puntos o una eficiencia constante.",
                    fit=fit, q_data_max_m3_s=max(q_pts),
                )
            )
            continue

        if not (0.0 < eta <= 1.0):
            results.append(
                ScenarioResult(
                    candidate.name, label, rpm, phi, False,
                    f"EFICIENCIA NO VALIDA en el punto de operacion ({eta * 100:.1f} %): "
                    "revisa la columna eta de la curva.",
                    flow_m3_s=op.flow_m3_s, head_m=op.head_m, fit=fit, q_data_max_m3_s=max(q_pts),
                )
            )
            continue

        power = compute_power(density_kg_m3, op.flow_m3_s, op.head_m, eta, candidate.motor_efficiency)

        q_lo, q_hi = min(q_pts), max(q_pts)
        extrapolated = not (q_lo - 1e-12 <= op.flow_m3_s <= q_hi + 1e-12)
        if extrapolated:
            warnings.append(
                "Punto de operacion FUERA del rango Q de los datos de la bomba (extrapolacion del ajuste): "
                "no usar para seleccion sin la curva del fabricante en ese rango."
            )
        if efficiency_vs_best is not None and efficiency_vs_best < LOW_EFFICIENCY_FRACTION:
            warnings.append(
                f"Opera al {efficiency_vs_best * 100:.0f} % de la eficiencia maxima de su curva (lejos del mejor punto)."
            )
        results.append(
            ScenarioResult(
                candidate.name, label, rpm, phi, True,
                "equilibrio" if not warnings else "equilibrio con advertencias",
                flow_m3_s=op.flow_m3_s, head_m=op.head_m, efficiency=eta,
                hydraulic_w=power.hydraulic_power_w, shaft_w=power.shaft_power_w,
                electrical_w=power.electrical_power_w, extrapolated=extrapolated,
                efficiency_vs_best=efficiency_vs_best, fit=fit, q_data_max_m3_s=q_hi,
                warnings=tuple(warnings),
            )
        )
    return results


def compare_candidates(
    candidates: list[PumpCandidate],
    system_head_fn: Callable[[float], float],
    density_kg_m3: float,
) -> list[ScenarioResult]:
    """Evalua todas las candidatas; mantiene el orden de entrada."""
    if len(candidates) > MAX_CANDIDATES:
        raise ValueError(f"Maximo {MAX_CANDIDATES} bombas por comparacion (recibidas {len(candidates)}).")
    names = [c.name.strip() for c in candidates]
    if len(set(names)) != len(names) or any(not n for n in names):
        raise ValueError("Cada bomba necesita un nombre distinto y no vacio.")
    out: list[ScenarioResult] = []
    for candidate in candidates:
        out.extend(evaluate_candidate(candidate, system_head_fn, density_kg_m3))
    return out


def lowest_power_index(results: list[ScenarioResult], design_flow_m3_s: float | None = None, tol: float = 0.0) -> int | None:
    """Indice del resultado valido (sin extrapolar) de menor potencia electrica.

    Con ``design_flow_m3_s`` solo compite lo que entrega al menos ese caudal
    (menos ``tol`` relativo): comparar potencia entre bombas que entregan
    caudales muy distintos no es una comparacion justa.
    """
    best: int | None = None
    for i, r in enumerate(results):
        if not r.found or r.extrapolated or r.electrical_w is None:
            continue
        if design_flow_m3_s is not None and r.flow_m3_s < design_flow_m3_s * (1.0 - tol):
            continue
        if best is None or r.electrical_w < results[best].electrical_w:
            best = i
    return best


def _interp(xs: list[float], ys: list[float], x: float) -> float:
    """Interpolacion lineal con extremo constante fuera del rango (igual que numpy.interp)."""
    if x <= xs[0]:
        return float(ys[0])
    if x >= xs[-1]:
        return float(ys[-1])
    for i in range(1, len(xs)):
        if x <= xs[i]:
            x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
            return float(y0 + (y1 - y0) * (x - x0) / (x1 - x0)) if x1 != x0 else float(y0)
    return float(ys[-1])
