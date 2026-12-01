"""El PDF de la memoria debe ser legible y coherente con la app.

Regresiones cubiertas (todas encontradas al revisar un PDF real):
* la columna "P eléctrica" salia vacia porque las filas de resultados traen la
  clave con tilde y el PDF buscaba la clave sin tilde;
* un escenario sin interseccion mostraba el mensaje tecnico crudo del solver
  ("No hay cambio de signo entre q_min=0 y q_max=...");
* NPSH y golpe de ariete salian como volcado de claves internas
  (npsh_disponible_m, passed...);
* el detalle hidraulico ignoraba el % de accesorios sobre la friccion, asi que el
  PDF no cuadraba con el resultado de la app.
"""

from __future__ import annotations

import io
import re

import pytest

from core.hydraulics.calculation_report import build_calculation_pdf
from core.hydraulics.operating_point import explain_no_intersection
from core.hydraulics.system_curve import PipeSegment, evaluate_system

pypdf = pytest.importorskip("pypdf")

RHO, MU = 998.2, 1.002e-3


def _text(pdf_bytes: bytes) -> str:
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    return re.sub(r"\s+", " ", " ".join(page.extract_text() for page in reader.pages))


def _case(**overrides) -> dict:
    case = {
        "proyecto": "Caso de prueba", "eficiencia_motor_pct": 92.0,
        "configuracion_escenarios": [{"label": "Nominal", "phi": 1.0, "parallel_n": 1, "series_n": 1}],
        "comparacion_bombas": [],
        "fluido": {"nombre": "Agua", "densidad_kg_m3": RHO, "viscosidad_pa_s": MU, "temperatura_c": 20.0, "fuente": "tabla de agua"},
        "tramos": [{"label": "Tramo 1", "longitud_m": 1250.0, "diametro_interior_mm": 250.0, "rugosidad_mm": 0.007,
                    "accesorios": {}, "perdidas_singulares_pct_friccion": None, "clase_pn": "PN10", "catalogo": None}],
        "grafica": {"titulo": "Curva de bombeo"},
        "altura_estatica_m": 18.5, "modo_sin_bomba": False, "caudal_diseno_l_s": None, "desnivel_geometrico_m": 18.5,
        "presion_disponible_origen_bar": 0.0, "presion_requerida_destino_bar": 0.0,
        "curva_bomba": {"grado_ajuste": 2, "puntos": [{"Q_L_s": 0.0, "H_m": 38.0, "eta_pct": None}, {"Q_L_s": 100.0, "H_m": 34.0, "eta_pct": None}, {"Q_L_s": 220.0, "H_m": 24.0, "eta_pct": None}]},
        "resultados_por_escenario": [
            {"Escenario": "Nominal", "Q (L/s)": 103.63, "H (m)": 33.78, "eta bomba (%)": 75.0, "P hidráulica (kW)": 34.27,
             "P eléctrica (kW)": 49.66, "P eje (kW)": 45.69, "Estado": "equilibrio"},
            {"Escenario": "VDF 3 · 2000 rpm", "Q (L/s)": None, "H (m)": None, "eta bomba (%)": None, "P hidráulica (kW)": None,
             "P eléctrica (kW)": None, "Estado": "SIN INTERSECCION",
             "Motivo": explain_no_intersection(18.07, 18.50, 182.1)},
        ],
        "npsh": {"npsh_disponible_m": 7.112037863907155, "npsh_requerido_m": 3.0, "margen_seguridad_m": 1.0, "margen_real_m": 4.112, "passed": True},
        "presion_vs_pn": [{"tramo": "Tramo 1", "presion_diseno_bar": 3.72, "clase_pn": "PN10", "pn_bar": 10.0, "passed": True}],
        "golpe_de_ariete": {"celeridad_m_s": 380.0, "tiempo_critico_s": 7.1, "tiempo_cierre_s": 2.0, "regimen": "RAPIDO", "sobrepresion_m": 28.4, "presion_pico_m": 62.2},
        "_aviso": "MODELO DE INGENIERÍA",
    }
    case.update(overrides)
    return case


def test_electrical_power_column_is_filled_not_dashes():
    text = _text(build_calculation_pdf(_case()))
    # antes: "—" en la columna P electrica porque la clave no coincidia
    assert "49.66" in text
    assert "34.27" in text and "45.69" in text


def test_scenario_without_intersection_shows_readable_reason_not_solver_message():
    text = _text(build_calculation_pdf(_case()))
    assert "Sin intersección" in text
    assert "no logra vencer el desnivel" in text and "faltan 0.43 m" in text
    assert "cambio de signo" not in text and "q_min" not in text


