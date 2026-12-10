"""Vista Streamlit: punto de operacion de un sistema de bombeo.

Inspirada en PiezoCalc (pump.geo-alba.com) en cuanto a flujo de trabajo
(tramos en serie + accesorios + curva de bomba -> punto de equilibrio en
vivo), pero el motor de calculo es el de core/hydraulics/, portado y
corregido desde la planilla SMath de referencia (Bryam Perez):
Colebrook-White real (no Swamee-Jain con agua fija), ajuste de curva de
bomba por regresion (no interpolacion lineal de 3 puntos), eficiencia
opcionalmente como curva por punto (no un escalar fijo en todos los
escenarios VDF), y verificacion NPSH disponible vs requerido — que
PiezoCalc no tiene.

Este modulo solo conecta widgets con core/hydraulics/; no calcula nada
por si mismo.
"""

from __future__ import annotations

import numpy as np
import plotly.graph_objects as go
import streamlit as st

from core.hydraulics.energy_profile import illustrative_profile
from core.hydraulics.hdpe_catalog import load_hdpe_catalog, hdpe_pressure_limit
from core.hydraulics.calculation_report import build_calculation_pdf
from core.hydraulics.pumping_library import delete_case, get_library_config, get_owner_key, list_cases, save_case
from core.hydraulics.requirements_import import build_session_state_updates, parse_requirements_csv
import csv
import hashlib
import math
import io
import json
import re
from dataclasses import asdict
from core.hydraulics.pipe_catalog import CLASSES, load_pexgol_catalog, catalog_provenance, allowed_pressure_bar

from core.hydraulics.affinity import PumpCurve, PumpCurvePoint, scale_by_affinity, twin_parallel, twin_series
from core.hydraulics.curve_fit import fit_polynomial
from core.hydraulics.fluids import FluidProperties, TemperatureOutOfRangeError, custom_fluid, water_properties
from core.hydraulics.minor_losses import FITTING_K_DISCREPANCIES, FITTING_K_TABLE
from core.hydraulics.npsh import DEFAULT_NPSH_SAFETY_MARGIN_M, check_npsh, npsh_available
from core.hydraulics.operating_point import explain_no_intersection, solve_operating_point
from core.hydraulics.power import compute_power, hydraulic_power_w
from ui.bomba_requerida import render_bomba_requerida
from ui.pump_catalog_view import render_catalog_loader, render_catalog_selector, render_loaded_catalog_notice
from core.hydraulics.pump_comparison import MAX_CANDIDATES, MAX_EXTRA_SPEEDS, PumpCandidate, compare_candidates, lowest_power_index
from core.hydraulics.pressure_rating import PN_BAR_TABLE, build_shutoff_pressure_profile
from core.hydraulics.surge import PIPE_ELASTIC_MODULUS_PA, WATER_BULK_MODULUS_PA, compute_surge
from core.hydraulics.system_curve import PipeSegment, build_system_curve, k_from_head_loss, minor_fraction_from_loss, evaluate_system, pressure_boundary_head_m, pressure_to_head_m
from core.hydraulics.velocity_check import DEFAULT_MAX_VELOCITY_M_S, DEFAULT_MIN_VELOCITY_M_S, check_velocity

_DEGREE_LABELS = {"Constante (grado 0)": 0, "Lineal (grado 1)": 1, "Cuadrática (grado 2)": 2, "Cúbica (grado 3)": 3}
_STEP_MARKS = ["①", "②", "③", "④", "⑤", "⑥"]
_CHART_FONTS = {
    "Times New Roman": "Times New Roman, Times, serif",
    "Arial": "Arial, Helvetica, sans-serif",
    "Calibri": "Calibri, Carlito, Arial, sans-serif",
    "Courier New": "Courier New, Courier, monospace",
}


def _sigma_k_display(seg: PipeSegment):
    base = f"{seg.minor_loss_fraction * 100:g}% de hf" if seg.minor_loss_fraction is not None else seg.minor_loss_coefficient
    return base if not seg.equipment else f"{base} + equipos (K={seg.equipment_k:,.1f})"


def _render_stepper(stages: list[str], key: str = "nav_stage") -> str:
    """Asistente visual clicable: barra de progreso + botones con check en
    los pasos ya recorridos. Reemplaza los radio buttons planos."""
    current = st.session_state.setdefault(key, stages[0])
    current_index = stages.index(current) if current in stages else 0

    def jump_to(i: int) -> None:
        st.session_state[key] = stages[i]

    st.progress(current_index / (len(stages) - 1) if len(stages) > 1 else 1.0)
    cols = st.columns(len(stages))
    for i, (col, label) in enumerate(zip(cols, stages)):
        text = label.split("·", 1)[1].strip() if "·" in label else label
        mark = "✅" if i < current_index else _STEP_MARKS[i] if i < len(_STEP_MARKS) else str(i + 1)
        col.button(
            f"{mark} {text}", key=f"stepper_{key}_{i}", on_click=jump_to, args=(i,),
            type="primary" if i == current_index else "secondary", use_container_width=True,
        )
    return stages[current_index]


def _render_requirements_import(key_prefix: str) -> None:
    with st.expander("📥 Importar tabla de requisitos (CSV)", expanded=False):
        st.caption(
            "Sube un CSV de dos columnas (parámetro, valor) para rellenar automáticamente "
            "fluido, desnivel geométrico, presiones de borde, el Tramo 1 (geometría manual y, "
            "si corresponde, % de accesorios) y el caudal de diseño. **No** rellena accesorios "
            "detallados por pieza, catálogo HDPE/PEXGOL, la curva de la bomba ni escenarios "
            "VDF — eso sigue siendo manual a propósito, igual que al retomar un caso guardado "
            "de la librería (ver docs/HYDRAULICS_PUMP_OPERATING_POINT.md)."
        )
        uploaded = st.file_uploader("Archivo CSV", type=["csv"], key=f"{key_prefix}_req_upload")
        if uploaded is None:
            return
        content = uploaded.getvalue().decode("utf-8-sig", errors="replace")
        file_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        applied_key = f"{key_prefix}_req_upload_applied_hash"
        if st.session_state.get(applied_key) == file_hash:
            st.caption("Ya se aplicó este archivo. Edita los campos abajo con confianza — no se va a volver a sobrescribir solo. Sube otro CSV para repetir la importación.")
            return
        parsed = parse_requirements_csv(content)
        updates, applied, ignored = build_session_state_updates(parsed, key_prefix=key_prefix)
        for key, value in updates.items():
            st.session_state[key] = value
        st.session_state[applied_key] = file_hash
        if applied:
            st.success("Importado: " + " · ".join(applied))
        else:
            st.warning("No se reconoció ningún parámetro en el archivo — revisa los nombres de columna/fila.")
        if ignored:
            with st.expander(f"{len(ignored)} parámetro(s) no importado(s) — ingrésalos a mano"):
                for item in ignored:
                    st.caption(f"• {item}")


def _render_library_section(key_prefix: str) -> None:
    config = get_library_config()
    with st.expander("📚 Mi librería de cálculos guardados", expanded=False):
        if config is None:
            st.info(
                "Librería no configurada en este despliegue (faltan credenciales de Supabase). "
                "Puedes seguir usando la calculadora y descargar cada caso en PDF/JSON normalmente."
            )
            return

        owner_key = get_owner_key()
        st.caption(
            "Privada por link, sin contraseña: cualquiera con la URL actual de tu navegador "
            "(que ya incluye `?owner=...`) puede ver y borrar estos casos — no es una cuenta "
            "protegida. Guarda/marca esta página como favorita para volver a tu librería."
        )
        st.code(f"?owner={owner_key}", language=None)

        cases, error = list_cases(owner_key)
        if error:
            st.warning(error)
            return
        if not cases:
            st.caption("Todavía no guardaste ningún caso — el botón está en el paso 4 (Resultados).")
            return

        for case_row in cases:
            q = case_row.get("q_l_s")
            h = case_row.get("h_m")
            p = case_row.get("p_elec_kw")
            created = str(case_row.get("created_at", ""))[:16].replace("T", " ")
            summary = f"{case_row.get('project_name') or 'Sin nombre'} · {created}"
            if q is not None and h is not None:
                summary += f" · Q={q:.2f} L/s, H={h:.2f} m"
                if p is not None:
                    summary += f", P={p:.2f} kW"
            col_a, col_b, col_c = st.columns([5, 2, 1])
            col_a.markdown(summary)
            col_b.download_button(
                "Descargar JSON", data=json.dumps(case_row["case_json"], indent=2, ensure_ascii=False),
                file_name=f"besb_piping_{case_row['id']}.json", mime="application/json",
                key=f"{key_prefix}_lib_dl_{case_row['id']}",
            )
            if col_c.button("🗑️", key=f"{key_prefix}_lib_del_{case_row['id']}", help="Eliminar este caso"):
                ok, message = delete_case(owner_key, case_row["id"])
                (st.success if ok else st.error)(message)
                st.rerun()
        st.caption(
            "Esta librería guarda y permite volver a descargar un caso — no reconstruye "
            "automáticamente los tramos/catálogos/escenarios del formulario. Para retomar un "
            "caso antiguo, descarga su JSON y vuelve a ingresar esos valores."
        )



