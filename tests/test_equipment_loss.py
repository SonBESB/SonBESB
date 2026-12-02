"""Equipos instalados (ablandador, filtro, medidor...) como perdida adicional por tramo.

Oraculo independiente: la perdida de un equipo es K v^2 / (2 g) con v = Q/A del tramo, y K equivalente de una ficha
"dH a un caudal Q_ref" es K = 2 g dH A^2 / Q_ref^2. Ambas se calculan aqui a mano.
"""

from __future__ import annotations

import io
import math
import re

import pytest

from core.hydraulics.calculation_report import build_calculation_pdf
from core.hydraulics.operating_point import solve_operating_point
from core.hydraulics.system_curve import PipeSegment, evaluate_segment, evaluate_system, k_from_head_loss, minor_fraction_from_loss

G = 9.80665
RHO, MU = 998.2, 1.002e-3
Q_OT120 = 82 / 60 / 1000  # 82 L/min


def _seg(**kw) -> PipeSegment:
    base = dict(label="T1", length_m=120.0, inside_diameter_mm=96.8, roughness_mm=0.0015)
    base.update(kw)
    return PipeSegment(**base)


def test_equipment_adds_k_v2_over_2g_computed_by_hand():
    seg = _seg(equipment=(("Ablandador", 50.0), ("Filtro", 30.0)))
    q = 0.002
    v = q / (math.pi * 0.0968**2 / 4)
    ev = evaluate_segment(seg, q, RHO, MU)
    expected = (50.0 + 30.0) * v**2 / (2 * G)
    assert ev.equipment_head_loss_m == pytest.approx(expected, rel=1e-12)
    assert ev.minor_head_loss_m == pytest.approx(expected, rel=1e-12)  # sin accesorios: todo lo singular son los equipos
    assert seg.equipment_k == 80.0


def test_equipment_is_added_on_top_of_accessories_in_both_modes():
    q = 0.002
    v = q / (math.pi * 0.0968**2 / 4)
    plain = evaluate_segment(_seg(fitting_counts={"Ampliacion gradual": 2}), q, RHO, MU)
    with_eq = evaluate_segment(_seg(fitting_counts={"Ampliacion gradual": 2}, equipment=(("X", 40.0),)), q, RHO, MU)
    assert with_eq.minor_head_loss_m - plain.minor_head_loss_m == pytest.approx(40.0 * v**2 / (2 * G), rel=1e-12)
    # modo "% de la friccion": el equipo se suma al 10 % de hf, no lo reemplaza
    pct = evaluate_segment(_seg(minor_loss_fraction=0.10), q, RHO, MU)
    pct_eq = evaluate_segment(_seg(minor_loss_fraction=0.10, equipment=(("X", 40.0),)), q, RHO, MU)
    assert pct.minor_head_loss_m == pytest.approx(0.10 * pct.friction_head_loss_m, rel=1e-12)
    assert pct_eq.minor_head_loss_m == pytest.approx(pct.minor_head_loss_m + 40.0 * v**2 / (2 * G), rel=1e-12)
    assert pct_eq.total_head_loss_m == pytest.approx(pct.total_head_loss_m + 40.0 * v**2 / (2 * G), rel=1e-12)


def test_no_equipment_changes_nothing():
    a = evaluate_segment(_seg(), 0.002, RHO, MU)
    assert a.equipment_head_loss_m == 0.0
    assert _seg().equipment == () and _seg().equipment_k == 0.0


def test_k_from_a_datasheet_loss_reproduces_the_loss_at_the_reference_flow():
    area = math.pi * 0.0968**2 / 4
    k = k_from_head_loss(2.0, Q_OT120, area)
    assert k == pytest.approx(2 * G * 2.0 * area**2 / Q_OT120**2, rel=1e-12)
    seg = _seg(equipment=(("Ablandador", k),))
    assert evaluate_segment(seg, Q_OT120, RHO, MU).equipment_head_loss_m == pytest.approx(2.0, rel=1e-9)
    # aproximacion cuadratica: al doble de caudal, cuatro veces la perdida
    assert evaluate_segment(seg, 2 * Q_OT120, RHO, MU).equipment_head_loss_m == pytest.approx(8.0, rel=1e-9)


