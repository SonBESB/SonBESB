"""Comparacion de bombas candidatas contra una misma curva del sistema.

Oraculo independiente: con bomba H = a - b*Q^2 y sistema H = Hs + k*Q^2 el
punto de operacion tiene solucion cerrada Q = sqrt((a-Hs)/(b+k)). Con
afinidad (phi) la bomba pasa a H = phi^2*a - b*Q^2, y con n bombas identicas
en paralelo a H = a - b*(Q/n)^2. Esos valores esperados se calculan aqui a
mano, sin llamar a ningun modulo de core.hydraulics.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from core.hydraulics.affinity import PumpCurve, PumpCurvePoint
from core.hydraulics.curve_fit import fit_polynomial
from core.hydraulics.operating_point import solve_operating_point
from core.hydraulics.power import compute_power
from core.hydraulics.pump_comparison import (
    MAX_CANDIDATES,
    PumpCandidate,
    compare_candidates,
    evaluate_candidate,
    lowest_power_index,
)
from core.hydraulics.system_curve import PipeSegment, build_system_curve

G = 9.80665
RHO = 998.2
HS, K = 12.0, 3.0e5  # sistema: H = 12 + 3e5 * Q^2  (Q en m3/s)


def _system(q: float) -> float:
    return HS + K * q**2


def _quadratic_curve(a: float, b: float, q_max: float, n: int = 6, eta=None, label="p") -> PumpCurve:
    qs = np.linspace(0.0, q_max, n)
    return PumpCurve(
        points=tuple(
            PumpCurvePoint(flow_m3_s=float(q), head_m=a - b * float(q) ** 2, efficiency=(eta(float(q)) if eta else None))
            for q in qs
        ),
        label=label,
    )


def _candidate(name, a, b, q_max, **kw) -> PumpCandidate:
    kw.setdefault("degree", 2)
    kw.setdefault("motor_efficiency", 0.9)
    kw.setdefault("flat_efficiency", 0.7)
    return PumpCandidate(name=name, curve=_quadratic_curve(a, b, q_max, label=name), **kw)


def test_two_different_pumps_match_closed_form_solution():
    pumps = [_candidate("A", 40.0, 8.0e5, 0.02), _candidate("B", 55.0, 2.0e5, 0.03)]
    res = compare_candidates(pumps, _system, RHO)
    assert [r.pump for r in res] == ["A", "B"]
    for r, (a, b) in zip(res, [(40.0, 8.0e5), (55.0, 2.0e5)]):
        q_expected = math.sqrt((a - HS) / (b + K))
        assert r.found
        assert r.flow_m3_s == pytest.approx(q_expected, rel=1e-4)
        # la biseccion existente corta a 1e-6 m3/s (~1e-4 relativo en Q): tolerancia del solver, no de la formula
        assert r.head_m == pytest.approx(HS + K * q_expected**2, rel=1e-3)


def test_electrical_power_matches_manual_formula():
    p = _candidate("A", 40.0, 8.0e5, 0.02, flat_efficiency=0.72, motor_efficiency=0.93)
    r = evaluate_candidate(p, _system, RHO)[0]
    q = math.sqrt((40.0 - HS) / (8.0e5 + K))
    h = HS + K * q**2
    assert r.electrical_w == pytest.approx(RHO * G * q * h / (0.72 * 0.93), rel=1e-4)
    assert r.hydraulic_w == pytest.approx(RHO * G * q * h, rel=1e-4)
    assert r.efficiency == pytest.approx(0.72)


def test_speed_scenarios_follow_affinity_closed_form():
    p = _candidate("A", 60.0, 5.0e5, 0.04, nominal_rpm=2900.0, extra_rpms=(2600.0, 2300.0))
    res = evaluate_candidate(p, _system, RHO)
    assert [r.scenario for r in res] == ["Nominal", "2600 rpm", "2300 rpm"]
    for r, rpm in zip(res, (2900.0, 2600.0, 2300.0)):
        phi = rpm / 2900.0
        assert r.speed_ratio == pytest.approx(phi)
        q_expected = math.sqrt((phi**2 * 60.0 - HS) / (5.0e5 + K))
        assert r.found
        assert r.flow_m3_s == pytest.approx(q_expected, rel=2e-4)


def test_parallel_pumps_follow_closed_form():
    p = _candidate("A", 45.0, 6.0e5, 0.03, n_parallel=2)
    r = evaluate_candidate(p, _system, RHO)[0]
    q_expected = math.sqrt((45.0 - HS) / (6.0e5 / 4.0 + K))
    assert r.flow_m3_s == pytest.approx(q_expected, rel=1e-4)


def test_series_pumps_follow_closed_form():
    p = _candidate("A", 30.0, 6.0e5, 0.03, n_series=2)
    r = evaluate_candidate(p, _system, RHO)[0]
    q_expected = math.sqrt((2 * 30.0 - HS) / (2 * 6.0e5 + K))
    assert r.flow_m3_s == pytest.approx(q_expected, rel=1e-4)


def test_pump_too_weak_reports_no_intersection_without_inventing_flow():
    weak = _candidate("Debil", 10.0, 1.0e5, 0.02)  # a < Hs => no vence el desnivel
    r = evaluate_candidate(weak, _system, RHO)[0]
    assert not r.found
    assert r.flow_m3_s is None and r.electrical_w is None
    assert r.status.startswith("SIN INTERSECCION")


def test_operating_point_outside_data_range_is_flagged_as_extrapolation():
    # Datos solo hasta 10 L/s, pero el cruce analitico esta en sqrt((70-12)/5e5) = 10.8 L/s.
    p = _candidate("Corta", 70.0, 2.0e5, 0.010)
    r = evaluate_candidate(p, _system, RHO)[0]
    assert r.found and r.extrapolated
    assert r.status == "equilibrio con advertencias"
    assert any("FUERA del rango" in w for w in r.warnings)
    # una bomba con datos que cubren el cruce no se marca
    ok = evaluate_candidate(_candidate("Ok", 70.0, 2.0e5, 0.030), _system, RHO)[0]
    assert ok.found and not ok.extrapolated and ok.warnings == ()


def test_efficiency_curve_is_interpolated_and_best_point_ratio_reported():
    # eta triangular: 0.30 en Q=0 ... pico 0.80 en 0.02 ... baja de nuevo
    def eta(q):
        return 0.80 - 0.5 * abs(q - 0.02) / 0.02 * 0.8 + 0.0 if q else 0.30
    curve = PumpCurve(
        points=tuple(PumpCurvePoint(q, 40.0 - 8.0e5 * q**2, e) for q, e in [(0.0, 0.30), (0.01, 0.55), (0.02, 0.80), (0.03, 0.55)]),
        label="E",
    )
    p = PumpCandidate("E", curve, 2, 0.9)
    r = evaluate_candidate(p, _system, RHO)[0]
    assert r.found
    qs, es = [0.0, 0.01, 0.02, 0.03], [0.30, 0.55, 0.80, 0.55]
    assert r.efficiency == pytest.approx(float(np.interp(r.flow_m3_s, qs, es)), rel=1e-9)
    assert r.efficiency_vs_best == pytest.approx(r.efficiency / 0.80, rel=1e-9)


def test_low_efficiency_vs_best_adds_warning():
    curve = PumpCurve(
        points=tuple(PumpCurvePoint(q, 40.0 - 8.0e5 * q**2, e) for q, e in [(0.0, 0.10), (0.01, 0.20), (0.02, 0.80), (0.03, 0.80)]),
        label="L",
    )
    r = evaluate_candidate(PumpCandidate("L", curve, 2, 0.9), _system, RHO)[0]
    assert r.found
    assert r.efficiency_vs_best < 0.75
    assert any("eficiencia maxima" in w for w in r.warnings)


def test_missing_efficiency_is_reported_not_guessed():
    p = _candidate("A", 40.0, 8.0e5, 0.02, flat_efficiency=None)
    r = evaluate_candidate(p, _system, RHO)[0]
    assert not r.found and r.status.startswith("SIN EFICIENCIA")


def test_zero_efficiency_at_operating_point_is_reported():
    curve = PumpCurve(
        points=tuple(PumpCurvePoint(q, 40.0 - 8.0e5 * q**2, 0.0) for q in (0.0, 0.01, 0.02, 0.03)), label="Z",
    )
    r = evaluate_candidate(PumpCandidate("Z", curve, 2, 0.9), _system, RHO)[0]
    assert not r.found and r.status.startswith("EFICIENCIA NO VALIDA")


def test_too_few_points_for_degree_is_reported_per_scenario():
    p = _candidate("A", 40.0, 8.0e5, 0.02, degree=3)
    p = PumpCandidate("A", PumpCurve(points=p.curve.points[:3], label="A"), 3, 0.9, 0.7)
    r = evaluate_candidate(p, _system, RHO)[0]
    assert not r.found and r.status.startswith("CURVA INVALIDA")


def test_invalid_inputs_raise():
    a = _candidate("A", 40.0, 8.0e5, 0.02)
    with pytest.raises(ValueError, match="distinto"):
        compare_candidates([a, a], _system, RHO)
    with pytest.raises(ValueError, match="Maximo"):
        compare_candidates([_candidate(f"P{i}", 40.0, 8.0e5, 0.02) for i in range(MAX_CANDIDATES + 1)], _system, RHO)
    with pytest.raises(ValueError, match="velocidad nominal"):
        evaluate_candidate(_candidate("A", 40.0, 8.0e5, 0.02, extra_rpms=(2000.0,)), _system, RHO)
    with pytest.raises(ValueError, match="mayor que cero"):
        evaluate_candidate(_candidate("A", 40.0, 8.0e5, 0.02, nominal_rpm=2900.0, extra_rpms=(0.0,)), _system, RHO)


def test_lowest_power_ignores_extrapolated_and_flows_below_design():
    res = compare_candidates(
        [
            _candidate("Grande", 55.0, 2.0e5, 0.03, flat_efficiency=0.7),     # mas caudal, mas potencia
            _candidate("Chica", 40.0, 8.0e5, 0.02, flat_efficiency=0.7),      # menos caudal, menos potencia
            _candidate("Corta", 70.0, 2.0e5, 0.010, flat_efficiency=0.95),    # extrapolada: se excluye
        ],
        _system, RHO,
    )
    assert res[2].extrapolated
    # sin caudal de diseno: gana la de menor potencia valida
    i = lowest_power_index(res)
    assert res[i].pump == "Chica"
    # con un caudal de diseno que la chica no alcanza, gana la grande
    q_design = res[0].flow_m3_s * 0.95
    assert res[1].flow_m3_s < q_design
    assert res[lowest_power_index(res, q_design)].pump == "Grande"
    # nadie cumple => None
    assert lowest_power_index(res, 1.0) is None


def test_matches_the_single_pump_path_used_by_the_main_calculation():
    """El nominal de una candidata debe dar lo mismo que la ruta principal
    (ajuste + biseccion + potencia sobre la curva real del sistema)."""
    segs = [PipeSegment(label="T1", length_m=120.0, inside_diameter_mm=96.8, roughness_mm=0.0015, minor_loss_fraction=0.10)]
    q_max = 0.02
    flow_range = np.linspace(0.0, q_max * 1.05, 60).tolist()
    sp = build_system_curve(segs, 25.0, RHO, 1.002e-3, flow_range)
    sq, sh = [p.flow_m3_s for p in sp], [p.total_head_m for p in sp]

    def sys_fn(q):
        return float(np.interp(q, sq, sh))

    pts = [(0.0, 60.0), (0.005, 58.0), (0.010, 53.0), (0.015, 44.0), (0.020, 31.0)]
    curve = PumpCurve(points=tuple(PumpCurvePoint(q, h) for q, h in pts), label="N")
    cand = PumpCandidate("N", curve, 2, 0.92, flat_efficiency=0.75)
    got = evaluate_candidate(cand, sys_fn, RHO)[0]

    fit = fit_polynomial([q for q, _ in pts], [h for _, h in pts], 2)
    op = solve_operating_point(fit.evaluate, sys_fn, q_min=0.0, q_max=0.02 * 1.2)
    power = compute_power(RHO, op.flow_m3_s, op.head_m, 0.75, 0.92)
    assert got.flow_m3_s == pytest.approx(op.flow_m3_s, rel=1e-12)
    assert got.electrical_w == pytest.approx(power.electrical_power_w, rel=1e-12)


def test_no_intersection_status_is_readable_and_keeps_its_prefix():
    r = evaluate_candidate(_candidate("Debil", 10.0, 1.0e5, 0.02), _system, RHO)[0]  # a=10 < Hs=12
    assert r.status.startswith("SIN INTERSECCION")
    assert "faltan 2.00 m" in r.status and "no logra vencer el desnivel" in r.status
    assert "cambio de signo" not in r.status