def render_pump_operating_point_tab(dark_mode: bool = False) -> None:
    with st.expander("📖 ¿Cómo se usa esta calculadora? (guía rápida)", expanded=False):
        st.markdown(
            "Esta calculadora encuentra el **punto de operación** de tu sistema de bombeo: el caudal y "
            "la altura donde la curva de tu bomba se cruza con la curva de tu tubería. Son 4 pasos:\n\n"
            "1. **Líquido** — elige agua (o ingresa densidad/viscosidad de otro líquido) y el desnivel "
            "entre el origen y el destino.\n"
            "2. **Tuberías** — define los tramos de tu línea (longitud, diámetro, accesorios). Puedes "
            "cargar dimensiones de catálogo (HDPE/PEXGOL) en vez de escribirlas a mano.\n"
            "3. **Bomba** — pega los puntos Q-H de la curva de tu bomba (los que da el fabricante) y, "
            "si quieres comparar velocidades o bombas en paralelo/serie, agrega esos escenarios.\n"
            "4. **Resultados** — revisa el caudal y la altura de operación, las verificaciones "
            "(velocidad, presión, NPSH, golpe de ariete) y descarga la memoria de cálculo en PDF.\n\n"
            "Usa los botones de arriba (① Líquido, ② Tuberías...) para moverte entre pasos en cualquier "
            "momento — no hace falta llenarlos en orden ni completarlos todos de una vez."
        )
    _render_library_section("pump")
    _render_requirements_import("pump")
    # Preserve controls while incomplete fluid fields temporarily stop rendering.
    # Excludes button/download_button keys (fixed names, plus the "_lib_" family
    # for the library's save/download/delete buttons) — Streamlit forbids
    # self-assigning those "trigger" widgets' session_state.
    _non_reassignable = {"pump_curve_editor", "pump_export", "pump_add_scenario", "pump_remove_scenario", "pump_pdf", "pump_demand_csv", "pump_req_upload"}
    _non_reassignable |= {"pump_cmp_add", "pump_cmp_remove", "pump_cmp_csv", "pump_cat_load", "pump_cat_clear", "pump_cat_clear_notice", "pump_catsel_use", "pump_catsel_csv"}
    for key in list(st.session_state):
        # data_editor (pump_cmp_curve_<i>) tampoco admite reasignacion, igual que pump_curve_editor.
        if key.startswith("pump_") and "_lib_" not in key and key not in _non_reassignable and not key.startswith(("pump_cmp_curve_", "pump_curve_editor")) and "_minor_use_" not in key:
            st.session_state[key] = st.session_state[key]
    st.text_input("Nombre del proyecto / caso", value="Mi sistema de bombeo", key="pump_project_name", max_chars=120)
    stages = ["1 · Líquido", "2 · Tuberías", "3 · Bomba", "4 · Resultados"]
    stage = _render_stepper(stages, key="nav_stage")
    st.caption("Los valores iniciales son un ejemplo. Reemplázalos por los de tu instalación. Los cálculos se actualizan al cambiar un dato.")
    summary_slot = st.container()
    # Interruptor VISIBLE para trabajar sin bomba: antes era un checkbox dentro del paso 3 y no se encontraba.
    no_pump_mode = st.toggle(
        "🚫 Calcular sin bomba (solo la curva de demanda del sistema)",
        key="pump_no_pump_mode",
        help="Apagado: se calcula el punto de operación con la curva de una bomba (paso 3). Encendido: no se usa ninguna bomba; "
        "se calcula la curva de resistencia del sistema (Q vs H requerida) y una tabla descargable para enviar a proveedores.",
    )
    if no_pump_mode:
        st.caption("Modo sin bomba: no se usa ninguna curva de bomba. Apaga el interruptor para volver a calcular con una bomba.")
    use_catalogs = st.toggle(
        "📚 Usar catálogos de bombas (VOGT, Calpeda)",
        value=True, key="pump_use_catalogs",
        help="Apagado: se ocultan el cargador de catálogos (paso 3) y el selector de bombas (paso 4). Sigues calculando con la curva de TU "
        "bomba, que ingresas a mano en el paso 3. Los catálogos son opcionales.",
    )
    def go_stage(index):
        st.session_state.nav_stage = stages[index]
    with st.expander("1 · Líquido y desnivel", expanded=stage == stages[0]):
        st.write("Para agua, basta con indicar su temperatura. El desnivel es la cota del destino menos la cota del origen.")
        fluid = _render_fluid_section("pump")
        desnivel_geometrico_m = st.number_input(
            "Desnivel entre destino y origen (m)",
            value=18.5, step=0.1, key="pump_static_head",
            help="Ejemplo: origen a 100 m y destino a 118,5 m → 18,5 m. No es la longitud de tubería. Si el destino está más abajo, usa un valor negativo.",
        )
        st.caption("Ejemplo: origen 100 m → destino 118,5 m → desnivel +18,5 m.")

        with st.expander("Presión de borde en el origen y el destino (opcional)", expanded=False):
            st.caption(
                "Úsalo cuando el sistema conecta a una red existente con presión conocida en el origen "
                "(p. ej. un tie-in) y debe entregar a una presión mínima en el destino (p. ej. una sala "
                "de proceso). Se convierte a una carga equivalente y se suma al desnivel geométrico; no "
                "se mezcla con la fricción ni con el % de accesorios."
            )
            col_p1, col_p2 = st.columns(2)
            with col_p1:
                p_disponible_bar = st.number_input(
                    "Presión disponible en el origen / Tie-in (bar)",
                    value=0.0, step=0.1, key="pump_p_tiein_bar",
                    help="Presión ya existente en el punto de succión u origen. 0 si el origen es un depósito abierto.",
                )
            with col_p2:
                p_requerida_bar = st.number_input(
                    "Presión requerida en el destino (bar)",
                    value=0.0, step=0.1, key="pump_p_destino_bar",
                    help="Presión mínima exigida en el punto de entrega. 0 si la descarga es abierta.",
                )
            delta_head_m = pressure_boundary_head_m(p_disponible_bar, p_requerida_bar, fluid.density_kg_m3)
            if p_disponible_bar or p_requerida_bar:
                signo = "+" if delta_head_m >= 0 else "−"
                st.caption(
                    f"Ajuste por presión de borde: ({p_requerida_bar:g} − {p_disponible_bar:g}) bar ÷ (ρ·g) = "
                    f"{signo}{abs(delta_head_m):.2f} m sobre el desnivel geométrico. "
                    f"Desnivel efectivo usado en el cálculo: {desnivel_geometrico_m + delta_head_m:.2f} m."
                )
        static_head_m = desnivel_geometrico_m + delta_head_m
        st.button("Continuar a tuberías →", key="nav_to_pipes", on_click=go_stage, args=(1,))
    with st.expander("2 · Tuberías y accesorios", expanded=stage == stages[1]):
        st.write("Comienza con un tramo. Ingresa la longitud real del recorrido y el diámetro INTERIOR, o elige una referencia HDPE PE100 o PEXGOL para cargar sus dimensiones.")
        segments, pn_labels, catalog_rows = _render_segments_section("pump", fluid=fluid)
        st.button("Continuar a bomba →", key="nav_to_pump", on_click=go_stage, args=(2,))
    with st.expander("3 · Datos de la bomba", expanded=stage == stages[2]):
        q_points, h_points, eta_points, degree = [], [], [], 0
        motor_efficiency_pct = flat_efficiency_pct = None
        scenarios = []
        extra_candidates, main_pump_name, min_flow_l_s = [], "Bomba 1", 0.0
        design_flow_l_s = None
        if no_pump_mode:
            design_flow_l_s = st.number_input(
                "Caudal de diseño (L/s)", min_value=0.001, value=1.37, step=0.01, key="pump_design_flow_l_s",
                help="Caudal objetivo de la instalación, independiente de cualquier curva de bomba.",
            )
            st.caption(f"Equivale a {design_flow_l_s * 60:.2f} L/min · {design_flow_l_s * 3.6:.3f} m³/h.")
            st.info(
                "Sin curva de bomba: ve al paso 4 para ver la curva de demanda del sistema, la tabla "
                "descargable y la altura adicional estimada que debería aportar una bomba."
            )
        else:
            st.write("Busca la curva Q–H del fabricante. Haz doble clic en las celdas para reemplazar el ejemplo: Q es caudal en L/s y H es altura en metros. Si no tienes esa curva, solo puedes explorar el ejemplo; no seleccionar tu bomba real.")
            q_points, h_points, eta_points, degree = _render_pump_curve_section("pump")
            if len(q_points) < degree + 1:
                st.error(f"Se necesitan al menos {degree + 1} puntos para un ajuste de grado {degree}.")
                return

            if any(e is None for e in eta_points) and any(e is not None for e in eta_points):
                st.error(
                    "Curva de eficiencia incompleta: o se define eta para TODOS los puntos de la "
                    "curva de bomba, o para NINGUNO (en ese caso se usa un valor constante abajo). "
                    "No se interpola un valor faltante."
                )
                return

            st.markdown("**Eficiencia y velocidad**")
            ef_pump, ef_motor, ef_rpm = st.columns(3)
            if any(e is None for e in eta_points):
                flat_efficiency_pct = ef_pump.number_input(
                    "Eficiencia bomba (%)", min_value=1.0, max_value=100.0, value=75.0, key="pump_eta_flat",
                    help="Valor constante ASUMIDO, no medido por punto. Si ingresas eta en todos los puntos de la curva, se usa esa curva en vez de este valor.",
                )
            else:
                ef_pump.markdown("**Eficiencia bomba**")
                ef_pump.caption("Se usa la curva eta por punto que ingresaste arriba.")
            motor_efficiency_pct = ef_motor.number_input("Eficiencia motor (%)", min_value=1.0, max_value=100.0, value=92.0, key="pump_eta_motor")
            nominal_rpm_input = ef_rpm.number_input(
                "Velocidad nominal (rpm)", min_value=1.0, value=2900.0, key="pump_rpm_nominal",
                help="Velocidad a la que está medida la curva. Solo define la relación de velocidad de los escenarios VDF (rpm ÷ nominal); no cambia el resultado nominal.",
            )
            st.caption("P_elec = ρ·g·Q·H / (η_bomba · η_motor)")
            with st.expander("Escenarios de velocidad (VDF) y bombas en serie / paralelo"):
                scenarios = _render_scenarios_section("pump", nominal_rpm_input)
            with st.expander("Comparar con otras bombas candidatas (opcional)"):
                extra_candidates, main_pump_name, min_flow_l_s = _render_candidates_section("pump_cmp", motor_efficiency_pct)

        base_curve = PumpCurve(
            points=tuple(
                PumpCurvePoint(flow_m3_s=q / 1000.0, head_m=h, efficiency=(e / 100.0 if e is not None else None))
                for q, h, e in zip(q_points, h_points, eta_points)
            ),
            label="Bomba nominal",
        )
        st.button("Ver resultados →", key="nav_to_results", on_click=go_stage, args=(3,))

    if st.session_state.get("pump_fluid_incomplete", False):
        return

    with st.expander("Resumen de los datos ingresados", expanded=stage == stages[3]):
        desnivel_label = "Desnivel" if static_head_m == desnivel_geometrico_m else "Desnivel efectivo (incl. presión de borde)"
        bomba_label = f"caudal de diseño {design_flow_l_s:g} L/s (sin bomba)" if no_pump_mode else f"{len(q_points)} puntos de bomba"
        st.write(f"{fluid.name} · {fluid.temperature_c:g} °C · {desnivel_label} {static_head_m:.2f} m · {len(segments)} tramo(s) · {bomba_label}")
        st.dataframe([{"Tramo": seg.label, "Longitud (m)": seg.length_m, "DI usado (mm)": seg.inside_diameter_mm, "ΣK": _sigma_k_display(seg)} for seg in segments], hide_index=True)
    q_max_curve = (design_flow_l_s / 1000.0 * 2.0) if no_pump_mode else (max(q_points) / 1000.0)
    flow_range = np.linspace(0.0, q_max_curve * 1.05, 60).tolist()
    system_points = build_system_curve(
        segments, static_head_m, fluid.density_kg_m3, fluid.viscosity_pa_s, flow_range
    )
    system_q = [p.flow_m3_s for p in system_points]
    system_h = [p.total_head_m for p in system_points]

    def system_head_fn(q: float) -> float:
        return float(np.interp(q, system_q, system_h))

    flow_unit = st.session_state.get("pump_flow_unit", "L/s")
    flow_scale = 60.0 if flow_unit == "L/min" else 1.0

    def _q_disp(q_m3_s: float) -> float:
        return q_m3_s * 1000.0 * flow_scale

    def _fmt_q(q_l_s: float) -> str:
        return f"{q_l_s * flow_scale:.2f} {flow_unit}"

    system_losses = [sum(e.total_head_loss_m for e in p.segment_evaluations) for p in system_points]
    system_velocities = [
        "; ".join(f"{e.velocity_m_s:.2f}" for e in p.segment_evaluations) if p.segment_evaluations else "0.00"
        for p in system_points
    ]

    results = []
    fig = go.Figure()
    # Cuadricula de caudal comun y densa SOLO para dibujar: el cuadro de hover unificado muestra
    # el valor de cada curva exactamente al mismo Q. Los calculos siguen usando system_q/system_h.
    scenario_q_bounds = [max(p.flow_m3_s for p in _apply_scenario(base_curve, sc).points) * 1.2 for sc in scenarios] if scenarios else []
    chart_q_max = max([flow_range[-1]] + scenario_q_bounds)
    chart_grid = np.linspace(0.0, chart_q_max, 241)
    sys_grid = chart_grid[chart_grid <= flow_range[-1] + 1e-12]
    dense_sys = build_system_curve(segments, static_head_m, fluid.density_kg_m3, fluid.viscosity_pa_s, sys_grid.tolist())
    dense_losses = [sum(e.total_head_loss_m for e in p.segment_evaluations) for p in dense_sys]
    dense_velocities = [
        "; ".join(f"{e.velocity_m_s:.2f}" for e in p.segment_evaluations) if p.segment_evaluations else "0.00"
        for p in dense_sys
    ]
    sys_x = [_q_disp(p.flow_m3_s) for p in dense_sys]
    sys_y = [p.total_head_m for p in dense_sys]
    fig.add_trace(go.Scatter(
        x=sys_x, y=sys_y, name="Sistema", line=dict(color="orange", width=3),
        hovertemplate="%{y:.2f} m",
    ))
    # Filas auxiliares SOLO para el cuadro de hover (invisibles, sin leyenda, fuera del PDF): asi cada
    # fila del cuadro es corta y el detalle del sistema queda ordenado en vez de una linea larguisima.
    for helper_name, helper_data, helper_template in (
        ("   ↳ pérdidas en tubería", dense_losses, "%{customdata:.2f} m"),
        ("   ↳ velocidad", dense_velocities, "%{customdata} m/s"),
    ):
        fig.add_trace(go.Scatter(
            x=sys_x, y=sys_y, mode="lines", name=helper_name, customdata=helper_data, hovertemplate=helper_template,
            line=dict(width=0, color="rgba(0,0,0,0)"), showlegend=False, meta="hover_helper",
        ))

    nominal_shutoff_head_m = None
    comparison_rows: list[dict] = []
    for scenario in scenarios:
        curve = _apply_scenario(base_curve, scenario)
        curve_q = [p.flow_m3_s for p in curve.points]
        curve_h = [p.head_m for p in curve.points]
        try:
            fit = fit_polynomial(curve_q, curve_h, degree)
        except ValueError as exc:
            st.error(f"{scenario['label']}: {exc}")
            continue

        def pump_head_fn(q: float, _fit=fit) -> float:
            return _fit.evaluate(q)

        if scenario["label"] == "Nominal":
            nominal_shutoff_head_m = fit.evaluate(0.0)
            if min(curve_q) > 0:
                st.caption(
                    f"⚠ La curva de bomba no incluye Q=0: el shutoff head usado para el "
                    f"chequeo de presión ({nominal_shutoff_head_m:.2f} m) es una EXTRAPOLACIÓN "
                    "del ajuste, no un dato medido."
                )

        q_bound = max(curve_q) * 1.2
        op = solve_operating_point(pump_head_fn, system_head_fn, q_min=0.0, q_max=q_bound)

        q_plot = chart_grid[chart_grid <= q_bound + 1e-12]
        trace_name = scenario["label"]
        if scenario["label"] == "Nominal" and len(scenarios) > 1:
            trace_name = f"Nominal · {st.session_state.get('pump_rpm_nominal', 2900.0):g} rpm"
        fig.add_trace(go.Scatter(
            x=[_q_disp(q) for q in q_plot], y=[pump_head_fn(q) for q in q_plot], name=trace_name,
            hovertemplate="%{y:.2f} m",
        ))

        if op.found:
            if flat_efficiency_pct is not None:
                eta = flat_efficiency_pct / 100.0
            else:
                pt_q = [p.flow_m3_s for p in curve.points]
                pt_eta = [p.efficiency for p in curve.points]
                eta = float(np.interp(op.flow_m3_s, pt_q, pt_eta))
            power = compute_power(fluid.density_kg_m3, op.flow_m3_s, op.head_m, eta, motor_efficiency_pct / 100.0)
            op_hover = (
                f"Q={_q_disp(op.flow_m3_s):.2f} {flow_unit}<br>H={op.head_m:.2f} m<br>"
                f"η bomba={eta * 100:.1f}%<br>P eléctrica={power.electrical_power_w / 1000:.2f} kW"
            )
            fig.add_trace(go.Scatter(
                x=[_q_disp(op.flow_m3_s)], y=[op.head_m], mode="markers", marker=dict(size=10),
                name=f"{trace_name} · operación", showlegend=False,
                hovertext=[op_hover], hovertemplate="%{hovertext}",
            ))
            results.append(
                {
                    "Escenario": scenario["label"],
                    "Q (L/s)": round(op.flow_m3_s * 1000, 2),
                    "H (m)": round(op.head_m, 2),
                    "eta bomba (%)": round(eta * 100, 1),
                    "P hidráulica (kW)": round(power.hydraulic_power_w / 1000, 2),
                    "P eléctrica (kW)": round(power.electrical_power_w / 1000, 2),
                    "P eje (kW)": round(power.shaft_power_w / 1000, 2),
                    "P eléctrica (HP)": round(power.electrical_power_w / 745.699872, 2),
                    "Velocidad por tramo (m/s)": "; ".join(f"{seg.label}: {op.flow_m3_s / seg.area_m2:.3f}" for seg in segments),
                    "Relación de velocidad": scenario["phi"],
                    "Estado": "equilibrio",
                }
            )
        else:
            reason_text = explain_no_intersection(pump_head_fn(0.0), system_head_fn(0.0), q_bound * 1000)
            results.append(
                {
                    "Escenario": scenario["label"], "Q (L/s)": None, "H (m)": None, "eta bomba (%)": None,
                    "P hidráulica (kW)": None, "P eléctrica (kW)": None, "Estado": "SIN INTERSECCION",
                    "Motivo": reason_text,
                }
            )

    nominal = next((r for r in results if r["Escenario"] == "Nominal" and r["Q (L/s)"] is not None), None)
    design_eval = None
    nominal_for_checks = nominal
    if no_pump_mode and design_flow_l_s:
        design_eval = evaluate_system(segments, design_flow_l_s / 1000.0, static_head_m, fluid.density_kg_m3, fluid.viscosity_pa_s)
        nominal_for_checks = {"Q (L/s)": design_flow_l_s, "H (m)": design_eval.total_head_m}

    with summary_slot:
        with st.container(border=True):
            st.caption("📊 RESUMEN — se actualiza con cualquier dato que cambies, en cualquier paso")
            s1, s2, s3 = st.columns(3)
            if nominal:
                s1.metric("Caudal", _fmt_q(nominal['Q (L/s)']))
                s2.metric("Altura", f"{nominal['H (m)']:.2f} m")
                s3.metric("Potencia hidráulica", f"{nominal['P hidráulica (kW)']:.2f} kW")
            elif no_pump_mode and design_eval is not None:
                s1.metric("Caudal de diseño", _fmt_q(design_flow_l_s))
                s2.metric("Altura adicional", f"{design_eval.total_head_m:.2f} m.c.a.")
                s3.metric(
                    "Potencia hidráulica",
                    f"{hydraulic_power_w(fluid.density_kg_m3, design_flow_l_s / 1000.0, design_eval.total_head_m) / 1000:.2f} kW",
                )
            else:
                s1.metric("Caudal", "—")
                s2.metric("Altura", "—")
                s3.metric("Potencia hidráulica", "—")
                st.caption("Completa el líquido, la tubería y la bomba (o el caudal de diseño) para ver el resultado aquí.")
            loaded_pump = st.session_state.get("pump_catalog_loaded")
            if loaded_pump and nominal and not no_pump_mode:
                lo_q, hi_q = loaded_pump["rango_recomendado_l_s"]
                if not (lo_q - 1e-6 <= nominal["Q (L/s)"] <= hi_q + 1e-6):
                    st.warning(
                        f"El punto de operación ({nominal['Q (L/s)']:.2f} L/s) está FUERA del rango recomendado por el fabricante para "
                        f"{loaded_pump.get('fabricante', 'VOGT')} {loaded_pump['modelo']} {loaded_pump.get('rodete_texto', loaded_pump['rodete'])} ({lo_q:.2f} a {hi_q:.2f} L/s): el resultado "
                        "extrapola el ajuste de la curva y no debe usarse para seleccionar."
                    )

    with st.expander("4 · Resultados, verificaciones y descarga", expanded=stage == stages[3]):
        with st.container(border=True):
            if no_pump_mode:
                st.subheader("Demanda del sistema (sin bomba seleccionada)")
            else:
                st.subheader("Punto de operación")
            if nominal:
                flow, head, power = st.columns(3)
                flow.metric("Caudal", _fmt_q(nominal['Q (L/s)']))
                head.metric("Altura", f"{nominal['H (m)']:.2f} m")
                power.metric("Potencia eléctrica", f"{nominal['P eléctrica (kW)']:.2f} kW")
                summary_detail = evaluate_system(segments, nominal["Q (L/s)"] / 1000, static_head_m, fluid.density_kg_m3, fluid.viscosity_pa_s)
                more = st.columns(3)
                more[0].metric("Pérdidas por fricción", f"{sum(e.friction_head_loss_m for e in summary_detail.segment_evaluations):.2f} m")
                more[1].metric("Pérdidas por accesorios y equipos", f"{sum(e.minor_head_loss_m for e in summary_detail.segment_evaluations):.2f} m")
                more[2].metric("Desnivel estático", f"{static_head_m:.2f} m")
                powers = st.columns(3)
                powers[0].metric("Potencia hidráulica", f"{nominal['P hidráulica (kW)']:.2f} kW")
                powers[1].metric("Potencia al eje", f"{nominal['P eje (kW)']:.2f} kW")
                powers[2].metric("Potencia eléctrica", f"{nominal['P eléctrica (HP)']:.2f} HP")

            elif no_pump_mode and design_eval is not None:
                st.caption(
                    "Esto es la demanda del sistema a tu caudal de diseño — no es un punto de "
                    "equilibrio con una curva de bomba real, porque todavía no ingresaste una."
                )
                hf_total = sum(e.friction_head_loss_m for e in design_eval.segment_evaluations)
                hs_total = sum(e.minor_head_loss_m for e in design_eval.segment_evaluations)
                r1 = st.columns(3)
                r1[0].metric("Caudal de diseño", _fmt_q(design_flow_l_s), help=f"{design_flow_l_s:.4f} L/s · {design_flow_l_s * 3.6:.3f} m³/h · {design_flow_l_s * 60:.1f} L/min")
                r1[1].metric("Desnivel geométrico", f"{desnivel_geometrico_m:.2f} m")
                if p_disponible_bar or p_requerida_bar:
                    r1[2].metric("Ajuste por presión de borde", f"{delta_head_m:+.2f} m")
                else:
                    r1[2].metric("Presión de borde", "no definida")
                r2 = st.columns(3)
                r2[0].metric("Pérdida por fricción", f"{hf_total:.2f} m")
                r2[1].metric("Pérdida/estimación accesorios", f"{hs_total:.2f} m")
                r2[2].metric("Altura adicional estimada de bomba", f"{design_eval.total_head_m:.2f} m.c.a.")
                if design_eval.total_head_m <= 0:
                    st.success(
                        f"Con estos datos, la presión/desnivel disponible ya cubriría la demanda al "
                        f"caudal de diseño — no se requeriría bombeo adicional (margen "
                        f"{abs(design_eval.total_head_m):.2f} m.c.a.)."
                    )
                else:
                    st.caption(
                        "Resultado preliminar: pérdidas por fricción (Darcy-Weisbach/Colebrook-White) más "
                        "la pérdida o estimación de accesorios configurada por tramo. Supone que la presión "
                        "de borde ingresada se mantiene constante al caudal de diseño — verifica con el "
                        "proveedor de la red si esa presión cae al circular ese caudal."
                    )
            else:
                st.info("No hay un punto de equilibrio. Revisa la curva y el desnivel de tu sistema.")
            st.radio(
                "Unidad de caudal (gráfico y resúmenes)", ["L/s", "L/min"], horizontal=True, key="pump_flow_unit",
                help="Cambia el caudal mostrado en el gráfico, el resumen de arriba y los resultados — sin tener que convertir a mano.",
            )
            with st.expander("Formato y descarga de la gráfica"):
                st.caption("Los campos de texto que dejes vacíos usan el texto automático (el que ves en gris).")
                chart_title = st.text_input("Título de la gráfica", value="Curva de bombeo · BESB Piping", key="pump_chart_title")
                xt_col, yt_col = st.columns(2)
                x_title_text = xt_col.text_input("Texto del eje horizontal", value="", placeholder=f"Caudal ({flow_unit})", key="pump_chart_xtitle").strip() or f"Caudal ({flow_unit})"
                y_title_text = yt_col.text_input("Texto del eje vertical", value="", placeholder="Altura (m)", key="pump_chart_ytitle").strip() or "Altura (m)"
                legend_traces = [t for t in fig.data if t.showlegend is not False and t.mode != "markers"]
                if legend_traces:
                    st.markdown("**Nombres de las curvas en la leyenda**")
                    name_cols = st.columns(min(len(legend_traces), 3))
                    for i, trace in enumerate(legend_traces):
                        typed = name_cols[i % len(name_cols)].text_input(
                            f"Nombre de la curva {i + 1}", value="", placeholder=str(trace.name), key=f"pump_chart_legend_{i}",
                        ).strip()
                        if typed:
                            trace.name = typed
                font_label = st.selectbox("Tipo de letra", list(_CHART_FONTS), key="pump_chart_font_family")
                chart_font_family = _CHART_FONTS[font_label]
                sz1, sz2, sz3, sz4 = st.columns(4)
                title_size = sz1.number_input("Tamaño del título", min_value=10, max_value=32, value=22, key="pump_chart_title_size")
                chart_font_size = sz2.number_input("Tamaño de los textos de ejes", min_value=10, max_value=32, value=16, key="pump_chart_font_size")
                tick_size = sz3.number_input("Tamaño de los números", min_value=8, max_value=28, value=14, key="pump_chart_tick_size")
                legend_size = sz4.number_input("Tamaño de la leyenda", min_value=8, max_value=32, value=16, key="pump_chart_legend_size")
                style_b, style_c = st.columns(2)
                system_color = style_b.color_picker("Color del sistema", value="#526578", key="pump_chart_system_color")
                pump_color = style_c.color_picker("Color de la bomba", value="#155A8A", key="pump_chart_pump_color")
                export_format = st.selectbox("Formato de descarga", ["png", "svg"], key="pump_chart_format")
                st.caption("Si el tipo de letra elegido no está instalado en tu equipo se usa una alternativa similar. Sin logo. Descarga con el icono de cámara sobre la gráfica: PNG de alta resolución o SVG vectorial.")
            fig.data[0].line.color = system_color
            palette = [pump_color] + _SCENARIO_COLORS_TAIL
            color_index = -1
            for trace in fig.data[1:]:
                if trace.meta == "hover_helper":
                    continue  # fila auxiliar del hover: no es una curva
                if trace.mode != "markers":
                    color_index += 1
                    trace.line.color = palette[color_index % len(palette)]
                else:
                    trace.marker.color = palette[color_index % len(palette)]
            text_color = "#e6edf5" if dark_mode else "#111111"
            fig.update_layout(
                title=dict(text=chart_title, x=0.5, xanchor="center", xref="paper", font=dict(family=chart_font_family, size=title_size, color=text_color)),
                height=480,
                margin=dict(l=25, r=25, t=max(70, title_size + 50), b=int(tick_size * 1.5 + chart_font_size * 1.7 + legend_size * 1.9 + 30)),
                legend=dict(orientation="h", x=0.5, xanchor="center", y=0.0, yref="container", yanchor="bottom", font=dict(family=chart_font_family, size=legend_size, color=text_color)),
                template="plotly_dark" if dark_mode else "plotly_white",
                font=dict(family=chart_font_family, size=chart_font_size, color=text_color),
                paper_bgcolor="#121d2c" if dark_mode else "white", plot_bgcolor="#121d2c" if dark_mode else "white",
                hovermode="x unified",
                hoverlabel=dict(
                    font=dict(family=chart_font_family, size=chart_font_size),
                    bgcolor="#1c2e40" if dark_mode else "white",
                    bordercolor="#5c6f82" if dark_mode else "#333333",
                ),
            )
            fig.update_xaxes(
                title=dict(text=x_title_text, font=dict(family=chart_font_family, size=chart_font_size)), hoverformat=".2f",
                tickfont=dict(family=chart_font_family, size=tick_size),
                showline=True, linecolor="#5c6f82" if dark_mode else "#333333", ticks="outside", gridcolor="#223349" if dark_mode else "#e4e4e4",
                showspikes=True, spikemode="across", spikesnap="cursor", spikethickness=1, spikedash="dot", spikecolor="#8a9bb0",
            )
            fig.update_yaxes(
                title=dict(text=y_title_text, font=dict(family=chart_font_family, size=chart_font_size)),
                tickfont=dict(family=chart_font_family, size=tick_size),
                showline=True, linecolor="#5c6f82" if dark_mode else "#333333", ticks="outside", gridcolor="#223349" if dark_mode else "#e4e4e4",
                showspikes=True, spikemode="across", spikesnap="cursor", spikethickness=1, spikedash="dot", spikecolor="#8a9bb0",
            )
            st.plotly_chart(fig, use_container_width=True, theme=None, key="pump_operating_chart", config={
                "displaylogo": False,
                "toImageButtonOptions": {"format": export_format, "filename": "BESB_Piping_curva", "width": 1600, "height": 1000, "scale": 2 if export_format == "png" else 1},
            })
            st.caption("El cruce de las curvas indica el caudal y la altura de funcionamiento. Pasa el mouse sobre cualquier curva o el punto de operación para ver el detalle.")
            with st.container(border=True):
                st.caption("Resultado (mismo valor que arriba, repetido aquí para no tener que subir a mirarlo)")
                if nominal:
                    rc1, rc2, rc3 = st.columns(3)
                    rc1.metric("Caudal", _fmt_q(nominal["Q (L/s)"]))
                    rc2.metric("Altura", f"{nominal['H (m)']:.2f} m")
                    rc3.metric("Potencia eléctrica", f"{nominal['P eléctrica (kW)']:.2f} kW")
                elif no_pump_mode and design_eval is not None:
                    rc1, rc2, rc3 = st.columns(3)
                    rc1.metric("Caudal de diseño", _fmt_q(design_flow_l_s))
                    rc2.metric("Altura adicional", f"{design_eval.total_head_m:.2f} m.c.a.")
                    rc3.metric(
                        "Potencia hidráulica",
                        f"{hydraulic_power_w(fluid.density_kg_m3, design_flow_l_s / 1000.0, design_eval.total_head_m) / 1000:.2f} kW",
                    )
                else:
                    st.caption("— sin punto de operación válido todavía —")
            demand_csv = "Q (L/s),H requerida (m)\n" + "\n".join(f"{q * 1000:.3f},{h:.3f}" for q, h in zip(system_q, system_h))
            st.download_button(
                "📥 Descargar tabla de demanda del sistema (CSV)", data=demand_csv,
                file_name="BESB_Piping_curva_demanda.csv", mime="text/csv", key="pump_demand_csv",
                help="Caudal vs. altura requerida por el sistema, sin depender de una curva de bomba — útil para enviar a proveedores.",
            )
            if no_pump_mode and design_flow_l_s:
                # Especificacion de la bomba requerida (curva del sistema EXACTA: la interpolada se aplana fuera de su rango muestreado)
                render_bomba_requerida(
                    lambda q_ls: evaluate_system(segments, q_ls / 1000.0, static_head_m, fluid.density_kg_m3, fluid.viscosity_pa_s).total_head_m,
                    design_flow_l_s, fluid.density_kg_m3, segments[-1].inside_diameter_mm, dark_mode, chart_font_family, text_color,
                )
            catalog_default_q = (nominal["Q (L/s)"] if nominal else (design_flow_l_s if (no_pump_mode and design_flow_l_s) else 10.0))
            if use_catalogs:
                catalog_selection_rows = render_catalog_selector(
                    system_head_fn, system_q, system_h, fluid.density_kg_m3, st.session_state.get("pump_eta_motor", 92.0), catalog_default_q,
                    flow_unit, flow_scale, dark_mode, chart_font_family, text_color,
                )
            if not no_pump_mode:
                with st.expander("Comparación de escenarios VDF", expanded=len(results) > 1):
                    st.dataframe(results, use_container_width=True, hide_index=True)
                if extra_candidates:
                    comparison_rows = _render_pump_comparison(
                        [_main_candidate(main_pump_name, base_curve, degree, motor_efficiency_pct, flat_efficiency_pct)] + extra_candidates,
                        system_head_fn, system_q, system_h, fluid.density_kg_m3, min_flow_l_s,
                        flow_unit, flow_scale, dark_mode, chart_font_family, text_color,
                    )
            if any(catalog_rows):
                st.caption("Catálogos · datos preliminares pendientes de revisión humana.")

        _render_energy_profile(segments, fluid, nominal_for_checks, desnivel_geometrico_m, dark_mode=dark_mode, no_pump_mode=no_pump_mode, inlet_pressure_head_bar=p_disponible_bar)
        _render_formula_guide(fluid, segments, nominal, q_points, h_points, degree)
        st.subheader("5 · Verificaciones y descarga")
        st.caption("Después de revisar el caudal, comprueba presión, velocidad y, si tienes los datos, succión y cierre de válvulas.")
        with st.expander("Detalle por tramo: velocidad, pérdidas y clase de presión", expanded=True):
            st.subheader("Detalle por tramo (al caudal de diseño)" if no_pump_mode else "Detalle por tramo (en el punto de operación nominal)")
            col_vmin, col_vmax = st.columns(2)
            v_min = col_vmin.number_input("Velocidad mínima recomendada (m/s) — guía, no norma", min_value=0.0, value=DEFAULT_MIN_VELOCITY_M_S, key="pump_vmin")
            v_max = col_vmax.number_input("Velocidad máxima recomendada (m/s) — guía, no norma", min_value=0.1, value=DEFAULT_MAX_VELOCITY_M_S, key="pump_vmax")

            velocity_checks = []
            if nominal_for_checks:
                q_op = nominal_for_checks["Q (L/s)"] / 1000.0
                detail = evaluate_system(segments, q_op, static_head_m, fluid.density_kg_m3, fluid.viscosity_pa_s)
                rows = []
                for i, (seg, ev) in enumerate(zip(segments, detail.segment_evaluations)):
                    vcheck = check_velocity(ev.label, ev.velocity_m_s, v_min, v_max)
                    velocity_checks.append(vcheck)
                    rows.append(
                        {
                            "Tramo": ev.label, "L (m)": seg.length_m, "DI (mm)": seg.inside_diameter_mm,
                            "Tubería": catalog_rows[i].get("material", "PEXGOL") if catalog_rows[i] else "Dimensiones manuales",
                            "Clase": pn_labels[i], "ΣK": _sigma_k_display(seg),
                            "v (m/s)": round(ev.velocity_m_s, 3), "v OK?": vcheck.status, "Re": f"{ev.reynolds:.3e}",
                            "Regimen": ev.regime.value, "f": round(ev.friction_factor, 4),
                            "hf (m)": round(ev.friction_head_loss_m, 3), "hs (m)": round(ev.minor_head_loss_m, 3),
                            "Convergio": ev.friction_converged,
                        }
                    )
                st.caption(
                    "**v OK?**: velocidad dentro (OK) o fuera (BAJA/ALTA) del rango de arriba. "
                    "**Regimen**: cómo se mueve el fluido — *turbulento* es lo normal en la mayoría de líneas de impulsión; "
                    "*laminar* es movimiento ordenado (típico solo a muy baja velocidad); *transicional* es una zona "
                    "intermedia donde ninguna fórmula de fricción es del todo confiable."
                )
                show_technical = st.checkbox(
                    "Mostrar columnas técnicas (Reynolds, factor de fricción f, ΣK, convergencia)",
                    value=False, key="pump_tech_detail",
                )
                simple_columns = ["Tramo", "L (m)", "DI (mm)", "Tubería", "Clase", "v (m/s)", "v OK?", "Regimen", "hf (m)", "hs (m)"]
                display_rows = rows if show_technical else [{k: r[k] for k in simple_columns} for r in rows]
                st.dataframe(display_rows, use_container_width=True, hide_index=True)
                for ev in detail.segment_evaluations:
                    if not ev.friction_converged or ev.regime.value == "transicional":
                        st.warning(f"{ev.label}: {ev.friction_note}")
                for vcheck in velocity_checks:
                    if vcheck.status == "BAJA":
                        st.warning(f"{vcheck.label}: v={vcheck.velocity_m_s:.3f} m/s por debajo de {vcheck.min_velocity_m_s:g} m/s — riesgo de sedimentacion/deposito.")
                    elif vcheck.status == "ALTA":
                        st.warning(f"{vcheck.label}: v={vcheck.velocity_m_s:.3f} m/s por encima de {vcheck.max_velocity_m_s:g} m/s — riesgo de erosion/golpe de ariete mas severo.")
            else:
                st.info("Sin punto de operación nominal (ver estado en la tabla de resultados) — no se muestra detalle por tramo.")

        with st.expander("Presión admisible de las tuberías"):
            pressure_checks = _render_pressure_rating_section("pump", segments, pn_labels, nominal_shutoff_head_m, fluid, desnivel_geometrico_m, catalog_rows, inlet_pressure_head_bar=p_disponible_bar)
        npsh_result = _render_npsh_section("pump", fluid, nominal_for_checks)
        surge_result = _render_surge_section("pump", segments, fluid, nominal_for_checks, catalog_rows)

        st.subheader("Resumen de tu sistema")
        if any(catalog_rows):
            st.warning("Caso PRELIMINAR: contiene datos de catálogo pendientes de revisión.")
        st.markdown(_build_executive_summary(nominal, results, npsh_result, segments, velocity_checks, pressure_checks, surge_result, no_pump_mode=no_pump_mode, design_eval=design_eval, design_flow_l_s=design_flow_l_s))

        _render_export_section("pump", fluid, segments, pn_labels, static_head_m, q_points, h_points, eta_points, degree, results, nominal, npsh_result, pressure_checks, surge_result, catalog_rows, fig, scenarios, comparison_rows=comparison_rows, desnivel_geometrico_m=desnivel_geometrico_m, p_disponible_bar=p_disponible_bar, p_requerida_bar=p_requerida_bar, no_pump_mode=no_pump_mode, design_flow_l_s=design_flow_l_s)