def test_ot120_softener_of_2_m_plus_2_m_other_losses_gives_the_documented_31_887():
    """Caso OT-120 (verificado por el usuario): base 27,887 m; con 4 m supuestos (ablandador 2 m + otras 2 m) 31,887 m."""
    area = math.pi * 0.0968**2 / 4
    seg = _seg(minor_loss_fraction=0.10, equipment=(("Ablandador", k_from_head_loss(2.0, Q_OT120, area)), ("Otras pérdidas", k_from_head_loss(2.0, Q_OT120, area))))
    static = 12.5 + (1.5 * 1e5) / (RHO * G)  # desnivel + 1,5 bar en el destino
    base = evaluate_system([_seg(minor_loss_fraction=0.10)], Q_OT120, static, RHO, MU).total_head_m
    total = evaluate_system([seg], Q_OT120, static, RHO, MU).total_head_m
    assert base == pytest.approx(27.887, abs=2e-3)
    assert total == pytest.approx(31.887, abs=2e-3)


def test_equipment_lowers_the_operating_flow():
    pump = lambda q: 40.0 - 6.0e4 * q**2  # curva de bomba sintetica H = 40 - 6e4 Q^2

    def op(seg):
        sysf = lambda q: 10.0 + evaluate_system([seg], max(q, 1e-9), 0.0, RHO, MU).total_head_m
        return solve_operating_point(pump, sysf, q_min=1e-6, q_max=0.02)

    free = op(_seg())
    area = math.pi * 0.0968**2 / 4
    softened = op(_seg(equipment=(("Ablandador", k_from_head_loss(5.0, 0.004, area)),)))
    assert free.found and softened.found
    assert softened.flow_m3_s < free.flow_m3_s


def test_invalid_equipment_data_is_rejected():
    with pytest.raises(ValueError):
        k_from_head_loss(2.0, 0.0, 0.007)
    with pytest.raises(ValueError):
        k_from_head_loss(-1.0, 0.001, 0.007)
    with pytest.raises(ValueError):
        k_from_head_loss(1.0, 0.001, 0.0)


# ---------------------------------------------------------------------------------- PDF --
pypdf = pytest.importorskip("pypdf")


def _text(pdf_bytes: bytes) -> str:
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    return re.sub(r"\s+", " ", " ".join(page.extract_text() for page in reader.pages))


def test_pdf_lists_the_equipment_and_its_loss_matches_the_engine():
    area = math.pi * 0.0968**2 / 4
    k = k_from_head_loss(2.0, Q_OT120, area)
    case = {
        "proyecto": "Con ablandador", "eficiencia_motor_pct": 92.0, "configuracion_escenarios": [], "comparacion_bombas": [],
        "fluido": {"nombre": "Agua", "densidad_kg_m3": RHO, "viscosidad_pa_s": MU, "temperatura_c": 20.0, "fuente": "tabla"},
        "tramos": [{"label": "Tramo 1", "longitud_m": 120.0, "diametro_interior_mm": 96.8, "rugosidad_mm": 0.0015, "accesorios": {},
                    "perdidas_singulares_pct_friccion": 10.0, "clase_pn": "PN10", "catalogo": None, "equipos": [{"nombre": "Ablandador", "k": k}]}],
        "grafica": {"titulo": "Curva"}, "altura_estatica_m": 27.823, "modo_sin_bomba": False, "caudal_diseno_l_s": None,
        "desnivel_geometrico_m": 27.823, "presion_disponible_origen_bar": 0.0, "presion_requerida_destino_bar": 0.0,
        "curva_bomba": {"grado_ajuste": 2, "puntos": [{"Q_L_s": 0.0, "H_m": 38.0, "eta_pct": None}, {"Q_L_s": 100.0, "H_m": 34.0, "eta_pct": None}, {"Q_L_s": 220.0, "H_m": 24.0, "eta_pct": None}]},
        "resultados_por_escenario": [{"Escenario": "Nominal", "Q (L/s)": Q_OT120 * 1000, "H (m)": 29.9, "eta bomba (%)": 75.0, "P hidráulica (kW)": 0.4,
                                      "P eléctrica (kW)": 0.6, "P eje (kW)": 0.5, "Estado": "equilibrio"}],
        "npsh": None, "presion_vs_pn": None, "golpe_de_ariete": None, "_aviso": "MODELO",
    }
    text = _text(build_calculation_pdf(case))
    seg = _seg(minor_loss_fraction=0.10, equipment=(("Ablandador", k),))
    ev = evaluate_system([seg], Q_OT120, 27.823, RHO, MU).segment_evaluations[0]
    assert "Ablandador" in text and "equipos" in text
    assert f"{ev.equipment_head_loss_m:.3f}" in text  # 2.000 m del ablandador, en el detalle
    assert f"{ev.minor_head_loss_m:.3f}" in text  # hs total = 10 % de hf + equipo


