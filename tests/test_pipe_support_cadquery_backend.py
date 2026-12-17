"""Tests for the optional CadQuery pipe-support backend.

Skips entirely (not fails) when cadquery is not installed, same
convention as tests/test_cadquery_backend.py.
"""

import pytest

cadquery = pytest.importorskip("cadquery")

from cad.backends.pipe_support_cadquery_backend import CadQueryPipeSupportBackend  # noqa: E402
from core.geometry.pipe_support_geometry import build_pipe_support_geometry  # noqa: E402
from core.models.pipe_support import PipeSupportParameters  # noqa: E402


def test_golden_case_builds_a_valid_solid():
    params = PipeSupportParameters(nominal_pipe_diameter_in=8.0, column_height_mm=3000.0)
    geometry = build_pipe_support_geometry(params)
    backend = CadQueryPipeSupportBackend()
    solid = backend.build_solid(geometry)
    assert solid.val().isValid()
    assert solid.val().Volume() > 0


def test_taller_column_increases_solid_volume():
    params_short = PipeSupportParameters(nominal_pipe_diameter_in=8.0, column_height_mm=1000.0)
    params_tall = PipeSupportParameters(nominal_pipe_diameter_in=8.0, column_height_mm=4000.0)
    backend = CadQueryPipeSupportBackend()
    v_short = backend.build_solid(build_pipe_support_geometry(params_short)).val().Volume()
    v_tall = backend.build_solid(build_pipe_support_geometry(params_tall)).val().Volume()
    assert v_tall > v_short


def test_exports_step_and_stl(tmp_path):
    params = PipeSupportParameters(nominal_pipe_diameter_in=4.0, column_height_mm=2500.0)
    geometry = build_pipe_support_geometry(params)
    backend = CadQueryPipeSupportBackend()
    solid = backend.build_solid(geometry)

    step_path = backend.export_step(solid, tmp_path / "pipe_support.step")
    stl_path = backend.export_stl(solid, tmp_path / "pipe_support.stl")
    assert step_path.stat().st_size > 0
    assert stl_path.stat().st_size > 0
