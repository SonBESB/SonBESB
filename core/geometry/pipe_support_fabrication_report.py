"""Fabrication-table PDF for a pedestal pipe support — reproduces the real
source drawing's parametric table for one selected pipe diameter, with
zero invented dimensions (every number here is transcribed verbatim from
core/models/pipe_support.py, which itself cites the source drawing).

This is deliberately independent from the schematic 3D solid in
cad/backends/pipe_support_cadquery_backend.py: the table below is 100%
traceable to the real drawing, while that solid still has placeholder
assumptions (see its module docstring).
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core.models.pipe_support import (
    BASE_PLATE_THICKNESS_MM,
    CAP_PLATE_THICKNESS_MM,
    COLUMN_HEIGHT_MAX_MM,
    CRADLE_WIDTH_MAX_MM,
    FINISH_STANDARD,
    LEVELING_MORTAR_MM,
    MATERIAL_STANDARD,
    SOURCE_DRAWING,
    PipeSupportParameters,
)


def build_fabrication_report_pdf(params: PipeSupportParameters, output_path: Path) -> Path:
    row = params.table_row
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("TitleBESB", parent=styles["Title"], fontSize=14)
    body_style = styles["BodyText"]
    small_style = ParagraphStyle("SmallBESB", parent=styles["BodyText"], fontSize=8, leading=10)

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, title="Soporte Pedestal de Cañería")
    story = []

    story.append(Paragraph("Soporte Pedestal de Cañería Horizontal", title_style))
    story.append(Spacer(1, 6))
    story.append(Paragraph(f"Fuente: {SOURCE_DRAWING}", small_style))
    story.append(Spacer(1, 10))

    selection_rows = [
        ["Diámetro nominal de cañería", f'{params.nominal_pipe_diameter_in:g}"'],
        ["Rango de tabla seleccionado", row.pipe_range_label],
        ["Altura de columna (sitio)", f"{params.column_height_mm:g} mm (máx. {COLUMN_HEIGHT_MAX_MM:g} mm)"],
    ]
    selection_table = Table(selection_rows, colWidths=[70 * mm, 90 * mm])
    selection_table.setStyle(
        TableStyle(
            [
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f0f0f0")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    story.append(selection_table)
    story.append(Spacer(1, 14))

    story.append(Paragraph("Tabla paramétrica (verbatim del plano)", styles["Heading2"]))
    table_header = ["Ø Cañería", "A", "B", "C (mm)", "Ø Perf. (mm)", "Ø Perno"]
    table_rows = [table_header, [
        row.pipe_range_label,
        row.column_profile,
        row.base_plate_profile,
        f"{row.cap_width_mm:g}",
        f"{row.bolt_hole_diameter_mm:g}",
        row.bolt_diameter_label,
    ]]
    param_table = Table(table_rows, colWidths=[26 * mm, 28 * mm, 28 * mm, 22 * mm, 28 * mm, 22 * mm])
    param_table.setStyle(
        TableStyle(
            [
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#d9d9d9")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    story.append(param_table)
    story.append(Spacer(1, 14))

    story.append(Paragraph(f"Sección A — patrón de pernos ({row.bolt_pattern.applies_to_label})", styles["Heading2"]))
    bolt_rows = [
        ["Altura total", f"{row.bolt_pattern.overall_height_mm:g} mm"],
        ["Dimensión 1", f"{row.bolt_pattern.dim_1_mm:g} mm"],
        ["Dimensión 2", f"{row.bolt_pattern.dim_2_mm:g} mm"],
        ["Dimensión 3", f"{row.bolt_pattern.dim_3_mm:g} mm"],
        ["Ancho C (1/2 + 1/2)", f"{row.cap_width_mm:g} mm ({row.cap_width_mm / 2:g} + {row.cap_width_mm / 2:g})"],
    ]
    bolt_table = Table(bolt_rows, colWidths=[70 * mm, 60 * mm])
    bolt_table.setStyle(
        TableStyle(
            [
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f0f0f0")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    story.append(bolt_table)
    story.append(Spacer(1, 14))

    story.append(Paragraph("Dimensiones fijas (todas las filas)", styles["Heading2"]))
    fixed_rows = [
        ["Ancho máx. de cuna", f"{CRADLE_WIDTH_MAX_MM:g} mm (MAX)"],
        ["Altura máx. de columna", f"{COLUMN_HEIGHT_MAX_MM:g} mm (MÁXIMO)"],
        ["Mortero de nivelación", f"{LEVELING_MORTAR_MM:g} mm"],
        ["Placa de tapa", f"PL. {CAP_PLATE_THICKNESS_MM:g} mm"],
        ["Placa base", f"PL. {BASE_PLATE_THICKNESS_MM:g} mm"],
        ["Material", MATERIAL_STANDARD],
        ["Terminación", FINISH_STANDARD],
    ]
    fixed_table = Table(fixed_rows, colWidths=[70 * mm, 90 * mm])
    fixed_table.setStyle(
        TableStyle(
            [
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f0f0f0")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]
        )
    )
    story.append(fixed_table)

    if params.notes:
        story.append(Spacer(1, 14))
        story.append(Paragraph("Notas", styles["Heading2"]))
        story.append(Paragraph(params.notes, body_style))

    doc.build(story)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(buffer.getvalue())
    return output_path
