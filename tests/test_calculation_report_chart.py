"""El grafico del PDF dibuja los puntos de la figura tal como estan; sus
rotulos de ejes deben salir de esa misma figura. Regresion: antes el rotulo
del eje X era 'Caudal (L/s)' fijo, asi que con el selector en L/min el PDF
mostraba valores en L/min bajo un rotulo en L/s."""

from __future__ import annotations

import plotly.graph_objects as go
from reportlab.graphics.shapes import String

from core.hydraulics.calculation_report import _chart


def _texts(drawing) -> list[str]:
    return [e.text for e in drawing.contents if isinstance(e, String)]


def _figure(**layout) -> go.Figure:
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=[0, 60, 120], y=[18.0, 22.0, 30.0], name="Sistema", line=dict(color="#526578")))
    fig.update_layout(**layout)
    return fig


def test_pdf_chart_uses_the_unit_label_of_the_figure():
    texts = _texts(_chart(_figure(xaxis_title="Caudal (L/min)", yaxis_title="Altura (m)")))
    assert "Caudal (L/min)" in texts
    assert "Caudal (L/s)" not in texts


def test_pdf_chart_shows_axis_text_edited_by_the_user():
    texts = _texts(_chart(_figure(xaxis_title="Q (L/min)", yaxis_title="Carga H (m.c.a.)")))
    assert "Q (L/min)" in texts
    assert "Carga H (m.c.a.)" in texts


def test_pdf_chart_falls_back_to_the_default_labels_without_axis_titles():
    texts = _texts(_chart(_figure()))
    assert "Caudal (L/s)" in texts
    assert "Altura (m)" in texts


def test_pdf_chart_legend_uses_the_trace_names_the_user_set():
    fig = _figure()
    fig.data[0].name = "Bomba 1 - 1,5 HP"
    assert "Bomba 1 - 1,5 HP" in _texts(_chart(fig))


def test_pdf_chart_ignores_hover_helper_rows():
    # Las filas auxiliares que ordenan el cuadro de hover (meta="hover_helper") no son curvas:
    # no deben dibujarse ni aparecer en la leyenda del PDF.
    fig = _figure()
    fig.add_trace(go.Scatter(x=[0, 60, 120], y=[18.0, 22.0, 30.0], name="aux", mode="lines", line=dict(width=0), meta="hover_helper"))
    texts = _texts(_chart(fig))
    assert "Sistema" in texts
    assert "aux" not in texts