def _render_fluid_section(key_prefix: str) -> FluidProperties:
    st.session_state[f"{key_prefix}_fluid_incomplete"] = False
    st.markdown("**Fluido**")
    liquid = st.selectbox("Líquido a bombear", ["Agua", "Agua salina", "Agua con glicol", "Aceite", "Diésel", "Etanol", "Glicerina", "Otro líquido"], key=f"{key_prefix}_liquid")
    st.caption("Agua: propiedades calculadas por temperatura. Para otros líquidos ingresa densidad y viscosidad de su ficha técnica a la temperatura de operación; el nombre no asigna propiedades automáticamente.")
    col1, col2, col3 = st.columns(3)
    override = col1.checkbox("Ingresar propiedades manualmente", key=f"{key_prefix}_fluid_custom")
    custom = liquid != "Agua" or override
    if custom:
        name = st.text_input("Nombre de tu líquido", key=f"{key_prefix}_fluid_name") if liquid == "Otro líquido" else liquid
        density = col2.number_input("Densidad (kg/m3)", min_value=1.0, value=None, placeholder="Dato de tu ficha técnica", key=f"{key_prefix}_fluid_density")
        viscosity = col3.number_input("Viscosidad dinamica (Pa.s)", min_value=1e-6, value=None, placeholder="Dato de tu ficha técnica", format="%.6f", key=f"{key_prefix}_fluid_visc")
        temperature = col1.number_input("Temperatura (C)", value=20.0, key=f"{key_prefix}_fluid_temp_custom")
        st.caption("Conversión: 1 cP = 0,001 Pa·s. Modelo para líquidos newtonianos; no representa pulpas o lodos no newtonianos.")
        if density is None or viscosity is None or not name.strip():
            st.info("Completa nombre, densidad y viscosidad para calcular con este líquido.")
            st.session_state[f"{key_prefix}_fluid_incomplete"] = True
        # Placeholders only keep the downstream input widgets mounted. No calculation
        # or export is allowed until the real properties are supplied.
        fluid = custom_fluid((name.strip() or "Personalizado") + (" (propiedades manuales)" if liquid == "Agua" else ""), density if density is not None else 1000.0, viscosity if viscosity is not None else 0.001, temperature)
        st.warning(f"{fluid.source}")
    else:
        temperature = col2.number_input("Temperatura (C)", min_value=0.0, max_value=100.0, value=20.0, key=f"{key_prefix}_fluid_temp")
        try:
            fluid = water_properties(temperature)
        except TemperatureOutOfRangeError as exc:
            st.error(str(exc))
            st.stop()
        col3.caption(f"rho={fluid.density_kg_m3:.1f} kg/m3 · mu={fluid.viscosity_pa_s * 1000:.4f} mPa.s")
        st.caption(f"Fuente: {fluid.source}")
    return fluid


