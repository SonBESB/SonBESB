"""Interfaz del catalogo de bombas normalizadas (VOGT serie N / NM).

* ``render_catalog_loader``: en el paso 3, vuelca la curva de un modelo/rodete a la tabla de la bomba.
* ``render_catalog_selector``: en el paso 4, evalua todo el catalogo contra la curva del sistema.

Ambos muestran siempre que los datos son una digitalizacion del catalogo del fabricante, pendiente de
revision humana. Ver core/hydraulics/pump_catalog.py para las decisiones de diseno.
"""

from __future__ import annotations

import csv
import io

import numpy as np
import plotly.graph_objects as go
import streamlit as st

from core.hydraulics.pump_catalog import Catalog, CatalogImpeller, CatalogModel, load_catalog, select_pumps, to_pump_points

_CUBIC_LABEL = "Cúbica (grado 3)"
_QUADRATIC_LABEL = "Cuadrática (grado 2)"
DEFAULT_RPM = 2900.0


def degree_label_for(n_points: int) -> str:
    """Modelo de ajuste valido para n puntos: cubico necesita >= 4 puntos y conviene tener holgura (>= 5);
    con menos se usa el cuadratico (3 puntos lo determinan exactamente)."""
    return _CUBIC_LABEL if n_points >= 5 else _QUADRATIC_LABEL
_PALETTE = ["#155A8A", "#0599A5", "#AA4586", "#A66A12", "#6B61AA", "#527A42"]
_SORTS = {
    "Menor potencia eléctrica": lambda r: (r.electrical_kw is None, r.electrical_kw if r.electrical_kw is not None else 0.0),
    "Mayor eficiencia": lambda r: (r.efficiency is None, -(r.efficiency or 0.0)),
    "Menor exceso de caudal": lambda r: (r.flow_excess_pct is None, r.flow_excess_pct if r.flow_excess_pct is not None else 0.0),
}


def _impeller(model: CatalogModel, label: str) -> CatalogImpeller:
    return next(i for i in model.impellers if i.label == label)


def load_into_pump_form(model: CatalogModel, impeller: CatalogImpeller) -> None:
    """Callback: deja la curva del rodete en el formulario de la bomba (se ejecuta antes del siguiente rerun)."""
    st.session_state["pump_curve_rows"] = to_pump_points(impeller)
    st.session_state["pump_curve_ver"] = int(st.session_state.get("pump_curve_ver", 0)) + 1
    st.session_state["pump_rpm_nominal"] = float(model.rpm)
    st.session_state["pump_degree"] = degree_label_for(len(st.session_state["pump_curve_rows"]))
    st.session_state["pump_no_pump_mode"] = False
    st.session_state["pump_catalog_loaded"] = {
        "fabricante": model.manufacturer, "modelo": model.model, "serie": model.series, "rpm": model.rpm, "rodete": impeller.label,
        "diametro_mm": impeller.diameter_mm, "rodete_texto": impeller.display,
        "altura_cierre_m": impeller.shutoff_head_m, "motor_catalogo_kw": impeller.motor_kw,
        "pagina": model.page, "estado": model.status,
        "rango_recomendado_l_s": [round(impeller.recommended_range_m3_h[0] / 3.6, 3), round(impeller.recommended_range_m3_h[1] / 3.6, 3)],
    }


def clear_catalog_pump() -> None:
    """Callback: quita la bomba del catalogo y vuelve a la tabla de ejemplo para ingresar una curva propia."""
    st.session_state.pop("pump_catalog_loaded", None)
    st.session_state.pop("pump_curve_rows", None)
    st.session_state["pump_curve_ver"] = int(st.session_state.get("pump_curve_ver", 0)) + 1  # reinicia el editor de la curva
    # la tabla de ejemplo tiene 3 puntos: el ajuste cubico (4+ puntos) haria fallar el calculo
    st.session_state["pump_degree"] = _QUADRATIC_LABEL
    st.session_state["pump_rpm_nominal"] = DEFAULT_RPM


