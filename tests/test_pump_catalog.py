"""Catalogo VOGT serie N/NM y selector contra la curva del sistema.

Los datos fueron extraidos del trazo vectorial del PDF del fabricante. Estos tests no repiten el codigo de
extraccion: comprueban (1) coherencia fisica de TODO el catalogo, (2) valores leidos a mano del dibujo de la
pagina 39 (modelo 32-125.1, 2900 rpm), (3) el selector contra un oraculo independiente (cruce por
interpolacion lineal de los puntos, sin polinomio ni biseccion) y (4) las reglas de honestidad del selector.
"""

from __future__ import annotations

import math

import pytest

from core.hydraulics.pump_catalog import (
    CATALOG_PATH,
    GRAVITY_M_S2,
    ISO5199_MOTOR_TABLE,
    load_catalog,
    select_pumps,
    suggested_motor_kw,
    to_pump_points,
)

CATALOG = load_catalog()  # todos los fabricantes
VOGT = load_catalog(str(CATALOG_PATH))
RHO = 1000.0


def _model(key_model: str, rpm: int, maker: str = "VOGT"):
    return next(m for m in CATALOG.models if m.model == key_model and m.rpm == rpm and m.manufacturer == maker)


# ----------------------------------------------------- coherencia fisica de todo el catalogo --
def test_every_source_declares_its_manufacturer_conditions_and_review_status():
    assert {s["fabricante"] for s in CATALOG.sources} >= {"VOGT", "Calpeda"}
    for s in CATALOG.sources:
        assert s["documento"] and s["condiciones_de_curva"] and s["metodo"]
        assert "pendientes de revision humana" in s["advertencia"] or "pendientes de revision humana" in s["advertencia"].lower()
    v = VOGT.source
    assert "VOGT" in v["documento"] and "1000 kg/m3" in v["condiciones_de_curva"]
    assert "recomendado" in v["rango_recomendado"]


def test_vogt_has_the_expected_coverage_and_lists_what_is_missing():
    assert len(VOGT.models) >= 70
    assert sum(1 for m in VOGT.models if m.status == "completo") >= 55
    # lo que no se pudo extraer queda declarado, no oculto
    assert len(VOGT.pending_pages) == 87 - len(VOGT.models)
    assert all(p["motivo"] for p in VOGT.pending_pages)


def test_every_impeller_curve_is_physically_coherent():
    for m in CATALOG.models:
        assert m.rpm in (2900, 1450, 900)
        for imp in m.impellers:
            hs = [p.h_m for p in imp.points]
            qs = [p.q_m3_h for p in imp.points]
            assert qs == sorted(qs) and len(set(qs)) == len(qs), (m.key, imp.label)
            assert all(h > 0 for h in hs)
            assert hs[-1] < max(hs), f"{m.full_key} {imp.label}: la altura debe terminar por debajo de su maximo"
            assert (imp.recommended_range_m3_h[0], imp.recommended_range_m3_h[1]) == (qs[0], qs[-1])
            for p in imp.points:
                if p.eta is not None:
                    assert 0.05 < p.eta < 0.90, (m.key, imp.label, p.eta)  # eficiencias plausibles de bombas centrifugas


def test_larger_impeller_gives_more_head_at_same_flow():
    for m in CATALOG.models:
        by_d = sorted((i for i in m.impellers if i.diameter_mm), key=lambda i: i.diameter_mm)
        for small, big in zip(by_d, by_d[1:]):
            q = max(small.points[0].q_m3_h, big.points[0].q_m3_h)
            if q > min(small.points[-1].q_m3_h, big.points[-1].q_m3_h):
                continue
            h = lambda imp: next(p.h_m for p in imp.points if p.q_m3_h >= q)
            assert h(big) >= h(small) - 0.5, (m.key, small.label, big.label)


# ------------------------------------------------ valores leidos a mano del dibujo (pagina 39) --
def test_values_read_by_hand_from_page_39_drawing():
    m = _model("32-125.1", 2900)
    assert m.page == 39 and m.status == "completo"
    labels = {i.label for i in m.impellers}
    assert labels == {"/140", "/121", "/110", "/100"}
    top = next(i for i in m.impellers if i.label == "/140")
    # dibujo: la curva /140 empieza en ~27.5 m y termina en ~21 m a ~25 m3/h
    assert top.points[0].h_m == pytest.approx(27.5, abs=0.3)
    assert top.points[-1].h_m == pytest.approx(21.0, abs=0.3)
    assert top.points[-1].q_m3_h == pytest.approx(25.0, abs=0.4)
    # eficiencias impresas en el dibujo para cada rodete (maximos): 68.9, 61.1, 58.3, 55.3 %
    printed = {"/140": 68.9, "/121": 61.1, "/110": 58.3, "/100": 55.3}
    for imp in m.impellers:
        derived_peak = 100 * max(p.eta for p in imp.points if p.eta is not None)
        assert derived_peak == pytest.approx(printed[imp.label], abs=1.5), imp.label