def test_npsh_and_surge_are_formatted_tables_not_raw_keys():
    text = _text(build_calculation_pdf(_case()))
    assert "NPSH disponible" in text and "7.11" in text
    assert "npsh_disponible_m" not in text and "margen_seguridad_m" not in text
    assert "Margen real" in text and "4.11" in text
    assert "Sobrepresión" in text and "28.4" in text


def test_hydraulic_detail_explains_equations_and_includes_a_worked_example():
    text = _text(build_calculation_pdf(_case()))
    for expected in ("Ecuaciones utilizadas", "Darcy-Weisbach", "Colebrook-White", "Balance de alturas", "Ejemplo resuelto"):
        assert expected in text
    # el ejemplo usa los numeros del caso: v = Q/A con el caudal de operacion
    assert "0.10363" in text


def test_height_balance_is_consistent_with_the_engine():
    seg = PipeSegment(label="Tramo 1", length_m=1250.0, inside_diameter_mm=250.0, roughness_mm=0.007)
    detail = evaluate_system([seg], 103.63 / 1000, 18.5, RHO, MU)
    text = _text(build_calculation_pdf(_case()))
    assert f"{detail.total_head_m:.3f}" in text
    assert f"{detail.segment_evaluations[0].friction_head_loss_m:.3f}" in text


def test_percent_of_friction_accessories_are_applied_in_the_detail():
    case = _case()
    case["tramos"][0]["perdidas_singulares_pct_friccion"] = 10.0
    seg = PipeSegment(label="Tramo 1", length_m=1250.0, inside_diameter_mm=250.0, roughness_mm=0.007, minor_loss_fraction=0.10)
    ev = evaluate_system([seg], 103.63 / 1000, 18.5, RHO, MU).segment_evaluations[0]
    assert ev.minor_head_loss_m > 1.0  # 10 % de ~15 m
    text = _text(build_calculation_pdf(case))
    assert "10 % de la fricción" in text
    assert f"{ev.minor_head_loss_m:.3f}" in text  # antes aparecia 0.000


def test_no_pump_mode_builds_with_design_flow():
    case = _case(modo_sin_bomba=True, caudal_diseno_l_s=1.37, resultados_por_escenario=[],
                 curva_bomba={"grado_ajuste": 2, "puntos": []}, npsh=None, golpe_de_ariete=None, presion_vs_pn=None)
    text = _text(build_calculation_pdf(case))
    assert "Caudal de diseño" in text and "Altura adicional requerida" in text
    assert "No evaluado" in text


def test_comparison_section_is_included_when_present():
    rows = [
        {"★": "★", "Bomba": "Bomba 1", "Velocidad": "Nominal", "Q (L/s)": 103.63, "H (m)": 33.78, "η bomba (%)": 75.0, "P eléctrica (kW)": 49.66, "Estado": "equilibrio", "Observaciones": ""},
        {"★": "", "Bomba": "Bomba 2", "Velocidad": "Nominal", "Q (L/s)": 116.74, "H (m)": 37.53, "η bomba (%)": 75.0, "P eléctrica (kW)": 62.16, "Estado": "equilibrio con advertencias", "Observaciones": "Opera lejos de su mejor punto."},
    ]
    text = _text(build_calculation_pdf(_case(comparacion_bombas=rows)))
    assert "Comparación de bombas candidatas" in text and "Bomba 2" in text and "Opera lejos de su mejor punto." in text


def test_explain_no_intersection_covers_both_causes():
    weak = explain_no_intersection(18.07, 18.50, 182.1)
    assert "faltan 0.43 m" in weak and "no logra vencer el desnivel" in weak
    strong = explain_no_intersection(40.0, 18.5, 150.0)
    assert "por encima" in strong and "150.0 L/s" in strong


def test_pdf_states_the_provenance_of_a_curve_loaded_from_the_catalog():
    case = _case(bomba_catalogo={"modelo": "32-125.1", "serie": "N/NM", "rpm": 2900, "rodete": "/140", "diametro_mm": 140, "pagina": 39,
                                 "estado": "completo", "rango_recomendado_l_s": [0.69, 6.94]})
    text = _text(build_calculation_pdf(case))
    assert "catálogo VOGT" in text and "32-125.1" in text and "página 39" in text
    assert "pendientes de revisión humana" in text and "0.69 a 6.94 L/s" in text
    assert "catálogo VOGT" not in _text(build_calculation_pdf(_case()))