def _render_segments_section(key_prefix: str, show_pressure_class: bool = True, fluid=None):
    st.markdown("**Tuberías de impulsión**")
    st.caption("Añade un tramo cuando cambie el diámetro o el material de la línea. Modelo de tramos en serie, sin ramificaciones.")
    n_segments = st.number_input("Numero de tramos", min_value=1, max_value=12, value=1, step=1, key=f"{key_prefix}_n_segments")
    segments = []
    pn_labels = []
    catalog_rows = []
    total_length = 0.0
    for i in range(int(n_segments)):
        with st.expander(f"Tramo {i + 1}", expanded=(i == 0)):
            source = st.selectbox("Origen de dimensiones", ["Manual", "HDPE PE100 · Duratec", "PEXGOL 2023 (borrador)"], key=f"{key_prefix}_source_{i}")
            row = None
            length = st.number_input("Longitud (m)", min_value=0.1, value=1250.0 if i == 0 else 100.0, key=f"{key_prefix}_len_{i}")
            if source == "HDPE PE100 · Duratec":
                catalog = load_hdpe_catalog()
                pairs = sorted({(r['sdr'], r['pressure_class']) for r in catalog['rows']}, reverse=True)
                sdr, pn = st.selectbox("SDR / presión nominal a 20 °C", pairs, index=3, format_func=lambda v: f"SDR {v[0]:g} · PN {v[1]:g} bar", key=f"{key_prefix}_hdpe_sdr_{i}")
                options = [r for r in catalog['rows'] if r['sdr'] == sdr]
                selected = st.selectbox("Diámetro exterior HDPE (mm)", [r['outside_diameter_mm'] for r in options], index=next((j for j,r in enumerate(options) if r['outside_diameter_mm']==250),0), key=f"{key_prefix}_hdpe_de_{i}_{sdr}")
                row = dict(next(r for r in options if r['outside_diameter_mm']==selected))
                row['provenance'] = {'document':catalog['document'], 'page':'10', 'section':catalog['section']}
                row['source_sha256'] = catalog['sha256']
                row['allowable_pressure_bar'] = hdpe_pressure_limit(row, fluid)
                row['pressure_source'] = 'Tabla 5.1.1: PN de referencia para agua a 20 °C; sin derateo'
                di = row['inside_diameter_mm']
                st.success(f"DI para el cálculo: {di:g} mm = {selected:g} − 2 × {row['wall_thickness_mm']:g}")
                st.caption("Duratec · tabla 5.1.1, página 10. Espesor mínimo publicado; DI calculado sin tolerancias. Transcripción pendiente de revisión; disponibilidad comercial no verificada.")
                for issue in row['issues']:
                    st.warning(issue)
                if row['allowable_pressure_bar'] is None:
                    st.caption("PN no evaluada para este líquido/temperatura: la referencia disponible corresponde a agua a 20 °C.")
                roughness = st.number_input("Rugosidad HDPE (mm) · supuesto editable", min_value=0.0, value=0.007, format="%.4f", key=f"{key_prefix}_hdpe_rough_{i}", help="Valor inicial del ejemplo, no extraído de la tabla dimensional. Ajustar al estado de servicio.")
                row['roughness_used_mm'] = roughness
                row['roughness_source'] = 'Supuesto editable del usuario; no procede de la tabla dimensional'
                pn_label = f"HDPE PE100 PN {pn:g}"
            elif source == "PEXGOL 2023 (borrador)":
                catalog = load_pexgol_catalog()
                cls = st.selectbox("Clase PEXGOL", CLASSES, index=2, key=f"{key_prefix}_pex_class_{i}")
                options = [r for r in catalog["rows"] if r["pressure_class"] == cls]
                selected = st.selectbox("Referencia / diametro exterior", range(len(options)),
                    format_func=lambda j: f"DE {options[j]['outside_diameter_mm']:g} mm | {options[j]['catalog_code']}",
                    key=f"{key_prefix}_pex_ref_{i}_{cls}")
                row = dict(options[selected])
                row["provenance"] = asdict(catalog_provenance(row["page"]))
                row["source_sha256"] = catalog["sha256"]
                st.caption("Catálogo preliminar · datos pendientes de revisión humana.")
                st.write(f"DI publicado: {row['inside_diameter_mm']:g} mm · Espesor: {row['wall_thickness_mm']:g} mm · SDR {row['sdr']:g} · Pagina {row['page']}")
                for issue in row["issues"]:
                    st.warning(issue)
                if row['availability'] != 'standard':
                    st.caption("Disponibilidad: " + ("bajo pedido especial" if row['availability'] == 'special_order' else "cantidad mínima requerida"))
                di = row["inside_diameter_mm"]
                roughness = st.number_input("Rugosidad PEXGOL (mm)", min_value=0.0, value=0.0007, format="%.5f", key=f"{key_prefix}_pex_rough_{i}")
                st.caption("Pagina 23: 0,0005–0,0007 mm. Se propone el extremo superior; editable segun servicio.")
                row['roughness_used_mm'] = roughness
                row['roughness_source'] = 'p. 23; extremo superior propuesto o valor editado por usuario'
                row['allowable_pressure_bar'] = None
                if fluid is not None and fluid.name == 'Agua':
                    try:
                        pressure, ref_temp = allowed_pressure_bar(cls, fluid.temperature_c)
                        row.update(allowable_pressure_bar=pressure, design_temperature_c=fluid.temperature_c, table_temperature_c=ref_temp, pressure_source='Tabla 9.1, p. 9, agua, C=1.25')
                        st.caption(f"Presión admisible preliminar: {pressure:g} bar a temperatura tabulada {ref_temp} C (escalón superior, sin interpolar).")
                    except ValueError as exc:
                        st.warning(str(exc))
                elif fluid is not None:
                    st.warning("Tabla 9.1 solo para agua. Presión admisible no evaluada para fluido personalizado.")
                pn_label = f"PEXGOL Clase {cls}"
            else:
                col2, col3 = st.columns(2)
                di = col2.number_input("Diametro interior (mm)", min_value=1.0, value=250.0, key=f"{key_prefix}_di_{i}", help="Usa el diámetro libre por donde circula el agua. No ingreses el diámetro exterior ni el DN sin comprobar su equivalencia.")
                roughness = col3.number_input("Rugosidad absoluta (mm)", min_value=0.0, value=0.007, format="%.4f", key=f"{key_prefix}_rough_{i}", help="Irregularidad de la pared interior en mm. El 0,007 inicial es un supuesto del ejemplo; sustituye según material, fabricante y estado de servicio.")
                pn_label = st.selectbox("Clase de presión (PN) — referencia a 20 C, sin derateo", list(PN_BAR_TABLE), index=1, key=f"{key_prefix}_pn_{i}") if show_pressure_class else None
            if show_pressure_class:
                pn_labels.append(pn_label)
            catalog_rows.append(row)
            minor_mode = st.radio(
                "Pérdidas singulares (accesorios)", ["Detallar accesorios", "Aún no sé los accesorios — estimar como % de la fricción"],
                key=f"{key_prefix}_minor_mode_{i}", horizontal=True,
            )
            fitting_counts = {}
            minor_loss_fraction = None
            if minor_mode == "Detallar accesorios":
                with st.expander("Piezas especiales · cantidades en este tramo"):
                    st.caption("Usa − y + para indicar la cantidad de cada pieza. K es un coeficiente genérico; no depende del fabricante ni del diámetro en esta tabla.")
                    fitting_columns = st.columns(2)
                    for j, (name, k) in enumerate(FITTING_K_TABLE.items()):
                        count = fitting_columns[j % 2].number_input(f"{name} · K={k:g}", min_value=0, value=0, step=1, key=f"{key_prefix}_fit_{i}_{name}")
                        if count:
                            fitting_counts[name] = count
                            if name in FITTING_K_DISCREPANCIES:
                                st.caption(FITTING_K_DISCREPANCIES[name])
                st.caption(f"Total de piezas: {sum(fitting_counts.values())} · ΣK = {sum(FITTING_K_TABLE[n]*c for n,c in fitting_counts.items()):.2f}")
            else:
                minor_loss_fraction = _render_minor_percent_input(key_prefix, i, length, di, roughness, fluid)
            equipment = _render_equipment_section(key_prefix, i, di, fluid)
            segments.append(PipeSegment(label=f"Tramo {i + 1}", length_m=length, inside_diameter_mm=di, roughness_mm=roughness, fitting_counts=fitting_counts, minor_loss_fraction=minor_loss_fraction, equipment=equipment))
            total_length += length
    if n_segments > 1:
        st.caption(f"Longitud total: {total_length:.2f} m")
    return segments, pn_labels, catalog_rows


_MINOR_IN_PCT = "Porcentaje (%)"
_MINOR_IN_LOSS = "Tengo la pérdida en metros → convertir a %"


def _use_minor_percent(key_prefix: str, i: int, pct: float) -> None:
    """Callback: deja el % calculado como valor fijo del campo de porcentaje y vuelve a ese modo."""
    st.session_state[f"{key_prefix}_minor_pct_{i}"] = float(round(pct, 2))
    st.session_state[f"{key_prefix}_minor_in_{i}"] = _MINOR_IN_PCT


