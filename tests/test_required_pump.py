"""Bomba requerida: especificacion que debe cumplir cualquier bomba candidata (metodo Rev. 0 del usuario).

Oraculo hecho a mano con los valores del propio modulo del usuario (Q = 82 L/min, descarga DE 48,3 x 5,08 mm con 2 mm de
incrustacion, v = 2,5 m/s, presostato +10 m, eta 45 %).
"""

from __future__ import annotations

import math

import pytest

from core.hydraulics.required_pump import (
    CUT_MARGIN_M,
    REF_CLOSURE_EXTRA_M,
    inside_diameter_m,
    required_pump_spec,
)
from core.hydraulics.system_curve import PipeSegment, evaluate_system

G = 9.80665
RHO = 1000.0
QD = 82 / 60  # L/s


def _spec(**kw):
    args = dict(design_flow_ls=QD, design_head_m=30.0, pressure_switch_differential_m=10.0, max_shutoff_head_m=70.0,
                discharge_di_m=inside_diameter_m(48.3, 5.08, 2.0), max_velocity_m_s=2.5, efficiency=0.45, density_kg_m3=RHO)
    args.update(kw)
    return required_pump_spec(**args)


def test_inside_diameter_subtracts_wall_and_fouling_on_both_walls():
    assert inside_diameter_m(48.3, 5.08, 2.0) == pytest.approx((48.3 - 2 * 5.08 - 2 * 2.0) / 1000.0, rel=1e-12)
    assert inside_diameter_m(48.3, 5.08) == pytest.approx(0.03814, abs=1e-9)
    with pytest.raises(ValueError):
        inside_diameter_m(20.0, 6.0, 5.0)


def test_pressure_switch_requirements_computed_by_hand():
    s = _spec()
    hb = 30.0 + 10.0
    assert s.cut_head_m == hb
    assert s.shutoff_min_m == hb + CUT_MARGIN_M == 42.0
    assert s.shutoff_ref_m == min(hb + REF_CLOSURE_EXTRA_M, 70.0) == 46.0
    # curva referencial H = 46 - k Q^2 pasa por el punto de diseno
    assert s.reference_head_m(QD) == pytest.approx(30.0, rel=1e-12)
    # caudal en el corte: Qb = Qd * sqrt((H0-Hb)/(H0-Hd)) = Qd * sqrt(6/16)
    assert s.cut_flow_ls == pytest.approx(QD * math.sqrt(6.0 / 16.0), rel=1e-12)
    assert s.reference_head_m(s.cut_flow_ls) == pytest.approx(hb, rel=1e-12)
    assert s.feasible


def test_velocity_limit_and_shaft_power_computed_by_hand():
    s = _spec()
    di = (48.3 - 2 * 5.08 - 2 * 2.0) / 1000.0
    assert s.max_flow_ls_by_velocity == pytest.approx(2.5 * math.pi * di**2 / 4 * 1000.0, rel=1e-12)
    assert s.shaft_kw == pytest.approx(RHO * G * (QD / 1000.0) * 30.0 / 0.45 / 1000.0, rel=1e-12)
    # con otra densidad la potencia escala (el modulo original usaba 1000 fijo)
    assert _spec(density_kg_m3=1200.0).shaft_kw == pytest.approx(1.2 * s.shaft_kw, rel=1e-12)


def test_variable_speed_drive_has_no_pressure_switch():
    s = _spec(pressure_switch_differential_m=0.0)
    assert s.cut_head_m is None and s.shutoff_min_m is None and s.cut_flow_ls is None
    assert s.shutoff_ref_m == pytest.approx(30.0 * 1.3)
    assert s.reference_head_m(QD) == pytest.approx(30.0, rel=1e-12)
    assert s.feasible


def test_reference_shutoff_is_capped_at_the_maximum_allowed():
    s = _spec(max_shutoff_head_m=44.0)  # corte 40 + 6 = 46 > 44 -> se limita a 44
    assert s.shutoff_ref_m == 44.0
    assert s.cut_flow_ls == pytest.approx(QD * math.sqrt((44.0 - 40.0) / (44.0 - 30.0)), rel=1e-12)


def test_infeasible_when_the_minimum_shutoff_exceeds_the_maximum_allowed():
    s = _spec(max_shutoff_head_m=41.0)  # corte 40, cierre minimo 42 > 41
    assert not s.feasible
    assert any("cierre minimo" in i for i in s.issues)


def test_infeasible_when_the_maximum_shutoff_does_not_exceed_the_design_head():
    # el modulo original dejaba k <= 0 y dividia/raiz de valores invalidos sin avisar
    s = _spec(max_shutoff_head_m=25.0)
    assert not s.feasible
    assert any("ninguna bomba puede cumplir" in i for i in s.issues)
    assert s.curve_k == 0.0


def test_infeasible_when_the_pipe_cannot_carry_the_design_flow_at_the_velocity_limit():
    s = _spec(discharge_di_m=0.010)
    assert not s.feasible and any("solo admite" in i for i in s.issues)


def test_invalid_inputs_raise():
    for bad in (dict(design_flow_ls=0.0), dict(efficiency=0.0), dict(efficiency=1.2), dict(discharge_di_m=0.0),
                dict(max_velocity_m_s=0.0), dict(pressure_switch_differential_m=-1.0)):
        with pytest.raises(ValueError):
            _spec(**bad)


def test_exact_system_curve_does_not_flatten_beyond_the_sampled_range():
    """Regresion de integracion: la funcion interpolada de la app repite el ultimo valor fuera de su rango muestreado
    (hasta 2,1 x Q de diseno) y el grafico del modulo llega a 2,2 x Q o mas; hay que evaluar el sistema exacto."""
    import numpy as np
    from core.hydraulics.system_curve import build_system_curve

    seg = [PipeSegment(label="T1", length_m=120.0, inside_diameter_mm=96.8, roughness_mm=0.0015, minor_loss_fraction=0.10)]
    q_design = QD / 1000.0
    flow_range = np.linspace(0.0, q_design * 2.0 * 1.05, 60).tolist()
    pts = build_system_curve(seg, 27.8, 998.2, 1.002e-3, flow_range)
    sq, sh = [p.flow_m3_s for p in pts], [p.total_head_m for p in pts]
    interpolated = lambda q: float(np.interp(q, sq, sh))
    exact = lambda q: evaluate_system(seg, q, 27.8, 998.2, 1.002e-3).total_head_m
    q_out = q_design * 2.6  # mas alla de lo muestreado
    assert interpolated(q_out) == pytest.approx(interpolated(q_design * 2.1))  # plana: el defecto
    assert exact(q_out) > exact(q_design * 2.1) + 0.05  # la curva real sigue subiendo