def render_loaded_catalog_notice() -> None:
    """Con los catalogos apagados: si hay una curva que vino de un catalogo, se avisa y se puede quitar."""
    loaded = st.session_state.get("pump_catalog_loaded")
    if loaded:
        st.info(
            f"La curva de la tabla viene del catálogo {loaded.get('fabricante', 'VOGT')} ({loaded['modelo']}, catálogo p. {loaded['pagina']}). "
            "Puedes editarla o quitarla para ingresar la tuya."
        )
        st.button("✖ Quitar la curva del catálogo (volver a ingresar mi propia curva)", key="pump_cat_clear_notice", on_click=clear_catalog_pump)


def _model_label(m: CatalogModel) -> str:
    if m.status == "completo":
        return m.model
    return f"{m.model} (potencia en algunos rodetes)" if m.status == "parcial" else f"{m.model} (sin potencia)"


def render_catalog_loader(key_prefix: str) -> None:
    catalog: Catalog = load_catalog()
    loaded = st.session_state.get("pump_catalog_loaded")
    with st.expander("📚 Cargar una bomba de un catálogo de fabricante (VOGT, Calpeda)", expanded=False):
        st.caption(
            "Datos de catálogos de fabricantes, pendientes de revisión humana: no sustituyen la curva certificada ni la "
            "confirmación del fabricante. VOGT está digitalizado del dibujo de sus curvas (agua a 20 °C, 1000 kg/m³); Calpeda se "
            "transcribe de sus tablas impresas. Solo incluyen el rango de uso del fabricante."
        )
        makers = list(catalog.manufacturers)
        c0, c1, c2, c3 = st.columns([1.1, 1, 1, 1])
        maker = c0.selectbox("Fabricante", makers, key=f"{key_prefix}_cat_maker")
        by_maker = [m for m in catalog.models if m.manufacturer == maker]
        rpms = sorted({m.rpm for m in by_maker}, reverse=True)
        rpm = c1.selectbox("Velocidad (rpm)", rpms, format_func=lambda r: f"{r} rpm ({ {2900: 2, 1450: 4, 900: 6}[r] } polos)", key=f"{key_prefix}_cat_rpm_{maker}")
        models = [m for m in by_maker if m.rpm == rpm]
        model_idx = c2.selectbox("Modelo", range(len(models)), format_func=lambda i: _model_label(models[i]), key=f"{key_prefix}_cat_model_{maker}_{rpm}")
        model = models[model_idx]
        imp_label = c3.selectbox("Rodete", [i.label for i in model.impellers], format_func=lambda l: _impeller(model, l).display, key=f"{key_prefix}_cat_imp_{maker}_{rpm}_{model.model}")
        imp = _impeller(model, imp_label)
        lo, hi = imp.recommended_range_m3_h
        eta_txt = f"{imp.best_efficiency * 100:.1f} %" if imp.best_efficiency else "no disponible"
        extra = []
        if imp.shutoff_head_m is not None:
            extra.append(f"altura de cierre (Q = 0): {imp.shutoff_head_m:g} m (dato del catálogo)")
        if imp.motor_kw:
            extra.append(f"motor del fabricante: {imp.motor_kw:g} kW")
        st.markdown(
            f"**{maker} {model.model}** · {imp.display} · {model.rpm} rpm · catálogo p. {model.page}  \n"
            f"Rango de uso: {lo / 3.6:.2f} a {hi / 3.6:.2f} L/s ({lo:.1f} a {hi:.1f} m³/h) · "
            f"H: {imp.points[-1].h_m:.1f} a {max(p.h_m for p in imp.points):.1f} m · eficiencia máxima: {eta_txt}"
            + ("  \n" + " · ".join(extra) if extra else "")
        )
        if not imp.has_efficiency:
            st.warning("Este rodete no tiene curva de potencia/eficiencia validada en nuestros datos: se carga la curva de altura, y tendrás que ingresar una eficiencia constante asumida.")
        st.button("Cargar esta curva en la tabla de la bomba", key=f"{key_prefix}_cat_load", on_click=load_into_pump_form, args=(model, imp))
        if loaded:
            st.success(f"Cargada: {loaded.get('fabricante', 'VOGT')} {loaded['modelo']} · {loaded.get('rodete_texto', loaded['rodete'])} · {loaded['rpm']} rpm (catálogo p. {loaded['pagina']}). Puedes editar la tabla.")
            st.button("✖ Quitar esta bomba del catálogo (volver a ingresar mi propia curva)", key=f"{key_prefix}_cat_clear", on_click=clear_catalog_pump)
        for src in catalog.sources:
            mk = src.get("fabricante", "VOGT")
            n_models = sum(1 for m in catalog.models if m.manufacturer == mk)
            pend = [p["pagina"] for p in catalog.pending_pages if p.get("fabricante") == mk]
            line = f"{mk}: {n_models} modelos ({sum(1 for m in catalog.models if m.manufacturer == mk and m.status == 'completo')} con potencia y eficiencia)."
            if pend:
                line += f" Páginas pendientes de lectura manual: {', '.join(str(p) for p in pend)}."
            st.caption(line)