def _render_minor_percent_input(key_prefix: str, i: int, length_m: float, di_mm: float, roughness_mm: float, fluid) -> float:
    """Pérdidas singulares como fraccion de la friccion: se ingresa el % o una perdida en metros que se convierte a %."""
    how = st.radio("Cómo quiero ingresarlo", [_MINOR_IN_PCT, _MINOR_IN_LOSS], key=f"{key_prefix}_minor_in_{i}", horizontal=True)
    if how == _MINOR_IN_PCT:
        pct = st.number_input(
            "Porcentaje sobre la pérdida por fricción del tramo (%)", min_value=0.0, max_value=200.0,
            value=10.0, step=1.0, key=f"{key_prefix}_minor_pct_{i}",
            help="Estimación gruesa de anteproyecto (la misma que ofrece PiezoCalc): hs = %×hf en vez de sumar K por accesorio real. Reemplázala por el detalle real apenas definas los accesorios.",
        )
        st.caption(f"Pérdidas singulares estimadas como {pct:g}% de la fricción de este tramo — NO es un cálculo por accesorio real.")
        return pct / 100.0
    rho = fluid.density_kg_m3 if fluid is not None else 998.2
    mu = fluid.viscosity_pa_s if fluid is not None else 1.002e-3
    c1, c2, c3, c4 = st.columns([1.2, 1, 1.2, 1])
    loss = c1.number_input("Pérdida singular conocida", min_value=0.0, value=0.0, step=0.1, format="%.4f", key=f"{key_prefix}_minor_h_{i}",
                           help="La pérdida total de accesorios de este tramo, en la unidad elegida. Empieza en 0: no se asume nada.")
    h_unit = c2.selectbox("Unidad", ["m.c.a.", "bar", "kPa"], key=f"{key_prefix}_minor_hu_{i}")
    q_ref = c3.number_input("medida a un caudal de", min_value=0.0, value=0.0, step=1.0, key=f"{key_prefix}_minor_q_{i}",
                            help="El caudal al que se conoce esa pérdida. Hace falta porque la fricción del tramo depende del caudal.")
    q_unit = c4.selectbox("Unidad ", ["L/min", "L/s", "m³/h"], key=f"{key_prefix}_minor_qu_{i}")
    loss_m = loss if h_unit == "m.c.a." else loss * (1e5 if h_unit == "bar" else 1e3) / (rho * 9.80665)
    q_m3_s = q_ref / {"L/min": 60000.0, "L/s": 1000.0, "m³/h": 3600.0}[q_unit]
    if q_m3_s <= 0:
        st.warning("Indica el caudal al que se conoce esa pérdida para poder convertirla a %. Mientras tanto no se suman pérdidas singulares.")
        return 0.0
    try:
        fraction = minor_fraction_from_loss(PipeSegment("t", length_m=length_m, inside_diameter_mm=di_mm, roughness_mm=roughness_mm), loss_m, q_m3_s, rho, mu)
    except ValueError as exc:
        st.error(str(exc))
        return 0.0
    st.caption(
        f"Equivale a **{fraction * 100:.2f} %** de la fricción de este tramo a {q_ref:g} {q_unit}. Ese % se mantiene fijo en otros caudales: "
        "es una buena aproximación en régimen turbulento (accesorios y fricción crecen de forma parecida, ~Q²) y peor en régimen laminar."
    )
    st.button("Usar este % como valor fijo", key=f"{key_prefix}_minor_use_{i}", on_click=_use_minor_percent, args=(key_prefix, i, fraction * 100.0))
    return fraction


_EQ_MODE_LOSS = "Tengo la pérdida de carga a un caudal (ficha del fabricante)"
_EQ_MODE_K = "Tengo el factor K"


def _render_equipment_section(key_prefix: str, i: int, di_mm: float, fluid) -> tuple[tuple[str, float], ...]:
    """Equipos con perdida propia (ablandador, filtro, medidor...). Devuelve ((nombre, K), ...) referido a la velocidad del tramo."""
    equipment: list[tuple[str, float]] = []
    rho = fluid.density_kg_m3 if fluid is not None else 998.2
    area = math.pi * (di_mm / 1000.0) ** 2 / 4.0
    with st.expander("🧪 Equipos instalados en este tramo (ablandador, filtro, medidor…)", expanded=False):
        st.caption(
            "Se SUMAN a las pérdidas singulares del tramo (también si elegiste «% de la fricción»). Un equipo casi nunca "
            "tiene un K publicado: lo normal es que la ficha dé la pérdida de carga a un caudal. Ingresa lo que tengas."
        )
        n_eq = int(st.number_input("Cantidad de equipos en este tramo", min_value=0, max_value=4, value=0, step=1, key=f"{key_prefix}_eq_n_{i}"))
        for j in range(n_eq):
            with st.container(border=True):
                name = st.text_input("Nombre del equipo", value="Ablandador" if j == 0 else f"Equipo {j + 1}", key=f"{key_prefix}_eq_name_{i}_{j}", max_chars=40).strip() or f"Equipo {j + 1}"
                mode = st.radio("Dato que tienes", [_EQ_MODE_LOSS, _EQ_MODE_K], key=f"{key_prefix}_eq_mode_{i}_{j}")
                if mode == _EQ_MODE_K:
                    k = st.number_input(
                        "Factor K (adimensional)", min_value=0.0, value=0.0, step=1.0, key=f"{key_prefix}_eq_k_{i}_{j}",
                        help="Debe estar referido a la velocidad en ESTE tramo (v = Q/A con su diámetro interior). Si el fabricante lo refirió "
                        "a otro diámetro D', conviértelo: K = K' · (D/D')⁴.",
                    )
                else:
                    c1, c2, c3, c4 = st.columns([1.2, 1, 1.2, 1])
                    dh = c1.number_input("Pérdida de carga", min_value=0.0, value=0.0, step=0.1, key=f"{key_prefix}_eq_h_{i}_{j}",
                                         help="Dato de la ficha del equipo. Empieza en 0 a propósito: no se asume ninguna pérdida hasta que la ingreses.")
                    h_unit = c2.selectbox("Unidad", ["m.c.a.", "bar", "kPa"], key=f"{key_prefix}_eq_hu_{i}_{j}")
                    q_ref = c3.number_input("a un caudal de", min_value=0.0, value=82.0, step=1.0, key=f"{key_prefix}_eq_q_{i}_{j}")
                    q_unit = c4.selectbox("Unidad ", ["L/min", "L/s", "m³/h"], key=f"{key_prefix}_eq_qu_{i}_{j}")
                    head_m = dh if h_unit == "m.c.a." else dh * (1e5 if h_unit == "bar" else 1e3) / (rho * 9.80665)
                    q_m3_s = q_ref / {"L/min": 60000.0, "L/s": 1000.0, "m³/h": 3600.0}[q_unit]
                    if q_m3_s > 0:
                        k = k_from_head_loss(head_m, q_m3_s, area)
                        st.caption(
                            f"K equivalente = {k:,.1f} (referido a la velocidad de este tramo, DI {di_mm:g} mm). Se supone pérdida ∝ Q²: es "
                            "una aproximación válida cerca del caudal de la ficha; un lecho de resina no es puramente cuadrático."
                        )
                    else:
                        k = 0.0
                        st.warning("Indica un caudal de referencia mayor que cero para calcular el K equivalente.")
                if k > 0:
                    equipment.append((name, float(k)))
    return tuple(equipment)


def _render_pump_curve_section(key_prefix: str):
    st.markdown("**Curva de la bomba**")
    st.caption(
        "Si la curva viene en m³/h, divide el caudal por 3,6 para obtener L/s. "
        "Ajuste por regresion de minimos cuadrados (no interpolacion lineal entre puntos). "
        "La columna eta (%) es opcional: si se completa para TODOS los puntos, la eficiencia "
        "se trata como curva (no como valor constante) en cada escenario."
    )
    if st.session_state.get("pump_use_catalogs", True):
        render_catalog_loader(key_prefix)
    else:
        render_loaded_catalog_notice()
    default_rows = st.session_state.get("pump_curve_rows") or [
        {"Q (L/s)": 0.0, "H (m)": 38.0, "eta (%)": 0.0},
        {"Q (L/s)": 100.0, "H (m)": 34.0, "eta (%)": 0.0},
        {"Q (L/s)": 220.0, "H (m)": 24.0, "eta (%)": 0.0},
    ]
    st.caption("Eficiencia eta (%): deja toda la columna en 0 o vacía si no tienes una curva de eficiencia; se pedirá una eficiencia constante asumida abajo.")
    # La clave cambia al cargar una bomba del catalogo: asi el editor se reinicia con las filas nuevas.
    edited = st.data_editor(default_rows, num_rows="dynamic", key=f"{key_prefix}_curve_editor_{int(st.session_state.get('pump_curve_ver', 0))}", use_container_width=True)
    valid_rows = []
    for r in edited:
        if r.get("Q (L/s)") is None and r.get("H (m)") is None:
            continue
        if r.get("Q (L/s)") is None or r.get("H (m)") is None:
            st.error("Completa caudal Q y altura H en cada fila de la curva, o elimina la fila incompleta.")
            st.stop()
        q, h = float(r["Q (L/s)"]), float(r["H (m)"])
        e = r.get("eta (%)")
        if not np.isfinite(q) or not np.isfinite(h) or q < 0 or h < 0:
            st.error("Q y H deben ser números finitos mayores o iguales a cero.")
            st.stop()
        if e is not None and (not np.isfinite(float(e)) or not 0 <= float(e) <= 100):
            st.error("La eficiencia debe estar entre 0 y 100 %.")
            st.stop()
        valid_rows.append(r)
    q_points = [float(r["Q (L/s)"]) for r in valid_rows]
    h_points = [float(r["H (m)"]) for r in valid_rows]
    eta_points = [float(r["eta (%)"]) if r.get("eta (%)") else None for r in valid_rows]
    if not q_points or max(q_points) <= 0 or len(set(q_points)) != len(q_points):
        st.error("Ingresa caudales distintos, con al menos uno mayor que cero.")
        st.stop()

    degree_label = st.selectbox("Modelo de ajuste", list(_DEGREE_LABELS.keys()), index=2, key=f"{key_prefix}_degree")
    degree = _DEGREE_LABELS[degree_label]
    return q_points, h_points, eta_points, degree


_SCENARIO_COLORS_TAIL = ["#0599A5", "#AA4586", "#A66A12", "#6B61AA", "#527A42"]


def _scenario_color(index: int) -> str:
    """Mismo color que la curva del escenario en el grafico (la primera usa el color elegido para la bomba)."""
    first = st.session_state.get("pump_chart_pump_color", "#155A8A")
    return ([first] + _SCENARIO_COLORS_TAIL)[index % (1 + len(_SCENARIO_COLORS_TAIL))]


def _scenario_row(index: int, content_fn) -> None:
    dot, body = st.columns([0.4, 5])
    dot.markdown(
        f"<div style='width:14px;height:14px;border-radius:50%;background:{_scenario_color(index)};margin-top:12px'></div>",
        unsafe_allow_html=True,
    )
    with body:
        content_fn()


def _render_scenarios_section(key_prefix: str, nominal_rpm: float) -> list[dict]:
    st.markdown("**Escenarios de velocidad (VDF) y bombas gemelas**")
    st.caption(
        "Leyes de afinidad: Q ∝ N, H ∝ N². Cada escenario se resuelve contra la misma curva del sistema y "
        "se dibuja con el color del punto. La eficiencia de cada punto de la curva se traslada al punto "
        "escalado (no se fuerza un valor plano)."
    )
    scenarios = [{"label": "Nominal", "phi": 1.0, "parallel_n": 1, "series_n": 1}]
    n_extra = st.number_input("Escenarios VDF adicionales", min_value=0, max_value=5, value=0, key=f"{key_prefix}_n_scenarios")
    action_a, action_b = st.columns(2)
    def change_count(delta):
        st.session_state[f"{key_prefix}_n_scenarios"] = int(st.session_state[f"{key_prefix}_n_scenarios"]) + delta
    action_a.button("+ Añadir escenario", key=f"{key_prefix}_add_scenario", disabled=n_extra >= 5, on_click=change_count, args=(1,))
    action_b.button("− Quitar último", key=f"{key_prefix}_remove_scenario", disabled=n_extra == 0, on_click=change_count, args=(-1,))
    if n_extra:
        _scenario_row(0, lambda: st.markdown(f"**{nominal_rpm:g} rpm** · nominal · 1.00 ×N"))
    for i in range(int(n_extra)):
        def row(i=i):
            col_rpm, col_ratio = st.columns([3, 1.4])
            rpm = col_rpm.number_input(
                f"Velocidad escenario {i + 1} (rpm)", min_value=1.0, value=2900.0 - (i + 1) * 300, key=f"{key_prefix}_rpm_{i}",
                label_visibility="collapsed",
            )
            col_ratio.markdown(f"<div style='margin-top:8px'>{rpm / nominal_rpm:.2f} ×N</div>", unsafe_allow_html=True)
            scenarios.append({"label": f"VDF {i+1} · {rpm:g} rpm", "phi": rpm / nominal_rpm, "parallel_n": 1, "series_n": 1})
        _scenario_row(i + 1, row)

    col1, col2 = st.columns(2)
    n_parallel = col1.number_input("N bombas identicas en paralelo (aplica a todos los escenarios)", min_value=1, value=1, key=f"{key_prefix}_n_parallel")
    n_series = col2.number_input("N bombas identicas en serie (aplica a todos los escenarios)", min_value=1, value=1, key=f"{key_prefix}_n_series")
    if n_parallel > 1 or n_series > 1:
        for s in scenarios:
            s["parallel_n"] = int(n_parallel)
            s["series_n"] = int(n_series)
    return scenarios


def _apply_scenario(base_curve: PumpCurve, scenario: dict) -> PumpCurve:
    curve = base_curve
    if scenario["phi"] != 1.0:
        curve = scale_by_affinity(curve, scenario["phi"], label=scenario["label"])
    if scenario["parallel_n"] > 1:
        curve = twin_parallel(curve, scenario["parallel_n"], label=scenario["label"])
    if scenario["series_n"] > 1:
        curve = twin_series(curve, scenario["series_n"], label=scenario["label"])
    return PumpCurve(points=curve.points, label=scenario["label"])


_CANDIDATE_DEFAULT_ROWS = [
    {"Q (L/s)": 0.0, "H (m)": 44.0, "eta (%)": 0.0},
    {"Q (L/s)": 110.0, "H (m)": 38.0, "eta (%)": 0.0},
    {"Q (L/s)": 240.0, "H (m)": 27.0, "eta (%)": 0.0},
]


def _parse_rpm_list(text: str) -> list[float]:
    values = []
    for token in re.split(r"[;,\s]+", (text or "").strip()):
        if token:
            values.append(float(token.replace(",", ".")))
    return values