# ------------------------------------------------------------ perdida en metros -> % de la friccion --
def test_minor_loss_in_metres_converts_to_the_ot120_percent():
    """Datos del caso OT-120 verificado por el usuario: hf = 0,05805 m y accesorios = 0,00580 m a 82 L/min => 10 %."""
    fraction = minor_fraction_from_loss(_seg(), 0.00580, Q_OT120, RHO, MU)
    assert fraction * 100 == pytest.approx(10.0, abs=0.05)


def test_converted_percent_reproduces_the_given_loss_at_the_reference_flow():
    loss = 0.35
    q = 0.004
    fraction = minor_fraction_from_loss(_seg(), loss, q, RHO, MU)
    ev = evaluate_segment(_seg(minor_loss_fraction=fraction), q, RHO, MU)
    assert ev.minor_head_loss_m == pytest.approx(loss, rel=1e-9)
    # hecho a mano: fraccion = perdida / friccion sin accesorios a ese caudal
    bare = evaluate_segment(_seg(), q, RHO, MU).friction_head_loss_m
    assert fraction == pytest.approx(loss / bare, rel=1e-12)


def test_converted_percent_stays_roughly_proportional_at_other_flows_in_turbulent_regime():
    fraction = minor_fraction_from_loss(_seg(), 0.35, 0.004, RHO, MU)
    for q in (0.003, 0.006):
        ev = evaluate_segment(_seg(minor_loss_fraction=fraction), q, RHO, MU)
        assert ev.minor_head_loss_m / ev.friction_head_loss_m == pytest.approx(fraction, rel=1e-12)  # fijo por construccion
    # comparado con un accesorio real (K constante, ~Q^2) el % fijo se desvia poco en turbulento
    area = math.pi * 0.0968**2 / 4
    k = k_from_head_loss(0.35, 0.004, area)
    q = 0.006
    real = evaluate_segment(_seg(equipment=(("X", k),)), q, RHO, MU).minor_head_loss_m
    approx = evaluate_segment(_seg(minor_loss_fraction=fraction), q, RHO, MU).minor_head_loss_m
    assert approx == pytest.approx(real, rel=0.12)


def test_zero_loss_is_zero_percent_and_invalid_inputs_are_rejected():
    assert minor_fraction_from_loss(_seg(), 0.0, Q_OT120, RHO, MU) == 0.0
    with pytest.raises(ValueError):
        minor_fraction_from_loss(_seg(), 0.1, 0.0, RHO, MU)
    with pytest.raises(ValueError):
        minor_fraction_from_loss(_seg(), -0.1, Q_OT120, RHO, MU)
    with pytest.raises(ValueError):
        minor_fraction_from_loss(_seg(length_m=0.0), 0.1, Q_OT120, RHO, MU)


def test_equipment_and_the_converted_percent_do_not_double_count():
    q = 0.004
    fraction = minor_fraction_from_loss(_seg(), 0.35, q, RHO, MU)
    ev = evaluate_segment(_seg(minor_loss_fraction=fraction, equipment=(("Ablandador", 25.0),)), q, RHO, MU)
    v = q / (math.pi * 0.0968**2 / 4)
    assert ev.minor_head_loss_m == pytest.approx(0.35 + 25.0 * v**2 / (2 * G), rel=1e-9)