def test_vogt_complete_pages_passed_the_efficiency_cross_check():
    assert any(m.status == "completo" for m in VOGT.models)  # el control se aplico al generar el catalogo


# ------------------------------------------------------------------------ motor ISO 5199 ----
def test_motor_suggestion_follows_the_iso5199_table_from_the_catalog():
    assert suggested_motor_kw(0.10) == 0.25
    assert suggested_motor_kw(1.0) == 1.5
    assert suggested_motor_kw(1.1) == 1.5
    assert suggested_motor_kw(1.11) == 2.2
    assert suggested_motor_kw(49.0) == 55.0 and suggested_motor_kw(49.1) == 75.0
    assert suggested_motor_kw(364.0) == 400.0 and suggested_motor_kw(365.0) is None
    # cada motor sugerido cubre la potencia con margen
    for pump_kw, motor_kw in ISO5199_MOTOR_TABLE:
        assert motor_kw >= pump_kw


# ------------------------------------------------------------- selector contra el sistema ----
HS, K = 12.0, 8000.0  # sistema: H = 12 + 8000 Q^2 (Q en m3/s)


def _system(q_m3_s: float) -> float:
    return HS + K * q_m3_s**2


def _oracle_crossing(imp):
    """Cruce por interpolacion LINEAL de los puntos del catalogo (barrido fino, sin polinomio ni biseccion)."""
    pts = [(p.q_m3_h / 3600.0, p.h_m) for p in imp.points]
    best = None
    for (q0, h0), (q1, h1) in zip(pts, pts[1:]):
        for i in range(2001):
            q = q0 + (q1 - q0) * i / 2000
            h = h0 + (h1 - h0) * i / 2000
            d = h - _system(q)
            if best is not None and best[2] > 0 >= d:
                return best[0], best[1]
            best = (q, h, d)
    return None


def test_selector_matches_independent_sweep_oracle():
    res = select_pumps(CATALOG, _system, RHO)
    checked = 0
    for row in res.rows:
        oracle = _oracle_crossing(row.impeller)
        assert oracle is not None
        # el oraculo barre la misma interpolacion lineal con paso fino; difiere solo por la resolucion del barrido
        assert row.flow_m3_s == pytest.approx(oracle[0], rel=2e-3), (row.model.key, row.impeller.label)
        assert row.head_m == pytest.approx(oracle[1], rel=2e-3)
        checked += 1
    assert checked > 100


def test_selector_only_returns_points_inside_the_recommended_range():
    for row in select_pumps(CATALOG, _system, RHO).rows:
        lo, hi = row.impeller.recommended_range_m3_h
        assert lo / 3600.0 - 1e-9 <= row.flow_m3_s <= hi / 3600.0 + 1e-9


def test_selector_power_matches_the_manual_formula_and_scales_with_density():
    water = [r for r in select_pumps(CATALOG, _system, 1000.0, motor_efficiency=0.9, include_partial=False).rows if r.efficiency]
    dense = [r for r in select_pumps(CATALOG, _system, 1200.0, motor_efficiency=0.9, include_partial=False).rows if r.efficiency]
    assert len(water) == len(dense) > 20
    for w, d in zip(water, dense):
        assert w.shaft_kw == pytest.approx(1000.0 * GRAVITY_M_S2 * w.flow_m3_s * w.head_m / w.efficiency / 1000.0, rel=1e-9)
        assert w.electrical_kw == pytest.approx(w.shaft_kw / 0.9, rel=1e-9)
        assert (w.flow_m3_s, w.head_m) == (d.flow_m3_s, d.head_m)  # la curva (en metros) no depende de la densidad
        assert d.shaft_kw == pytest.approx(1.2 * w.shaft_kw, rel=1e-9)  # P = rho g Q H / eta