def _render_candidates_section(key_prefix: str, default_motor_pct: float):
    """Entradas de las bombas candidatas. Nunca llama a st.stop(): una bomba mal
    cargada se omite con su error, el resto del calculo sigue funcionando."""
    st.caption(
        "Carga otras bombas con su propia curva Q–H y compáralas contra la MISMA curva del sistema. "
        "La bomba de la curva principal (arriba) participa en la comparación con sus mismos datos y escenarios "
        "de velocidad. Para cada bomba puedes indicar velocidades alternativas (VDF) y N bombas idénticas en "
        "paralelo o serie."
    )
    main_name = st.text_input("Nombre de la bomba de la curva principal", value="Bomba 1", key=f"{key_prefix}_main_name", max_chars=40).strip()
    n_extra = st.number_input("Bombas adicionales a comparar", min_value=0, max_value=MAX_CANDIDATES - 1, value=0, key=f"{key_prefix}_n")

    def change_count(delta):
        st.session_state[f"{key_prefix}_n"] = int(st.session_state[f"{key_prefix}_n"]) + delta

    col_a, col_b = st.columns(2)
    col_a.button("+ Añadir bomba", key=f"{key_prefix}_add", disabled=n_extra >= MAX_CANDIDATES - 1, on_click=change_count, args=(1,))
    col_b.button("− Quitar última", key=f"{key_prefix}_remove", disabled=n_extra == 0, on_click=change_count, args=(-1,))

    candidates: list[PumpCandidate] = []
    for i in range(int(n_extra)):
        with st.container(border=True):
            name = st.text_input("Nombre de la bomba", value=f"Bomba {i + 2}", key=f"{key_prefix}_name_{i}", max_chars=40).strip()
            st.caption("Puntos Q–H del fabricante (Q en L/s, H en m). eta (%) es opcional: o en TODOS los puntos o en ninguno (0 o vacío = no hay curva de eficiencia).")
            edited = st.data_editor(_CANDIDATE_DEFAULT_ROWS, num_rows="dynamic", key=f"{key_prefix}_curve_{i}", use_container_width=True)
            rows, problem = [], None
            for r in edited:
                q, h, e = r.get("Q (L/s)"), r.get("H (m)"), r.get("eta (%)")
                if q is None and h is None:
                    continue
                if q is None or h is None:
                    problem = "completa Q y H en cada fila de la curva, o elimina la fila incompleta."
                    break
                q, h = float(q), float(h)
                if not (np.isfinite(q) and np.isfinite(h)) or q < 0 or h < 0:
                    problem = "Q y H deben ser números finitos mayores o iguales a cero."
                    break
                if e is not None and (not np.isfinite(float(e)) or not 0 <= float(e) <= 100):
                    problem = "la eficiencia debe estar entre 0 y 100 %."
                    break
                rows.append((q, h, float(e) if e else None))
            if problem is None and (not rows or max(q for q, _, _ in rows) <= 0 or len({q for q, _, _ in rows}) != len(rows)):
                problem = "ingresa caudales distintos, con al menos uno mayor que cero."
            eta_values = [e for _, _, e in rows]
            if problem is None and any(e is None for e in eta_values) and any(e is not None for e in eta_values):
                problem = "curva de eficiencia incompleta: define eta para TODOS los puntos o para NINGUNO."

            d1, d2, d3 = st.columns(3)
            degree = _DEGREE_LABELS[d1.selectbox("Modelo de ajuste", list(_DEGREE_LABELS.keys()), index=2, key=f"{key_prefix}_degree_{i}")]
            motor_pct = d2.number_input("Eficiencia motor (%)", min_value=1.0, max_value=100.0, value=float(default_motor_pct), key=f"{key_prefix}_motor_{i}")
            flat_pct = None
            if rows and all(e is None for e in eta_values):
                flat_pct = d3.number_input("Eficiencia de bomba constante (%) — asumida", min_value=1.0, max_value=100.0, value=75.0, key=f"{key_prefix}_flat_{i}")
            if problem is None and len(rows) < degree + 1:
                problem = f"se necesitan al menos {degree + 1} puntos para un ajuste de grado {degree}."

            v1, v2, v3, v4 = st.columns(4)
            nominal_rpm = v1.number_input("Velocidad nominal (rpm)", min_value=1.0, value=2900.0, key=f"{key_prefix}_rpm_{i}")
            rpm_text = v2.text_input("Otras velocidades (rpm, separadas por coma)", value="", key=f"{key_prefix}_rpms_{i}", help=f"Hasta {MAX_EXTRA_SPEEDS}. Ej.: 2600, 2300")
            n_par = int(v3.number_input("N en paralelo", min_value=1, value=1, key=f"{key_prefix}_par_{i}"))
            n_ser = int(v4.number_input("N en serie", min_value=1, value=1, key=f"{key_prefix}_ser_{i}"))
            extra_rpms: tuple[float, ...] = ()
            try:
                parsed = _parse_rpm_list(rpm_text)
                if len(parsed) > MAX_EXTRA_SPEEDS:
                    problem = problem or f"máximo {MAX_EXTRA_SPEEDS} velocidades adicionales."
                elif any(v <= 0 for v in parsed):
                    problem = problem or "las velocidades deben ser mayores que cero."
                else:
                    extra_rpms = tuple(parsed)
            except ValueError:
                problem = problem or "no pude leer las velocidades; usa números separados por coma."
            if problem:
                st.error(f"{name or f'Bomba {i + 2}'}: {problem} Esta bomba no se incluye en la comparación.")
                continue
            candidates.append(
                PumpCandidate(
                    name=name,
                    curve=PumpCurve(points=tuple(PumpCurvePoint(flow_m3_s=q / 1000.0, head_m=h, efficiency=(e / 100.0 if e is not None else None)) for q, h, e in rows), label=name),
                    degree=degree, motor_efficiency=motor_pct / 100.0,
                    flat_efficiency=(flat_pct / 100.0 if flat_pct is not None else None),
                    nominal_rpm=nominal_rpm, extra_rpms=extra_rpms, n_parallel=n_par, n_series=n_ser,
                )
            )
    min_flow_l_s = 0.0
    if n_extra:
        min_flow_l_s = st.number_input(
            "Caudal mínimo requerido (L/s) — opcional", min_value=0.0, value=0.0, key=f"{key_prefix}_min_flow",
            help="Si lo indicas, la tabla marca con ★ la opción de menor potencia eléctrica entre las que entregan al menos este caudal. Sin él no se marca ninguna: comparar potencia entre bombas que entregan caudales distintos no es justo.",
        )
    return candidates, main_name, min_flow_l_s


def _main_candidate(name: str, base_curve: PumpCurve, degree: int, motor_pct: float, flat_pct: float | None) -> PumpCandidate:
    """La bomba de la curva principal, con los mismos escenarios (rpm, paralelo, serie) de su seccion."""
    n_extra = int(st.session_state.get("pump_n_scenarios", 0))
    nominal_rpm = float(st.session_state["pump_rpm_nominal"]) if n_extra and "pump_rpm_nominal" in st.session_state else None
    extra = tuple(float(st.session_state[f"pump_rpm_{i}"]) for i in range(n_extra) if f"pump_rpm_{i}" in st.session_state)
    return PumpCandidate(
        name=name or "Bomba 1", curve=base_curve, degree=degree, motor_efficiency=motor_pct / 100.0,
        flat_efficiency=(flat_pct / 100.0 if flat_pct is not None else None),
        nominal_rpm=nominal_rpm, extra_rpms=extra if nominal_rpm else (),
        n_parallel=int(st.session_state.get("pump_n_parallel", 1)), n_series=int(st.session_state.get("pump_n_series", 1)),
    )


def _render_pump_comparison(candidates, system_head_fn, system_q, system_h, density, min_flow_l_s, flow_unit, flow_scale, dark_mode, font_family, text_color) -> list[dict]:
    with st.expander("Comparación de bombas candidatas", expanded=True):
        try:
            res = compare_candidates(candidates, system_head_fn, density)
        except ValueError as exc:
            st.error(str(exc))
            return []
        q_required = min_flow_l_s / 1000.0 if min_flow_l_s > 0 else None
        best = lowest_power_index(res, q_required) if q_required is not None else None
        qcol = f"Q ({flow_unit})"
        rows = []
        for i, r in enumerate(res):
            rows.append({
                "★": "★" if i == best else "",
                "Bomba": r.pump,
                "Velocidad": r.scenario,
                qcol: round(r.flow_m3_s * 1000 * flow_scale, 2) if r.flow_m3_s is not None and r.found else None,
                "H (m)": round(r.head_m, 2) if r.found else None,
                "η bomba (%)": round(r.efficiency * 100, 1) if r.efficiency is not None else None,
                "% de η máx. de su curva": round(r.efficiency_vs_best * 100) if r.efficiency_vs_best is not None else None,
                "P hidráulica (kW)": round(r.hydraulic_w / 1000, 2) if r.hydraulic_w is not None else None,
                "P eléctrica (kW)": round(r.electrical_w / 1000, 2) if r.electrical_w is not None else None,
                "Estado": r.status.split(":")[0] if not r.found else r.status,
                "Observaciones": " ".join(r.warnings) if r.warnings else (r.status.split(": ", 1)[-1] if not r.found else ""),
            })
        if all(r["% de η máx. de su curva"] is None for r in rows):
            for r in rows:
                del r["% de η máx. de su curva"]  # sin curva de eficiencia no hay nada que mostrar
        if not any(r["★"] for r in rows):
            for r in rows:
                del r["★"]
        st.dataframe(rows, use_container_width=True, hide_index=True)
        if q_required is None:
            st.caption("Indica un «Caudal mínimo requerido» en el paso 3 para que la tabla marque con ★ la opción de menor potencia que cumple. Sin ese dato no se elige ninguna: la bomba que entrega menos caudal siempre consume menos.")
        elif best is None:
            st.warning(f"Ninguna combinación entrega al menos {min_flow_l_s:g} L/s con el punto de operación dentro del rango de sus datos.")
        else:
            st.caption(f"★ = menor potencia eléctrica entre las combinaciones que entregan ≥ {min_flow_l_s:g} L/s y cuyo punto de operación está dentro del rango de sus datos. Es un criterio energético, no una selección de equipo: faltan NPSH, costo, rango de operación recomendado y disponibilidad.")
        if any(r.extrapolated for r in res):
            st.warning("Hay resultados fuera del rango de los datos de la bomba (extrapolación). Se excluyen del ★ y no deben usarse para comprar sin la curva del fabricante en ese rango.")

        palette = ["#155A8A", "#0599A5", "#AA4586", "#A66A12", "#6B61AA", "#527A42"]
        dashes = ["solid", "dot", "dash", "dashdot"]
        pump_names = [c.name for c in candidates]
        fig_c = go.Figure()
        fig_c.add_trace(go.Scatter(
            x=[q * 1000.0 * flow_scale for q in system_q], y=system_h, name="Sistema", line=dict(color="orange", width=3),
            hovertemplate=f"Q=%{{x:.2f}} {flow_unit}<br>H requerida=%{{y:.2f}} m<extra></extra>",
        ))
        for r in res:
            if r.fit is None or r.q_data_max_m3_s is None:
                continue
            color = palette[pump_names.index(r.pump) % len(palette)]
            same_pump = [x for x in res if x.pump == r.pump]
            dash = dashes[same_pump.index(r) % len(dashes)]
            label = r.pump if len(same_pump) == 1 else f"{r.pump} · {r.scenario}"
            q_plot = np.linspace(0, r.q_data_max_m3_s * 1.2, 60)
            fig_c.add_trace(go.Scatter(
                x=[q * 1000.0 * flow_scale for q in q_plot], y=[r.fit.evaluate(q) for q in q_plot], name=label,
                line=dict(color=color, dash=dash), hovertemplate=f"{label}<br>Q=%{{x:.2f}} {flow_unit}<br>H bomba=%{{y:.2f}} m<extra></extra>",
            ))
            if r.found:
                fig_c.add_trace(go.Scatter(
                    x=[r.flow_m3_s * 1000.0 * flow_scale], y=[r.head_m], mode="markers", showlegend=False,
                    marker=dict(size=10, color=color, symbol="x" if r.extrapolated else "circle"),
                    hovertext=[f"{label}<br>Q={r.flow_m3_s * 1000.0 * flow_scale:.2f} {flow_unit}<br>H={r.head_m:.2f} m<br>η={r.efficiency * 100:.1f}%<br>P eléctrica={r.electrical_w / 1000:.2f} kW"],
                    hovertemplate="%{hovertext}<extra></extra>",
                ))
        fig_c.update_layout(
            title=dict(text="Comparación de bombas contra la curva del sistema", x=0.5, xanchor="center", xref="paper", font=dict(family=font_family, size=20, color=text_color)),
            height=480, margin=dict(l=25, r=25, t=70, b=110),
            legend=dict(orientation="h", x=0.5, xanchor="center", y=0.0, yref="container", yanchor="bottom", font=dict(family=font_family, size=14, color=text_color)),
            template="plotly_dark" if dark_mode else "plotly_white",
            font=dict(family=font_family, size=14, color=text_color),
            paper_bgcolor="#121d2c" if dark_mode else "white", plot_bgcolor="#121d2c" if dark_mode else "white",
            hoverlabel=dict(font=dict(family=font_family, size=16), bgcolor="#1c2e40" if dark_mode else "white"),
            xaxis_title=f"Caudal ({flow_unit})", yaxis_title="Altura (m)",
        )
        st.plotly_chart(fig_c, use_container_width=True, theme=None, key="pump_comparison_chart", config={"displaylogo": False})
        st.caption("Círculo = punto de operación dentro del rango de los datos; ✕ = extrapolado.")

        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
        st.download_button("📥 Descargar comparación (CSV)", data=buffer.getvalue(), file_name="BESB_Piping_comparacion_bombas.csv", mime="text/csv", key="pump_cmp_csv")
        return rows


def _render_npsh_section(key_prefix: str, fluid: FluidProperties, nominal: dict | None):
    with st.expander("Verificación NPSH (succión) — opcional"):
        st.caption(
            "Comprueba si la succión tiene margen suficiente para evitar cavitación. NPSHa = (Patm - Pvap)/(rho*g) - h_succion - "
            "h_friccion_succion - h_singulares_succion. Formulas y margen de seguridad "
            "documentados en docs/HYDRAULICS_PUMP_OPERATING_POINT.md."
        )
        enabled = st.checkbox("Calcular NPSH disponible", key=f"{key_prefix}_npsh_enabled")
        if not enabled:
            return None

        if fluid.name != "Agua":
            st.info("NPSH no disponible para propiedades manuales: falta presión de vapor específica del líquido. La fórmula de agua no se aplica a este caso.")
            return None
        col1, col2 = st.columns(2)
        altitude = col1.number_input("Altitud de la bomba (m s.n.m.)", value=0.0, key=f"{key_prefix}_npsh_alt")
        suction_head = col2.number_input(
            "Altura de succión (m) — positivo = succión en elevación, negativo = succión inundada",
            value=3.0, key=f"{key_prefix}_npsh_suction_head",
        )
        suction_segment = _render_segments_section(f"{key_prefix}_npsh_suction", show_pressure_class=False, fluid=fluid)[0][0] if st.checkbox(
            "Definir tramo de succión (para fricción)", key=f"{key_prefix}_npsh_suction_seg_toggle"
        ) else None

        npsh_required = st.number_input("NPSH requerido por el fabricante en el punto de operación (m)", min_value=0.0, value=3.0, key=f"{key_prefix}_npsh_req")
        margin = st.number_input("Margen de seguridad (m)", min_value=0.0, value=DEFAULT_NPSH_SAFETY_MARGIN_M, key=f"{key_prefix}_npsh_margin")

        friction_head = 0.0
        minor_head = 0.0
        if suction_segment and nominal:
            q_op = nominal["Q (L/s)"] / 1000.0
            ev = evaluate_system([suction_segment], q_op, 0.0, fluid.density_kg_m3, fluid.viscosity_pa_s).segment_evaluations[0]
            friction_head = ev.friction_head_loss_m
            minor_head = ev.minor_head_loss_m
        elif not suction_segment:
            st.info("Sin tramo de succión definido: NPSHa se calcula sin pérdidas de fricción en la succión (hf=hs=0).")

        result = npsh_available(altitude, fluid.temperature_c, suction_head, friction_head, minor_head, fluid.density_kg_m3)
        check = check_npsh(result.npsh_available_m, npsh_required, margin)

        st.metric("NPSH disponible (NPSHa)", f"{result.npsh_available_m:.2f} m")
        if check.passed:
            st.success(f"PASS — NPSHa supera NPSHr + margen por {check.margin_actual_m - margin:.2f} m adicionales.")
        else:
            st.error(f"FAIL — falta {margin - check.margin_actual_m:.2f} m de margen. Riesgo de cavitacion.")
        return check


