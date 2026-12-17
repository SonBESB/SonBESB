"""Tests for core/geometry/pipe_support_fabrication_report.py."""

from core.geometry.pipe_support_fabrication_report import build_fabrication_report_pdf
from core.models.pipe_support import PipeSupportParameters


def test_builds_a_non_empty_pdf(tmp_path):
    params = PipeSupportParameters(nominal_pipe_diameter_in=8.0, column_height_mm=3000.0)
    output_path = build_fabrication_report_pdf(params, tmp_path / "report.pdf")
    assert output_path.exists()
    content = output_path.read_bytes()
    assert content.startswith(b"%PDF")
    assert len(content) > 500


def test_builds_a_pdf_for_every_table_row(tmp_path):
    for diameter_in in (3.0, 8.0, 14.0, 20.0):
        params = PipeSupportParameters(nominal_pipe_diameter_in=diameter_in, column_height_mm=2000.0)
        output_path = build_fabrication_report_pdf(params, tmp_path / f"report_{diameter_in:g}.pdf")
        assert output_path.stat().st_size > 0


def test_creates_parent_directories_if_missing(tmp_path):
    params = PipeSupportParameters(nominal_pipe_diameter_in=4.0, column_height_mm=2000.0)
    nested_path = tmp_path / "a" / "b" / "c" / "report.pdf"
    output_path = build_fabrication_report_pdf(params, nested_path)
    assert output_path.exists()