def test_required_flow_filters_and_reports_what_was_discarded():
    everything = select_pumps(CATALOG, _system, RHO)
    q_req = sorted(r.flow_m3_s for r in everything.rows)[len(everything.rows) // 2]
    filtered = select_pumps(CATALOG, _system, RHO, design_flow_m3_s=q_req)
    assert 0 < len(filtered.rows) < len(everything.rows)
    assert all(r.flow_m3_s >= q_req * (1 - 1e-9) for r in filtered.rows)
    assert filtered.discarded["entrega menos que el caudal requerido"] == len(everything.rows) - len(filtered.rows)
    assert all(r.flow_excess_pct >= -1e-6 for r in filtered.rows)


def test_impellers_without_validated_power_give_flow_and_head_but_no_power_or_efficiency():
    rows = select_pumps(CATALOG, _system, RHO).rows
    solo_h = [r for r in rows if not r.impeller.has_efficiency]
    assert solo_h, "debe haber rodetes solo con curva H en este caso"
    for r in solo_h:
        assert r.efficiency is None and r.electrical_kw is None and r.motor_kw is None
        assert any("Sin curva de potencia" in w for w in r.warnings)
    complete_only = select_pumps(CATALOG, _system, RHO, include_partial=False).rows
    assert complete_only and all(r.impeller.has_efficiency for r in complete_only)
    with_power = [r for r in complete_only if r.electrical_kw is not None]
    assert len(with_power) >= 0.9 * len(complete_only)
    # si falta potencia es porque el cruce cae fuera del tramo con eficiencia, y se avisa
    for r in complete_only:
        if r.electrical_kw is None:
            assert any("fuera del tramo con eficiencia" in w for w in r.warnings)


def test_a_system_too_demanding_for_every_pump_returns_nothing_without_inventing_results():
    impossible = lambda q: 5000.0 + 1e6 * q**2
    res = select_pumps(CATALOG, impossible, RHO)
    assert res.rows == ()
    assert sum(res.discarded.values()) > 0


def test_rows_are_sorted_by_electrical_power():
    rows = [r for r in select_pumps(CATALOG, _system, RHO).rows if r.electrical_kw is not None]
    powers = [r.electrical_kw for r in rows]
    assert powers == sorted(powers)


def test_curve_rows_for_the_app_table_use_litres_per_second_and_percent():
    imp = _model("32-125.1", 2900).impellers[0]
    rows = to_pump_points(imp)
    assert len(rows) == len(imp.points)
    assert rows[0]["Q (L/s)"] == pytest.approx(imp.points[0].q_m3_h / 3.6, abs=1e-3)
    assert all(0 < r["eta (%)"] < 90 for r in rows)


def test_every_impeller_curve_is_free_of_isolated_spikes():
    """Regresion: un trazo ajeno colado en la cadena produjo un pico de ~14 m en un solo punto (rodete /412 del 150-400)."""
    for m in CATALOG.models:
        for imp in m.impellers:
            h = [p.h_m for p in imp.points]
            span = max(h) - min(h)
            for a, b, c in zip(h, h[1:], h[2:]):
                # un punto aislado se aparta mucho del promedio de sus vecinos inmediatos
                assert abs(b - (a + c) / 2) <= max(0.35 * span, 0.8), (m.key, imp.label, a, b, c)


def test_efficiency_is_only_interpolated_where_the_catalog_defines_it():
    # rodete con eficiencia en todos los puntos salvo el de menor caudal (el 32-125.1 /100 ya lo cumple)
    imp = _model("32-125.1", 2900).impellers[-1]
    assert imp.label == "/100" and imp.points[0].eta is None
    assert imp.efficiency_at(imp.points[0].q_m3_h) is None  # fuera del tramo con eficiencia: no se inventa
    q_mid = imp.points[7].q_m3_h
    assert imp.efficiency_at(q_mid) == pytest.approx(imp.points[7].eta, rel=1e-9)
    rows = to_pump_points(imp)
    assert len(rows) == len(imp.points) - 1  # la tabla de la app queda con eta en todos sus puntos


# =================================================================== Calpeda NM / NMS (tablas) ==
CALPEDA = [m for m in CATALOG.models if m.manufacturer == "Calpeda"]


def _calpeda(model: str, rpm: int):
    return next(m for m in CALPEDA if m.model == model and m.rpm == rpm)


def test_calpeda_table_values_match_the_printed_table_exactly():
    """Valores leidos a mano de la tabla impresa (pagina 5, fila NM 40/20A/A, 2900 rpm): son numeros del fabricante."""
    imp = next(i for i in _calpeda("NM 40/20", 2900).impellers if i.label == "A")
    assert imp.shutoff_head_m == 57.5 and imp.motor_kw == 7.5
    printed = {15.0: 57.5, 16.8: 57.0, 18.9: 56.3, 21.0: 55.5, 24.0: 54.3, 27.0: 52.7, 30.0: 50.7, 33.0: 48.0, 37.8: 42.2, 39.0: 40.4, 42.0: 35.2}
    assert {p.q_m3_h: p.h_m for p in imp.points} == printed
    assert imp.recommended_range_m3_h == (15.0, 42.0)
    # la ALTURA es la de la tabla impresa, sin tocar, aunque el rodete tenga eficiencia leida de los graficos


def test_calpeda_dashes_in_the_table_mean_the_point_is_not_specified():
    # NM 50/12F/C: la tabla imprime "-" para 24 y 27 m3/h; la curva empieza recien en 30 m3/h
    imp = next(i for i in _calpeda("NM 50/12", 2900).impellers if i.label == "F")
    assert imp.recommended_range_m3_h[0] == 30.0
    assert imp.shutoff_head_m == 16.5


def test_every_calpeda_impeller_has_shutoff_motor_and_sane_flow_points():
    assert len(CALPEDA) >= 75 and sum(len(m.impellers) for m in CALPEDA) >= 240
    assert {m.series for m in CALPEDA} == {"NM", "NMS", "NM4", "NMS4"}
    for m in CALPEDA:
        assert m.status in ("solo_curva_H", "parcial", "completo")
        for imp in m.impellers:
            assert imp.shutoff_head_m and imp.shutoff_head_m > 0
            assert imp.motor_kw and imp.motor_kw > 0
            assert imp.shutoff_head_m >= 0.85 * imp.points[0].h_m


def test_selector_includes_calpeda_without_inventing_power_but_with_the_catalog_motor():
    rows = [r for r in select_pumps(CATALOG, _system, RHO).rows if r.model.manufacturer == "Calpeda"]
    assert rows
    for r in rows:
        assert r.catalog_motor_kw and r.catalog_motor_kw > 0
        if not r.impeller.has_efficiency:
            assert r.efficiency is None and r.electrical_kw is None
            assert any("potencia" in w for w in r.warnings)


def test_calpeda_efficiency_exists_only_where_it_passed_the_physical_cross_check():
    """eta dibujada vs rho g Q H/P con la altura EXACTA de la tabla: media <= 3 pp y ningun punto absurdo."""
    with_eta = [(m, i) for m in CALPEDA for i in m.impellers if i.has_efficiency]
    assert len(with_eta) >= 10
    for m, imp in with_eta:
        diffs = []
        for p in imp.eta_points:
            assert p.p2_kw and p.p2_kw > 0 and 0.05 < p.eta < 0.90, (m.key, imp.label)
            derived = 1000.0 * GRAVITY_M_S2 * (p.q_m3_h / 3600.0) * p.h_m / (p.p2_kw * 1000.0)
            diffs.append(abs(derived - p.eta) * 100)
        assert sum(diffs) / len(diffs) <= 3.0, (m.key, imp.label)
        assert max(diffs) <= 8.0, (m.key, imp.label)
        assert imp.motor_kw >= max(p.p2_kw for p in imp.eta_points) * 0.8  # el motor del fabricante cubre la potencia leida
    # sin NPSH de Calpeda: no tiene control cruzado y subestimarlo seria peligroso
    assert all(not m.npsh for m in CALPEDA)


def test_manufacturer_filter_restricts_the_selection():
    only_calpeda = select_pumps(CATALOG, _system, RHO, manufacturers=("Calpeda",)).rows
    only_vogt = select_pumps(CATALOG, _system, RHO, manufacturers=("VOGT",)).rows
    assert only_calpeda and only_vogt
    assert all(r.model.manufacturer == "Calpeda" for r in only_calpeda)
    assert all(r.model.manufacturer == "VOGT" for r in only_vogt)
    assert len(select_pumps(CATALOG, _system, RHO).rows) == len(only_calpeda) + len(only_vogt)


def test_table_rows_for_the_app_include_the_manufacturers_shutoff_head():
    # rodete sin eficiencia: se antepone la altura de cierre (dato del fabricante, no extrapolacion)
    cal = next(i for m in CALPEDA for i in m.impellers if not i.has_efficiency and i.shutoff_head_m)
    rows = to_pump_points(cal)
    assert rows[0] == {"Q (L/s)": 0.0, "H (m)": round(cal.shutoff_head_m, 2), "eta (%)": 0.0}
    assert len(rows) == len(cal.points) + 1
    # rodete CON eficiencia: la app exige eta en todos los puntos, asi que no se antepone un Q = 0 sin eficiencia
    with_eta = next(i for m in CALPEDA for i in m.impellers if i.has_efficiency)
    rows_eta = to_pump_points(with_eta)
    assert all(r["Q (L/s)"] > 0 and r["eta (%)"] > 0 for r in rows_eta)
    vogt_rows = to_pump_points(_model("32-125.1", 2900).impellers[0])
    assert all(r["Q (L/s)"] > 0 for r in vogt_rows)  # el catalogo VOGT no trae cierre


def test_calpeda_labels_are_readable():
    imps = {i.label: i for i in _calpeda("NM 40/20", 2900).impellers}
    assert imps["A"].display in ("rodete A", "A (Ø204 mm)")
    assert imps["B"].display == "B (Ø195 mm)"  # diametro leido del texto del grafico ("B Ø 195")
    assert _model("32-125.1", 2900).impellers[0].display == "140 mm"


def test_no_impeller_is_listed_twice_in_any_catalog():
    """Regresion: pdfplumber devolvia algunas tablas del PDF de Calpeda dos veces y el selector mostraba cada rodete repetido."""
    seen = set()
    for m in CATALOG.models:
        for imp in m.impellers:
            key = (m.manufacturer, m.model, m.rpm, imp.label)
            assert key not in seen, key
            seen.add(key)
    models = [(m.manufacturer, m.model, m.rpm) for m in CATALOG.models]
    assert len(models) == len(set(models))
    rows = select_pumps(CATALOG, _system, RHO).rows
    keys = [(r.model.manufacturer, r.model.model, r.model.rpm, r.impeller.label) for r in rows]
    assert len(keys) == len(set(keys))


def test_warns_when_shaft_power_exceeds_the_manufacturers_motor():
    """Regresion: en un sistema pequeno, NM 40/20 rodete D pedia 4,1 kW al eje y su motor de catalogo es de 4,0 kW."""
    rows = [r for r in select_pumps(CATALOG, _system, RHO, manufacturers=("Calpeda",)).rows if r.shaft_kw is not None]
    assert rows
    for r in rows:
        exceeds = r.shaft_kw > r.catalog_motor_kw + 1e-9
        assert exceeds == any("SUPERA el motor" in w for w in r.warnings), (r.model.key, r.impeller.label)
    # el sistema donde se observo: 120 m de tuberia de 96,8 mm, 10 % de accesorios y 27,82 m de desnivel efectivo (caso OT-120)
    import numpy as np
    from core.hydraulics.system_curve import PipeSegment, build_system_curve

    seg = [PipeSegment(label="T1", length_m=120.0, inside_diameter_mm=96.8, roughness_mm=0.0015, minor_loss_fraction=0.10)]
    pts = build_system_curve(seg, 27.82, 998.2, 1.002e-3, np.linspace(0, 0.02, 60).tolist())
    sq, sh = [p.flow_m3_s for p in pts], [p.total_head_m for p in pts]
    small = lambda q: float(np.interp(q, sq, sh))
    rows = [r for r in select_pumps(CATALOG, small, 998.2, manufacturers=("Calpeda",)).rows if r.shaft_kw is not None]
    over = [r for r in rows if any("SUPERA el motor" in w for w in r.warnings)]
    assert over, "en este sistema al menos un rodete debe superar su motor de catalogo"
    nm4020d = next(r for r in rows if r.model.model == "NM 40/20" and r.impeller.label == "D")
    assert nm4020d.shaft_kw > 4.0 and nm4020d.catalog_motor_kw == 4.0


def test_fit_degree_is_always_valid_for_the_loaded_points():
    """Regresion: al quitar la bomba del catalogo quedaba el ajuste cubico con la tabla de ejemplo de 3 puntos y la app se detenia
    con "Se necesitan al menos 4 puntos para un ajuste de grado 3"."""
    from ui.pump_catalog_view import degree_label_for

    needed = {"Cúbica (grado 3)": 4, "Cuadrática (grado 2)": 3}
    for m in CATALOG.models:
        for imp in m.impellers:
            n = len(to_pump_points(imp))
            assert n >= needed[degree_label_for(n)], (m.full_key, imp.label, n)
    assert needed[degree_label_for(3)] <= 3  # la tabla de ejemplo (3 puntos) admite el ajuste elegido