def _render_pressure_rating_section(key_prefix, segments, pn_labels, shutoff_head_m, fluid, elevation_gain_m, catalog_rows=None, inlet_pressure_head_bar=0.0):
    st.subheader("Presión de diseño vs clase PN (condición de caudal cero / shutoff)")
    st.caption(
        "A caudal "
        "cero no hay pérdida por fricción: toda la carga de la bomba en Q=0 (más la presión "
        "real de un tie-in presurizado en la succión, si la ingresaste) aparece como "
        "presión estática en la descarga — es la condición más exigente en régimen "
        "permanente (sin contar golpe de ariete, ver sección aparte). Perfil de elevación "
        "repartido proporcional a la longitud — ver limitación en "
        "docs/HYDRAULICS_PUMP_OPERATING_POINT.md."
    )
    if shutoff_head_m is None or not pn_labels:
        st.info("Sin punto de operación nominal o sin clases PN definidas — no se evalúa.")
        return None

    catalog_rows = catalog_rows or [None] * len(segments)
    limits = [r['allowable_pressure_bar'] if r else PN_BAR_TABLE[pn] for r, pn in zip(catalog_rows, pn_labels)]
    if any(p is None for p in limits):
        st.warning("Presión no evaluada: hay un tramo de catálogo fuera del alcance de su referencia de agua/temperatura.")
        return None
    if any(catalog_rows):
        st.warning("Comparación PRELIMINAR con catálogo sin verificar. PASS no significa aprobación para diseño.")
    inlet_pressure_head_m = pressure_to_head_m(inlet_pressure_head_bar, fluid.density_kg_m3) if inlet_pressure_head_bar else 0.0
    checks = build_shutoff_pressure_profile(
        segments, shutoff_head_m, elevation_gain_m, fluid.density_kg_m3, pn_labels,
        allowable_pressures_bar=limits, inlet_pressure_head_m=inlet_pressure_head_m,
    )
    st.dataframe(
        [
            {
                "Tramo": c.label, "Desde (m)": round(c.start_length_m, 1), "Hasta (m)": round(c.end_length_m, 1),
                "Presión de diseño (bar)": round(c.max_design_pressure_bar, 2), "Clase": c.pn_label,
                "Admisible (bar)": c.pn_bar, "Margen (bar)": round(c.margin_bar, 2), "Estado": "PASS" if c.passed else "FAIL",
            }
            for c in checks
        ],
        use_container_width=True, hide_index=True,
    )
    failed = [c for c in checks if not c.passed]
    if failed:
        st.error(f"{len(failed)} tramo(s) con presión de diseño por ENCIMA de su clase PN.")
    else:
        st.success("Todos los tramos dentro de su clase PN en la condición de shutoff.")
    return checks


def _render_surge_section(key_prefix, segments, fluid, nominal, catalog_rows=None):
    with st.expander("Golpe de ariete (transiente) — opcional"):
        st.caption(
            "Estima la sobrepresión al cerrar una válvula. Modelo simplificado "
            "(Joukowsky + aproximacion de cierre lento, celeridad de tuberia de pared "
            "delgada) — no reemplaza un analisis transiente completo. Formulas y "
            "limitaciones en docs/HYDRAULICS_PUMP_OPERATING_POINT.md."
        )
        enabled = st.checkbox("Calcular sobrepresión por cierre de válvula", key=f"{key_prefix}_surge_enabled")
        if not enabled:
            return None
        if not nominal:
            st.info("Sin punto de operación nominal — no se puede estimar la velocidad a cortar.")
            return None

        segment_labels = [s.label for s in segments]
        idx = st.selectbox("Tramo a analizar (tipicamente el mas cercano a la valvula/bomba)", range(len(segments)), format_func=lambda i: segment_labels[i], key=f"{key_prefix}_surge_segment")
        segment = segments[idx]

        col1, col2, col3 = st.columns(3)
        row = catalog_rows[idx] if catalog_rows else None
        if row and row.get('material') == 'HDPE PE100':
            material = 'HDPE'
            wall_thickness_mm = row['wall_thickness_mm']
            col2.metric("Espesor catálogo (mm)", f"{wall_thickness_mm:g}")
            elastic_mpa = col1.number_input("Módulo E de servicio HDPE (MPa)", min_value=0.1, value=None, key=f"{key_prefix}_surge_hdpe_E_{idx}", help="Ingrese E para temperatura y duración de carga; no se deduce de SDR/PN.")
            if elastic_mpa is None:
                st.info("Ingresa el módulo E para estimar el transiente en HDPE.")
                return None
            elastic_pa = elastic_mpa * 1e6
            row['surge_elastic_modulus_pa'] = elastic_pa
            row['surge_elastic_modulus_source'] = 'Ingresado por el usuario para condiciones de servicio'
        elif row:
            material = "PEXGOL"
            wall_thickness_mm = row['wall_thickness_mm']
            col2.metric("Espesor catalogo (mm)", f"{wall_thickness_mm:g}")
            elastic_mpa = col1.number_input("Modulo E corto plazo (MPa) — ingresado por usuario", min_value=0.1, value=465.0, key=f"{key_prefix}_surge_pex_E_{idx}")
            st.caption("465 MPa es el ejemplo PEXGOL enterrado a 20 C (p. 46); no es una tabla universal. Ajustar E para temperatura y condiciones reales.")
            if not st.checkbox("Usar este E como supuesto para la estimacion preliminar", key=f"{key_prefix}_surge_pex_E_use_{idx}"):
                return None
            elastic_pa = elastic_mpa * 1e6
            row['surge_elastic_modulus_pa'] = elastic_pa
            row['surge_elastic_modulus_source'] = 'Supuesto del usuario; referencia ejemplo p. 46, 465 MPa a 20 C'
        else:
            material = col1.selectbox("Material de la tuberia", list(PIPE_ELASTIC_MODULUS_PA.keys()), key=f"{key_prefix}_surge_material")
            wall_thickness_mm = col2.number_input("Espesor de pared (mm)", min_value=0.1, value=14.8, key=f"{key_prefix}_surge_wall")
            elastic_pa = PIPE_ELASTIC_MODULUS_PA[material]
        closure_time_s = col3.number_input("Tiempo de cierre de la valvula (s)", min_value=0.01, value=2.0, key=f"{key_prefix}_surge_closure")

        q_op = nominal["Q (L/s)"] / 1000.0
        ev = evaluate_system([segment], q_op, 0.0, fluid.density_kg_m3, fluid.viscosity_pa_s).segment_evaluations[0]
        v_operating = ev.velocity_m_s

        result = compute_surge(
            length_m=segment.length_m, delta_velocity_m_s=v_operating, closure_time_s=closure_time_s,
            fluid_bulk_modulus_pa=WATER_BULK_MODULUS_PA, density_kg_m3=fluid.density_kg_m3,
            inside_diameter_m=segment.inside_diameter_m, wall_thickness_m=wall_thickness_mm / 1000.0,
            pipe_elastic_modulus_pa=elastic_pa, static_head_before_m=nominal["H (m)"],
        )
        if material != "HDPE" or fluid.name != "Agua":
            st.caption(
                f"⚠ Modulo de compresibilidad del fluido usado: agua ({WATER_BULK_MODULUS_PA:.2e} Pa). "
                "Si el fluido real no es agua, este valor no aplica."
            )

        col_a, col_b, col_c = st.columns(3)
        col_a.metric("Celeridad de onda", f"{result.wave_speed_m_s:.0f} m/s")
        col_b.metric("Tiempo crítico (2L/a)", f"{result.critical_time_s:.2f} s")
        col_c.metric("Regimen de cierre", result.closure_regime)
        st.metric("Sobrepresión (golpe de ariete)", f"{result.surge_head_m:.2f} m")
        st.metric("Presión pico estimada (estática + golpe)", f"{result.peak_pressure_head_m:.2f} m")
        st.warning(
            "Este valor debe sumarse (no reemplazar) al chequeo de presión vs PN de la "
            "sección anterior para ese tramo — un cierre rápido puede llevar la presión "
            "pico muy por encima de la condición de shutoff en régimen permanente."
        )
        return result


def _render_export_section(key_prefix, fluid, segments, pn_labels, static_head_m, q_points, h_points, eta_points, degree, results, nominal, npsh_result, pressure_checks, surge_result, catalog_rows=None, figure=None, scenarios=None, comparison_rows=None, desnivel_geometrico_m=None, p_disponible_bar=0.0, p_requerida_bar=0.0, no_pump_mode=False, design_flow_l_s=None):
    st.subheader("Descarga tu memoria y los datos del caso")
    case = {
        "proyecto": st.session_state.get("pump_project_name", "Mi sistema de bombeo"),
        "eficiencia_motor_pct": st.session_state.get("pump_eta_motor",92.0),
        "configuracion_escenarios": scenarios or [],
        "comparacion_bombas": comparison_rows or [],
        "fluido": {
            "nombre": fluid.name, "densidad_kg_m3": fluid.density_kg_m3, "viscosidad_pa_s": fluid.viscosity_pa_s,
            "temperatura_c": fluid.temperature_c, "fuente": fluid.source,
        },
        "tramos": [
            {
                "label": s.label, "longitud_m": s.length_m, "diametro_interior_mm": s.inside_diameter_mm,
                "rugosidad_mm": s.roughness_mm, "accesorios": s.fitting_counts,
                "equipos": [{"nombre": n, "k": k} for n, k in s.equipment],
                "perdidas_singulares_pct_friccion": (s.minor_loss_fraction * 100) if s.minor_loss_fraction is not None else None,
                "clase_pn": pn_labels[i] if i < len(pn_labels) else None,
                "catalogo": catalog_rows[i] if catalog_rows else None,
            }
            for i, s in enumerate(segments)
        ],
        "grafica": {
            "titulo": st.session_state.get("pump_chart_title", "Curva de bombeo · BESB Piping"),
            "fuente": _CHART_FONTS.get(st.session_state.get("pump_chart_font_family", "Times New Roman"), _CHART_FONTS["Times New Roman"]),
            "tamano": st.session_state.get("pump_chart_font_size", 16),
            "color_sistema": st.session_state.get("pump_chart_system_color", "#526578"),
            "color_bomba": st.session_state.get("pump_chart_pump_color", "#155A8A"),
        },
        "altura_estatica_m": static_head_m,
        "modo_sin_bomba": no_pump_mode,
        "caudal_diseno_l_s": design_flow_l_s if no_pump_mode else None,
        "desnivel_geometrico_m": desnivel_geometrico_m if desnivel_geometrico_m is not None else static_head_m,
        "presion_disponible_origen_bar": p_disponible_bar,
        "presion_requerida_destino_bar": p_requerida_bar,
        "bomba_catalogo": st.session_state.get("pump_catalog_loaded"),
        "curva_bomba": {"grado_ajuste": degree, "puntos": [{"Q_L_s": q, "H_m": h, "eta_pct": e} for q, h, e in zip(q_points, h_points, eta_points)]},
        "resultados_por_escenario": results,
        "npsh": None if npsh_result is None else {
            "npsh_disponible_m": npsh_result.npsh_available_m, "npsh_requerido_m": npsh_result.npsh_required_m,
            "margen_seguridad_m": npsh_result.safety_margin_m, "margen_real_m": npsh_result.margin_actual_m,
            "passed": npsh_result.passed,
        },
        "presion_vs_pn": None if pressure_checks is None else [
            {"tramo": c.label, "presion_diseno_bar": c.max_design_pressure_bar, "clase_pn": c.pn_label, "pn_bar": c.pn_bar, "passed": c.passed}
            for c in pressure_checks
        ],
        "golpe_de_ariete": None if surge_result is None else {
            "celeridad_m_s": surge_result.wave_speed_m_s, "tiempo_critico_s": surge_result.critical_time_s,
            "tiempo_cierre_s": surge_result.closure_time_s, "regimen": surge_result.closure_regime, "sobrepresion_m": surge_result.surge_head_m,
            "presion_pico_m": surge_result.peak_pressure_head_m,
        },
        "_aviso": "MODELO DE INGENIERÍA generado por BESB Piping (core/hydraulics/) — no reemplaza cálculo de proveedor ni norma de diseño del proyecto.",
    }
    st.caption("Descarga los archivos a tu equipo, o guárdalos en tu librería personal más abajo (opcional, sin contraseña).")
    pdf = build_calculation_pdf(case, figure)
    st.download_button("Descargar memoria de cálculo (PDF)", data=pdf, file_name="BESB_Piping_memoria.pdf", mime="application/pdf", key="pump_pdf")
    st.download_button(
        "Descargar caso (JSON)", data=json.dumps(case, indent=2, ensure_ascii=False),
        file_name="punto_operacion_bombeo.json", mime="application/json", key=f"{key_prefix}_export",
    )

    if get_library_config() is not None:
        if st.button("💾 Guardar en mi librería", key=f"{key_prefix}_lib_save"):
            owner_key = get_owner_key()
            q_l_s = nominal["Q (L/s)"] if nominal else None
            h_m = nominal["H (m)"] if nominal else None
            p_elec_kw = nominal["P eléctrica (kW)"] if nominal else None
            ok, message = save_case(owner_key, case["proyecto"], case, q_l_s, h_m, p_elec_kw)
            (st.success if ok else st.error)(message)
    else:
        st.caption(
            "💾 \"Guardar en mi librería\" no aparece en este entorno porque faltan las "
            "credenciales de Supabase (`SUPABASE_URL` / `SUPABASE_ANON_KEY` en secrets) — "
            "normal en un Codespace o entorno local nuevo. Sí está disponible en el "
            "despliegue donde configuraste esos secrets."
        )


