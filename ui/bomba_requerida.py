"""Vista "Bomba requerida" para BESB Piping.

Se usa cuando esta activo "Calcular sin bomba": en vez de pedir una curva de fabricante dibuja la curva del sistema, el
punto de diseno, los limites de operacion y una curva de bomba REFERENCIAL, y entrega la especificacion que debe cumplir
cualquier bomba candidata. Calculo en core/hydraulics/required_pump.py (probado con un oraculo hecho a mano).

Modulo original entregado por el usuario; cambios al integrarlo, y por que:

* La curva del sistema se evalua EXACTA (``H_sistema``), no con la funcion interpolada de la app: esa repite el ultimo valor
  fuera de su rango muestreado (2,1 x Q de diseno) y el grafico llega mas lejos, asi que salia plana y los limites quedaban
  sobre una curva falsa.
* El caudal de diseno se toma del paso 3 (no se pide dos veces: dos valores distintos darian dos disenos distintos).
* La densidad es la del fluido de la app (el original fijaba 1000 kg/m3 y g = 9,81).
* Si la altura maxima a caudal cero no supera la de diseno, se informa (el original calculaba una curva con k <= 0 sin avisar).
* El estilo del grafico sigue al resto de la app (modo oscuro, tipo de letra).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from core.hydraulics.required_pump import (
    CUT_MARGIN_M,
    REF_CLOSURE_EXTRA_M,
    VSD_REF_FACTOR,
    inside_diameter_m,
    required_pump_spec,
)


def render_bomba_requerida(
    H_sistema,
    design_flow_ls: float,
    density_kg_m3: float,
    last_segment_di_mm: float | None = None,
    dark_mode: bool = False,
    font_family: str = "Times New Roman, Times, serif",
    text_color: str = "#111111",
    key_prefix: str = "pump_req",
) -> None:
    """H_sistema: funcion Q[L/s] -> H[m] EXACTA (no interpolada). design_flow_ls: caudal de diseno del paso 3."""
    st.subheader("Bomba requerida (según caudal y altura)")
    st.caption(
        "Muestra lo que debe cumplir la bomba. La curva azul es REFERENCIAL (forma típica de multietapa), no un modelo "
        f"comercial. Supuestos del método: cierre mínimo = corte + {CUT_MARGIN_M:g} m; la curva referencial cierra "
        f"{REF_CLOSURE_EXTRA_M:g} m sobre el corte (o en el máximo admisible); con variador cierra a {VSD_REF_FACTOR:g} × la altura de diseño."
    )
    st.caption(f"Caudal de diseño (del paso 3): **{design_flow_ls:.3f} L/s** ({design_flow_ls * 60:.0f} L/min · {design_flow_ls * 3.6:.1f} m³/h). Cámbialo en el paso 3.")

    c1, c2 = st.columns(2)
    dH = c1.number_input("Diferencial presostato (m)", 0.0, 30.0, 10.0, 0.5, key=f"{key_prefix}_dh",
                         help="Corte = partida + diferencial (Rev. 0: +10 m). 0 si es variador.")
    H0_max = c2.number_input("Altura máx. a caudal cero (m)", 10.0, 300.0, 70.0, 1.0, key=f"{key_prefix}_h0max",
                             help="Límite del equipo más débil aguas abajo (ej. ablandador 7 bar ≈ 70 m).")
    c4, c5, c6 = st.columns(3)
    De = c4.number_input("Descarga: diámetro exterior (mm)", 10.0, 1000.0, 48.3, 0.1, key=f"{key_prefix}_de")
    e = c5.number_input("Descarga: espesor (mm)", 0.5, 50.0, 5.08, 0.01, key=f"{key_prefix}_e")
    incr = c6.number_input("Incrustación por pared (mm)", 0.0, 10.0, 2.0, 0.1, key=f"{key_prefix}_incr")
    c7, c8 = st.columns(2)
    v_max = c7.number_input("Velocidad máxima (m/s)", 0.5, 5.0, 2.5, 0.1, key=f"{key_prefix}_vmax")
    eta = c8.number_input("Eficiencia estimada (%)", 10.0, 90.0, 45.0, 1.0, key=f"{key_prefix}_eta") / 100.0

    try:
        di_m = inside_diameter_m(De, e, incr)
    except ValueError as exc:
        st.error(str(exc))
        return
    if last_segment_di_mm:
        st.caption(
            f"Diámetro interior usado para el límite de velocidad: {di_m * 1000:.1f} mm (con incrustación). "
            f"El último tramo del paso 2 tiene DI {last_segment_di_mm:g} mm: si la descarga es ese tramo, usa sus datos aquí."
        )

    Qd = float(design_flow_ls)
    Hd = float(H_sistema(Qd))
    spec = required_pump_spec(Qd, Hd, dH, H0_max, di_m, v_max, eta, density_kg_m3)

    # ------------------------------------------------------------------ grafico
    q_max = max(spec.max_flow_ls_by_velocity, 2 * Qd) * 1.1
    q = np.linspace(0, q_max, 120)
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=q, y=[H_sistema(x) for x in q], name="Curva del sistema", line=dict(color="#a78bfa" if dark_mode else "#6a4ce2", width=2.5),
                             hovertemplate="%{y:.2f} m"))
    if spec.curve_k > 0:
        qp = q[spec.shutoff_ref_m - spec.curve_k * q**2 > 0]
        fig.add_trace(go.Scatter(x=qp, y=spec.shutoff_ref_m - spec.curve_k * qp**2, name="Bomba requerida (referencial)",
                                 line=dict(color="#4aa3ff" if dark_mode else "#257de0", width=2, dash="dot"), hovertemplate="%{y:.2f} m"))
    fig.add_trace(go.Scatter(x=[Qd], y=[Hd], mode="markers", name="Punto de diseño", marker=dict(color="#ec4647", size=11, line=dict(color="white", width=2)),
                             hovertemplate=f"Q={Qd:.2f} L/s<br>H={Hd:.2f} m"))
    if spec.cut_flow_ls:
        fig.add_trace(go.Scatter(x=[spec.cut_flow_ls], y=[spec.cut_head_m], mode="markers", name="Corte (Qb)",
                                 marker=dict(color="#257de0", size=9, line=dict(color="white", width=2)),
                                 hovertemplate=f"Q={spec.cut_flow_ls:.2f} L/s<br>H={spec.cut_head_m:.2f} m"))
    ref = dict(color="#9aa7b4", width=1.5, dash="dash")
    if dH > 0:
        fig.add_hline(y=Hd, line=ref, annotation_text=f"Partida {Hd:.1f} m", annotation_position="top left")
        fig.add_hline(y=spec.cut_head_m, line=ref, annotation_text=f"Corte {spec.cut_head_m:.1f} m", annotation_position="top left")
    fig.add_hline(y=H0_max, line=ref, annotation_text=f"Cierre máx. {H0_max:.0f} m", annotation_position="top left")
    fig.add_vline(x=spec.max_flow_ls_by_velocity, line=ref, annotation_text=f"v = {v_max:g} m/s", annotation_position="bottom right")
    fig.update_layout(
        xaxis_title="Caudal Q (L/s)", yaxis_title="Altura H (m)", height=470, hovermode="x unified",
        legend=dict(orientation="h", x=0.5, xanchor="center", y=1.12, font=dict(family=font_family, size=13, color=text_color)),
        margin=dict(t=70, l=10, r=10, b=10), template="plotly_dark" if dark_mode else "plotly_white",
        font=dict(family=font_family, size=14, color=text_color),
        paper_bgcolor="#121d2c" if dark_mode else "white", plot_bgcolor="#121d2c" if dark_mode else "white",
        hoverlabel=dict(font=dict(family=font_family, size=14), bgcolor="#1c2e40" if dark_mode else "white"),
    )
    fig.update_yaxes(range=[0, max(H0_max, Hd) * 1.15])
    st.plotly_chart(fig, use_container_width=True, theme=None, key=f"{key_prefix}_chart", config={"displaylogo": False})

    # ------------------------------------------------------------ especificacion
    rows = [
        ("Punto de diseño", f"{Qd:.2f} L/s ({Qd * 60:.0f} L/min · {Qd * 3.6:.1f} m³/h) a ≥ {Hd:.1f} m"),
        ("Altura a caudal cero", f"entre {spec.shutoff_min_m:.0f} y {H0_max:.0f} m" if dH > 0 else f"≤ {H0_max:.0f} m"),
        ("Caudal en el corte", f"≈ {spec.cut_flow_ls:.2f} L/s ({spec.cut_flow_ls * 60:.0f} L/min)" if spec.cut_flow_ls else "No aplica (variador)"),
        ("Caudal máximo en operación", f"≤ {spec.max_flow_ls_by_velocity:.2f} L/s ({spec.max_flow_ls_by_velocity * 60:.0f} L/min) por velocidad {v_max:g} m/s"),
        ("Forma de la curva", "Con pendiente (multietapa); una curva plana no permite presostato" if dH > 0 else "Variador: la forma de la curva es menos crítica"),
        ("Potencia estimada", f"≈ {spec.shaft_kw:.2f} kW al eje (η = {eta * 100:.0f} %, ρ = {density_kg_m3:.0f} kg/m³)"),
    ]
    st.table(pd.DataFrame(rows, columns=["Requisito", "Valor"]))
    for issue in spec.issues:
        st.error(issue)