def render_catalog_selector(
    system_head_fn, system_q, system_h, density, motor_efficiency_pct, default_q_l_s, flow_unit, flow_scale,
    dark_mode, font_family, text_color, key_prefix: str = "pump_catsel",
) -> list[dict]:
    catalog = load_catalog()
    rows_out: list[dict] = []
    with st.expander("🔎 Selector de bombas VOGT para este sistema", expanded=False):
        st.caption(
            "Evalúa cada rodete del catálogo contra la curva de TU sistema y muestra solo los que tienen punto de operación "
            "dentro del rango recomendado por el fabricante. Curvas de agua limpia a 20 °C: para líquidos viscosos hay que "
            "corregirlas. Datos digitalizados, pendientes de revisión humana."
        )
        makers = list(catalog.manufacturers)
        maker_sel = st.multiselect("Fabricantes", makers, default=makers, key=f"{key_prefix}_makers")
        c1, c2, c3 = st.columns(3)
        q_req = c1.number_input("Caudal mínimo requerido (L/s)", min_value=0.0, value=float(round(default_q_l_s, 2)), step=0.5, key=f"{key_prefix}_qreq",
                                help="Solo se listan los rodetes que entregan al menos este caudal en su punto de operación. 0 = sin filtro.")
        rpm_sel = c2.multiselect("Velocidades", [2900, 1450, 900], default=[2900, 1450], format_func=lambda r: f"{r} rpm", key=f"{key_prefix}_rpms")
        only_complete = c3.checkbox("Solo con potencia validada", value=False, key=f"{key_prefix}_complete",
                                    help="Oculta los rodetes de los que solo se pudo leer la curva de altura (sin potencia ni eficiencia validadas).")
        sort_label = st.radio("Ordenar por", list(_SORTS), horizontal=True, key=f"{key_prefix}_sort")
        if not rpm_sel or not maker_sel:
            st.info("Elige al menos un fabricante y una velocidad.")
            return rows_out
        result = select_pumps(
            catalog, system_head_fn, density, design_flow_m3_s=(q_req / 1000.0 if q_req > 0 else None),
            motor_efficiency=motor_efficiency_pct / 100.0, rpms=tuple(rpm_sel), include_partial=not only_complete,
            manufacturers=tuple(maker_sel),
        )
        discarded = {k: v for k, v in result.discarded.items() if v}
        if not result.rows:
            st.warning("Ningún rodete del catálogo tiene punto de operación recomendado para este sistema con esos filtros.")
            if discarded:
                st.caption("Descartados: " + "; ".join(f"{v} {k}" for k, v in discarded.items()) + ".")
            return rows_out
        ordered = sorted(result.rows, key=_SORTS[sort_label])
        shown = ordered[:25]
        qcol = f"Q ({flow_unit})"
        for r in shown:
            rows_out.append({
                "Fabricante": r.model.manufacturer, "Modelo": r.model.model, "rpm": r.model.rpm, "Rodete": r.impeller.display,
                qcol: round(r.flow_m3_s * 1000.0 * flow_scale, 2), "H (m)": round(r.head_m, 2),
                "η (%)": round(r.efficiency * 100, 1) if r.efficiency is not None else None,
                "P eléctrica (kW)": round(r.electrical_kw, 2) if r.electrical_kw is not None else None,
                "Motor ISO 5199 sugerido (kW)": r.motor_kw, "Motor del catálogo (kW)": r.catalog_motor_kw,
                "NPSHr (m)": round(r.npsh_required_m, 2) if r.npsh_required_m is not None else None,
                "Exceso de caudal (%)": round(r.flow_excess_pct, 1) if r.flow_excess_pct is not None else None,
                "Pág.": r.model.page,
                "Observaciones": " ".join(r.warnings),
            })
        st.markdown(f"**{len(result.rows)} rodetes** cumplen; se muestran los {len(shown)} primeros por «{sort_label.lower()}».")
        st.dataframe(rows_out, use_container_width=True, hide_index=True)
        if discarded:
            st.caption("Descartados: " + "; ".join(f"{v} {k}" for k, v in discarded.items()) + ".")
        st.caption(
            "NPSHr es la curva única del modelo; el catálogo pide sumar al menos 0,5 m de margen. «Motor ISO 5199» es el motor "
            "estándar sugerido por el catálogo para la potencia al eje calculada con tu densidad. Es un criterio técnico "
            "preliminar: faltan costo, disponibilidad y confirmación de VOGT."
        )

        fig = go.Figure()
        fig.add_trace(go.Scatter(x=[q * 1000.0 * flow_scale for q in system_q], y=system_h, name="Sistema", line=dict(color="orange", width=3),
                                 hovertemplate="%{y:.2f} m"))
        for i, r in enumerate(shown[:6]):
            color = _PALETTE[i % len(_PALETTE)]
            q_pts = [p.q_m3_h / 3600.0 * 1000.0 * flow_scale for p in r.impeller.points]
            label = f"{r.model.manufacturer} {r.model.model} · {r.impeller.display} · {r.model.rpm} rpm"
            fig.add_trace(go.Scatter(x=q_pts, y=[p.h_m for p in r.impeller.points], name=label, line=dict(color=color), hovertemplate="%{y:.2f} m"))
            fig.add_trace(go.Scatter(x=[r.flow_m3_s * 1000.0 * flow_scale], y=[r.head_m], mode="markers", showlegend=False, marker=dict(size=10, color=color),
                                     name=f"{label} · operación", hovertext=[f"Q={r.flow_m3_s * 1000.0 * flow_scale:.2f} {flow_unit}<br>H={r.head_m:.2f} m"], hovertemplate="%{hovertext}"))
        fig.update_layout(
            title=dict(text="Primeras opciones del catálogo contra la curva del sistema", x=0.5, xanchor="center", xref="paper", font=dict(family=font_family, size=18, color=text_color)),
            height=470, margin=dict(l=25, r=25, t=65, b=130), hovermode="x unified",
            legend=dict(orientation="h", x=0.5, xanchor="center", y=0.0, yref="container", yanchor="bottom", font=dict(family=font_family, size=13, color=text_color)),
            template="plotly_dark" if dark_mode else "plotly_white", font=dict(family=font_family, size=14, color=text_color),
            paper_bgcolor="#121d2c" if dark_mode else "white", plot_bgcolor="#121d2c" if dark_mode else "white",
            hoverlabel=dict(font=dict(family=font_family, size=14), bgcolor="#1c2e40" if dark_mode else "white"),
            xaxis_title=f"Caudal ({flow_unit})", yaxis_title="Altura (m)",
        )
        st.plotly_chart(fig, use_container_width=True, theme=None, key="pump_catsel_chart", config={"displaylogo": False})
        st.caption("Cada curva se dibuja solo en el rango de funcionamiento recomendado por el fabricante.")

        options = list(range(len(shown)))
        pick = st.selectbox("Usar una de estas opciones como bomba principal", options, format_func=lambda i: f"{shown[i].model.manufacturer} {shown[i].model.model} · {shown[i].impeller.display} · {shown[i].model.rpm} rpm", key=f"{key_prefix}_pick")
        st.button("Cargar como bomba principal (paso 3)", key=f"{key_prefix}_use", on_click=load_into_pump_form, args=(shown[pick].model, shown[pick].impeller))

        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(rows_out[0].keys()))
        w.writeheader()
        w.writerows(rows_out)
        st.download_button("📥 Descargar la selección (CSV)", data=buf.getvalue(), file_name="BESB_Piping_seleccion_vogt.csv", mime="text/csv", key=f"{key_prefix}_csv")
    return rows_out