def _build_executive_summary(nominal, results, npsh_result, segments, velocity_checks=None, pressure_checks=None, surge_result=None, no_pump_mode=False, design_eval=None, design_flow_l_s=None) -> str:
    if not nominal:
        if no_pump_mode and design_eval is not None:
            lines = [
                f"- Sin bomba seleccionada todavía: demanda del sistema al caudal de diseño "
                f"**Q = {design_flow_l_s:.2f} L/s** → altura adicional estimada "
                f"**{design_eval.total_head_m:.2f} m.c.a.**",
            ]
            if design_eval.total_head_m <= 0:
                lines.append("- La presión/desnivel disponible ya cubriría esta demanda: no se requeriría bombeo adicional con los supuestos ingresados.")
            if velocity_checks:
                bad = [v for v in velocity_checks if v.status != "OK"]
                if bad:
                    lines.append(f"- **{len(bad)} tramo(s) fuera del rango de velocidad recomendado** al caudal de diseño.")
            return "\n".join(lines)
        return (
            "No se encontró un punto de operación en equilibrio para el escenario nominal — "
            "revisa si la curva de bomba y la curva de sistema se cruzan en el rango de "
            "caudal evaluado."
        )
    lines = [
        f"- Punto de operación nominal: **Q = {nominal['Q (L/s)']} L/s**, "
        f"**H = {nominal['H (m)']} m**, eficiencia de bomba usada {nominal['eta bomba (%)']}%.",
        f"- Potencia hidráulica {nominal['P hidráulica (kW)']} kW; potencia eléctrica estimada "
        f"**{nominal['P eléctrica (kW)']} kW** ({nominal['P eléctrica (kW)'] * 1.34102:.1f} HP).",
    ]
    other = [r for r in results if r["Escenario"] != "Nominal"]
    if other:
        lines.append(f"- {len(other)} escenario(s) adicional(es) evaluados — ver tabla de resultados.")
    failed = [r for r in results if "SIN INTERSECCION" in str(r["Estado"])]
    if failed:
        lines.append(
            f"- **{len(failed)} escenario(s) sin intersección** entre curva de bomba y curva "
            "de sistema — la bomba no es capaz de vencer la carga estática/friccional en "
            "esas condiciones."
        )
    if npsh_result is not None:
        estado = "PASS" if npsh_result.passed else "FAIL — riesgo de cavitacion"
        lines.append(
            f"- NPSH: disponible {npsh_result.npsh_available_m:.2f} m vs requerido "
            f"{npsh_result.npsh_required_m:.2f} m + margen {npsh_result.safety_margin_m:.2f} m "
            f"-> **{estado}**."
        )
    else:
        lines.append("- NPSH no evaluado en esta corrida (sección opcional sin activar).")

    if velocity_checks:
        bad = [v for v in velocity_checks if v.status != "OK"]
        if bad:
            lines.append(
                f"- **{len(bad)} tramo(s) fuera del rango de velocidad recomendado** "
                f"({velocity_checks[0].min_velocity_m_s:g}-{velocity_checks[0].max_velocity_m_s:g} m/s, guia no norma): "
                + ", ".join(f"{v.label} ({v.status}, {v.velocity_m_s:.2f} m/s)" for v in bad) + "."
            )
        else:
            lines.append("- Velocidad dentro del rango recomendado en todos los tramos.")

    if pressure_checks:
        failed_pn = [c for c in pressure_checks if not c.passed]
        if failed_pn:
            lines.append(
                f"- **{len(failed_pn)} tramo(s) superan su clase PN en condición de shutoff** "
                "(caudal cero): " + ", ".join(f"{c.label} ({c.max_design_pressure_bar:.1f} bar > {c.pn_label})" for c in failed_pn) + "."
            )
        else:
            lines.append("- Presión de diseño (shutoff) dentro de la clase PN en todos los tramos.")

    if surge_result is not None:
        lines.append(
            f"- Golpe de ariete ({surge_result.closure_regime.lower()}): sobrepresión "
            f"{surge_result.surge_head_m:.2f} m, presión pico estimada "
            f"**{surge_result.peak_pressure_head_m:.2f} m** — sumar contra la clase PN, no "
            "esta incluida en el chequeo de shutoff de arriba."
        )
    return "\n".join(lines)


def _render_formula_guide(fluid, segments, nominal, q_points, h_points, degree):
    with st.expander("Ver fórmulas utilizadas y cómo se aplican a este caso", expanded=False):
        st.write("El cálculo busca el caudal al que la altura entregada por la bomba iguala la altura requerida por tu sistema. Las ecuaciones usan unidades SI; los campos en L/s y mm se convierten antes de calcular.")
        st.latex(r"Q_{\mathrm{m^3/s}}=Q_{\mathrm{L/s}}/1000,\quad D_{\mathrm m}=D_{\mathrm{mm}}/1000,\quad g=9.80665\;\mathrm{m/s^2}")
        st.markdown("**A. Velocidad y pérdidas en cada tramo**")
        st.latex(r"A=\frac{\pi D^2}{4},\quad v=\frac{Q}{A},\quad Re=\frac{\rho vD}{\mu}")
        st.latex(r"h_f=f\frac{L}{D}\frac{v^2}{2g},\qquad h_s=\left(\sum_j n_jK_j\right)\frac{v^2}{2g}")
        st.write("A: área interior (m²); v: velocidad (m/s); Re: Reynolds (sin unidad); ρ: densidad (kg/m³); μ: viscosidad dinámica (Pa·s). L es la longitud (m), f el factor de Darcy y K el coeficiente de cada accesorio repetido n veces. hf y hs se expresan en metros de columna de fluido.")
        st.latex(r"f=64/Re\quad(Re<2300)")
        st.latex(r"\frac{1}{\sqrt f}=-2\log_{10}\left(\frac{\varepsilon}{3.7D}+\frac{2.51}{Re\sqrt f}\right)")
        st.caption("Colebrook–White se resuelve iterativamente; ε es rugosidad en metros. Entre Re=2300 y 4000 se usa como estimación con aviso de régimen transicional. En Q=0, las pérdidas son cero.")
        st.markdown("**B. Curvas del sistema y de la bomba**")
        st.latex(r"H_{\mathrm{sistema}}(Q)=\Delta z+\sum_i(h_{f,i}+h_{s,i}),\qquad H_{\mathrm{bomba}}(Q)=\sum_{k=0}^{d}a_kQ^k")
        st.latex(r"H_{\mathrm{bomba}}(Q_*)=H_{\mathrm{sistema}}(Q_*)")
        st.write("Δz es el desnivel destino menos origen (m). La curva de bomba se ajusta por mínimos cuadrados al grado elegido; el cruce se busca por bisección. En esta versión, la curva del sistema se interpola entre 60 puntos y fuera de su rango conserva el extremo: revisa el rango de la curva antes de interpretar escenarios alejados del nominal.")
        if q_points:
            fit = fit_polynomial([q / 1000 for q in q_points], h_points, degree)
            terms = [f"({c:.6g})Q^{{{degree-i}}}" for i, c in enumerate(fit.coefficients)]
            st.latex(r"H_{\mathrm{bomba,nominal}}(Q)=" + "+".join(terms))
            st.caption(f"Ajuste de la curva ingresada, antes de combinar bombas: Q en m³/s, H en m. R² = {fit.r_squared:.5f}.")
        else:
            st.caption("Sin curva de bomba ingresada todavía — esta sección se completa cuando definas los puntos Q-H.")
        st.markdown("**C. Potencia**")
        st.latex(r"P_h=\rho gQH,\quad P_{\mathrm{eje}}=P_h/\eta_b,\quad P_e=P_h/(\eta_b\eta_m)")
        st.write("Potencias en W (divide por 1000 para kW). ηb y ηm son eficiencias de bomba y motor como fracción: 75 % = 0,75. La eficiencia de bomba se interpola si ingresaste todos sus puntos; si no, se usa el valor constante asumido.")
        if nominal:
            q = nominal['Q (L/s)'] / 1000
            detail = evaluate_system(segments, q, 0.0, fluid.density_kg_m3, fluid.viscosity_pa_s)
            st.markdown("**Con tus datos actuales — por tramo**")
            st.dataframe([{'Tramo': seg.label, 'L (m)': seg.length_m, 'D (m)': seg.inside_diameter_m,
                'v (m/s)': ev.velocity_m_s, 'Re': ev.reynolds, 'f': ev.friction_factor,
                'hf (m)': ev.friction_head_loss_m, 'hs (m)': ev.minor_head_loss_m}
                for seg, ev in zip(segments, detail.segment_evaluations)], hide_index=True, use_container_width=True)
            st.caption(f"Caudal nominal mostrado: {nominal['Q (L/s)']:.2f} L/s. ρ = {fluid.density_kg_m3:.2f} kg/m³; μ = {fluid.viscosity_pa_s:.6g} Pa·s. Esta tabla usa el caudal mostrado redondeado.")
        st.markdown("**D. Comprobaciones opcionales**")
        st.latex(r"p_i=\frac{\rho g\max(H_b(0)-z_i,0)}{10^5}\;[\mathrm{bar}],\quad p_i\le p_{\mathrm{admisible},i}")
        st.caption("Presión a caudal cero: zi se reparte por longitud acumulada al inicio de cada tramo; no es un perfil topográfico real. PN manual se refiere a 20 °C. PEXGOL usa tabla 9.1 para agua y el escalón de temperatura superior, sin extrapolar.")
        st.latex(r"NPSH_a=\frac{p_{atm}-p_v}{\rho g}-h_{succion}-h_{f,suc}-h_{s,suc}\ge NPSH_r+M")
        st.latex(r"p_{atm}=101325\left(\frac{293-0.0065z}{293}\right)^{5.2561},\quad p_v=610.8\exp\left(\frac{17.27T}{T+237.3}\right)")
        st.caption("Presiones en Pa; z: altitud (m); T: temperatura (°C); altura de succión positiva si la bomba está sobre el líquido. NPSHr proviene del fabricante y M es el margen en m. La expresión de vapor es para agua; no valida otros líquidos.")
        st.latex(r"a=\sqrt{\frac{K_f/\rho}{1+K_fD/(Ee)}},\quad t_c=2L/a,\quad \Delta H=\begin{cases}a\Delta v/g&t\le t_c\\2L\Delta v/(gt)&t>t_c\end{cases}")
        st.caption("Golpe de ariete simplificado: a (m/s), Kf módulo volumétrico del fluido (Pa), E módulo elástico de tubería (Pa), e espesor (m), t tiempo de cierre (s). Se usa restricción 1 y Kf de agua = 2,15×10⁹ Pa. La altura pico mostrada es H nominal + ΔH; no es una simulación transitoria de toda la red.")
        st.latex(r"\phi=N/N_0,\quad Q'=\phi Q,\quad H'=\phi^2H,\quad P'=\phi^3P")
        st.caption("Afinidad para cambio de velocidad N. Bombas idénticas: en paralelo se suman caudales a igual H; en serie se suman alturas a igual Q. La eficiencia de cada punto se traslada con la curva; una eficiencia constante sigue siendo un supuesto.")


def _render_energy_profile(segments, fluid, nominal, elevation_gain_m, dark_mode: bool = False, no_pump_mode: bool = False, inlet_pressure_head_bar: float = 0.0):
    """elevation_gain_m debe ser el desnivel geométrico REAL (nunca el
    "desnivel efectivo" con presión de borde ya sumada) — ver aviso en
    pressure_boundary_head_m. La presión de entrada real (tie-in) y el
    aporte mecánico de una bomba (0 si no hay bomba todavía) se modelan
    por separado para que la línea piezométrica refleje la instalación
    real, no la carga equivalente usada para dimensionar la bomba."""
    with st.expander("Perfil de energía y presión · ilustrativo", expanded=True):
        st.caption("Origen de cotas en el punto de entrada (tie-in o depósito de succión). Se supone una pendiente uniforme y se reparten las pérdidas de cada tramo a lo largo de su longitud. No hay cotas de terreno intermedias: este perfil no verifica presiones de diseño.")
        if not nominal:
            st.info("Se necesita un punto de operación (o un caudal de diseño) para dibujar el perfil.")
            return
        inlet_pressure_head_m = pressure_to_head_m(inlet_pressure_head_bar, fluid.density_kg_m3) if inlet_pressure_head_bar else 0.0
        pump_head_m = 0.0 if no_pump_mode else nominal['H (m)']
        rows = illustrative_profile(
            segments, nominal['Q (L/s)'] / 1000, pump_head_m, elevation_gain_m, fluid.density_kg_m3,
            fluid.viscosity_pa_s, inlet_pressure_head_m=inlet_pressure_head_m,
        )
        fig = go.Figure()
        for field, label, color, dash, axis in [
            ('energia_m', 'Energía total (m)', '#8aa0b4' if dark_mode else '#526578', 'dot', 'y'),
            ('piezometrica_m', 'Cota piezométrica (m)', '#4fa3e3' if dark_mode else '#155A8A', 'solid', 'y'),
            ('cota_m', 'Cota supuesta de tubería (m)', '#9aa5ae' if dark_mode else '#777777', 'solid', 'y'),
            ('presion_bar', 'Presión relativa (bar)', '#3ec9d6' if dark_mode else '#0599A5', 'dash', 'y2')]:
            fig.add_trace(go.Scatter(x=[r['distancia_m'] for r in rows], y=[r[field] for r in rows], name=label, mode='lines', line=dict(color=color, dash=dash), yaxis=axis))
        for row in rows[1:-1:2]:
            fig.add_vline(x=row['distancia_m'], line_dash='dot', line_color='#3a4f63' if dark_mode else '#cccccc')
        fig.update_layout(template='plotly_dark' if dark_mode else 'plotly_white', height=420, font=dict(family='Times New Roman, Times, serif', size=16),
                          xaxis_title='Distancia desde la bomba (m)', yaxis_title='Cota / energía (m)',
                          yaxis2=dict(title='Presión relativa (bar)', overlaying='y', side='right'),
                          legend=dict(orientation='h', y=-0.25), margin=dict(t=20, b=100),
                          paper_bgcolor="#121d2c" if dark_mode else "white", plot_bgcolor="#121d2c" if dark_mode else "white")
        st.plotly_chart(fig, use_container_width=True, key='pump_energy_profile', config={'displaylogo': False, 'toImageButtonOptions': {'format':st.session_state.get('pump_chart_format','png'), 'filename':'BESB_Piping_perfil', 'width':1600,'height':1000,'scale':2}})
        st.latex(r"E(x)=p_{\mathrm{entrada}}+H_b-\sum h_{\mathrm{pérdidas}},\quad H_p=E-v^2/(2g),\quad p=\rho g(H_p-z)/10^5\;[bar]")
        st.caption("Los cambios de diámetro producen saltos de cota piezométrica por el cambio de velocidad. Las pérdidas de reductores deben ingresarse como accesorios. No se fuerza el extremo del gráfico a presión cero.")
        if no_pump_mode:
            st.metric("Presión residual estimada en el destino (sin bombeo)", f"{rows[-1]['presion_bar']:.3f} bar")
            st.caption(
                "Presión que llegaría al destino con la presión de entrada ingresada, el desnivel "
                "geométrico real y las pérdidas calculadas — sin ningún aporte de bomba. Compárala "
                "con la presión mínima que exige la instalación para decidir si realmente se necesita bombear."
            )
        if any(r['presion_bar'] < 0 for r in rows):
            st.warning("El perfil supuesto presenta presión relativa negativa. Revisa cotas, condiciones de borde y pérdidas con un modelo detallado antes de interpretar el resultado.")
        if st.checkbox("Ver valores del perfil por tramo", key='pump_profile_table'):
            st.dataframe(rows, hide_index=True, use_container_width=True)
