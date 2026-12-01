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
    st.session_state["pump_degree"] = _CUBIC_LABEL
    st.session_state["pump_no_pump_mode"] = False
    st.session_state["pump_catalog_loaded"] = {
        "modelo": model.model, "serie": model.series, "rpm": model.rpm, "rodete": impeller.label, "diametro_mm": impeller.diameter_mm,
        "pagina": model.page, "estado": model.status,
        "rango_recomendado_l_s": [round(impeller.recommended_range_m3_h[0] / 3.6, 3), round(impeller.recommended_range_m3_h[1] / 3.6, 3)],
    }


def _model_label(m: CatalogModel) -> str:
    return f"{m.model}" + ("" if m.status == "completo" else " (sin potencia)")


def render_catalog_loader(key_prefix: str) -> None:
    catalog: Catalog = load_catalog()
    loaded = st.session_state.get("pump_catalog_loaded")
    with st.expander("📚 Cargar una bomba del catálogo VOGT (serie N / NM, 50 Hz)", expanded=False):
        st.caption(
            "Digitalizado del catálogo «Serie Normalizada: Catálogo de Selección» de VOGT (agua a 20 °C, 1000 kg/m³). "
            "Son datos del fabricante leídos del dibujo vectorial del PDF y pendientes de revisión humana: no sustituyen la "
            "curva certificada. Solo incluyen el rango de funcionamiento recomendado por el fabricante (sin caudal cero)."
        )
        rpms = sorted({m.rpm for m in catalog.models}, reverse=True)
        c1, c2, c3 = st.columns(3)
        rpm = c1.selectbox("Velocidad (rpm)", rpms, format_func=lambda r: f"{r} rpm ({ {2900: 2, 1450: 4, 900: 6}[r] } polos)", key=f"{key_prefix}_cat_rpm")
        models = [m for m in catalog.models if m.rpm == rpm]
        model_idx = c2.selectbox("Modelo", range(len(models)), format_func=lambda i: _model_label(models[i]), key=f"{key_prefix}_cat_model_{rpm}")
        model = models[model_idx]
        imp_label = c3.selectbox("Diámetro de rodete", [i.label for i in model.impellers], format_func=lambda l: f"{l[1:]} mm", key=f"{key_prefix}_cat_imp_{rpm}_{model.model}")
        imp = _impeller(model, imp_label)
        lo, hi = imp.recommended_range_m3_h
        eta_txt = f"{imp.best_efficiency * 100:.1f} %" if imp.best_efficiency else "no disponible"
        st.markdown(
            f"**{model.model}** · rodete {imp.diameter_mm} mm · {model.rpm} rpm · catálogo p. {model.page}  \n"
            f"Rango recomendado: {lo / 3.6:.2f} a {hi / 3.6:.2f} L/s ({lo:.1f} a {hi:.1f} m³/h) · "
            f"H: {imp.points[-1].h_m:.1f} a {max(p.h_m for p in imp.points):.1f} m · eficiencia máxima derivada: {eta_txt}"
        )
        if model.status != "completo":
            st.warning("Este modelo no tiene curva de potencia validada: se carga la curva de altura, y tendrás que ingresar una eficiencia constante asumida.")
        st.button("Cargar esta curva en la tabla de la bomba", key=f"{key_prefix}_cat_load", on_click=load_into_pump_form, args=(model, imp))
        if loaded:
            st.success(f"Cargada: {loaded['modelo']} · rodete {loaded['diametro_mm']} mm · {loaded['rpm']} rpm (catálogo p. {loaded['pagina']}). Puedes editar la tabla.")
        if catalog.pending_pages:
            st.caption(
                f"Cobertura: {len(catalog.models)} de {len(catalog.models) + len(catalog.pending_pages)} páginas de curvas "
                f"({sum(1 for m in catalog.models if m.status == 'completo')} con potencia y eficiencia). "
                f"Pendientes de lectura manual: {', '.join(str(p['pagina']) for p in catalog.pending_pages)}."
            )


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
        c1, c2, c3 = st.columns(3)
        q_req = c1.number_input("Caudal mínimo requerido (L/s)", min_value=0.0, value=float(round(default_q_l_s, 2)), step=0.5, key=f"{key_prefix}_qreq",
                                help="Solo se listan los rodetes que entregan al menos este caudal en su punto de operación. 0 = sin filtro.")
        rpm_sel = c2.multiselect("Velocidades", [2900, 1450, 900], default=[2900, 1450], format_func=lambda r: f"{r} rpm", key=f"{key_prefix}_rpms")
        only_complete = c3.checkbox("Solo con potencia validada", value=False, key=f"{key_prefix}_complete",
                                    help="Oculta los modelos de los que solo se pudo leer la curva de altura (sin potencia ni eficiencia).")
        sort_label = st.radio("Ordenar por", list(_SORTS), horizontal=True, key=f"{key_prefix}_sort")
        if not rpm_sel:
            st.info("Elige al menos una velocidad.")
            return rows_out
        result = select_pumps(
            catalog, system_head_fn, density, design_flow_m3_s=(q_req / 1000.0 if q_req > 0 else None),
            motor_efficiency=motor_efficiency_pct / 100.0, rpms=tuple(rpm_sel), include_partial=not only_complete,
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
                "Modelo": r.model.model, "rpm": r.model.rpm, "Rodete (mm)": r.impeller.diameter_mm,
                qcol: round(r.flow_m3_s * 1000.0 * flow_scale, 2), "H (m)": round(r.head_m, 2),
                "η (%)": round(r.efficiency * 100, 1) if r.efficiency is not None else None,
                "P eléctrica (kW)": round(r.electrical_kw, 2) if r.electrical_kw is not None else None,
                "Motor ISO 5199 (kW)": r.motor_kw,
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
            label = f"{r.model.model} · {r.impeller.diameter_mm} mm · {r.model.rpm} rpm"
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
        pick = st.selectbox("Usar una de estas opciones como bomba principal", options, format_func=lambda i: f"{shown[i].model.model} · {shown[i].impeller.diameter_mm} mm · {shown[i].model.rpm} rpm", key=f"{key_prefix}_pick")
        st.button("Cargar como bomba principal (paso 3)", key=f"{key_prefix}_use", on_click=load_into_pump_form, args=(shown[pick].model, shown[pick].impeller))

        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(rows_out[0].keys()))
        w.writeheader()
        w.writerows(rows_out)
        st.download_button("📥 Descargar la selección (CSV)", data=buf.getvalue(), file_name="BESB_Piping_seleccion_vogt.csv", mime="text/csv", key=f"{key_prefix}_csv")
    return rows_out
