"""Tests for core/geometry/pipe_support_geometry.py."""

import math

import pytest

from core.geometry.pipe_support_geometry import build_pipe_support_geometry
from core.models.pipe_support import BASE_PLATE_THICKNESS_MM, CAP_PLATE_THICKNESS_MM, LEVELING_MORTAR_MM, PipeSupportParameters


def test_base_and_cap_plate_footprint_matches_the_tables_cap_width():
    params = PipeSupportParameters(nominal_pipe_diameter_in=8.0, column_height_mm=3000.0)
    geometry = build_pipe_support_geometry(params)
    assert geometry.base_plate.width_mm == 350.0
    assert geometry.base_plate.depth_mm == 350.0
    assert geometry.cap_plate.width_mm == 350.0
    assert geometry.cap_plate.depth_mm == 350.0


def test_plate_thicknesses_match_fixed_constants():
    params = PipeSupportParameters(nominal_pipe_diameter_in=4.0, column_height_mm=2000.0)
    geometry = build_pipe_support_geometry(params)
    assert geometry.base_plate.thickness_mm == BASE_PLATE_THICKNESS_MM
    assert geometry.cap_plate.thickness_mm == CAP_PLATE_THICKNESS_MM
    assert geometry.leveling_mortar_mm == LEVELING_MORTAR_MM


@pytest.mark.parametrize(
    "diameter_in,profile_code,expected_nominal_mm",
    [(4.0, "C12.5x8.19", 125.0), (8.0, "C15x7.53", 150.0), (14.0, "IC20x40.7", 200.0), (20.0, "IC30x53.2", 300.0)],
)
def test_column_nominal_cross_section_parses_the_profile_codes_leading_number(diameter_in, profile_code, expected_nominal_mm):
    params = PipeSupportParameters(nominal_pipe_diameter_in=diameter_in, column_height_mm=2000.0)
    geometry = build_pipe_support_geometry(params)
    assert geometry.column.profile_code == profile_code
    assert math.isclose(geometry.column.nominal_cross_section_mm, expected_nominal_mm)


def test_column_height_passes_through_from_params():
    params = PipeSupportParameters(nominal_pipe_diameter_in=4.0, column_height_mm=2750.0)
    geometry = build_pipe_support_geometry(params)
    assert geometry.column.height_mm == 2750.0


def test_saddle_outer_diameter_uses_the_nominal_pipe_size_approximation():
    params = PipeSupportParameters(nominal_pipe_diameter_in=10.0, column_height_mm=2000.0)
    geometry = build_pipe_support_geometry(params)
    assert math.isclose(geometry.saddle.pipe_outer_diameter_mm, 10.0 * 25.4)
    assert geometry.saddle.length_mm == geometry.cap_plate.width_mm


def test_total_height_sums_every_stacked_part():
    params = PipeSupportParameters(nominal_pipe_diameter_in=4.0, column_height_mm=3000.0)
    geometry = build_pipe_support_geometry(params)
    expected = LEVELING_MORTAR_MM + BASE_PLATE_THICKNESS_MM + 3000.0 + CAP_PLATE_THICKNESS_MM
    assert math.isclose(geometry.total_height_mm, expected)


def test_geometry_always_discloses_its_three_unconfirmed_assumptions():
    params = PipeSupportParameters(nominal_pipe_diameter_in=4.0, column_height_mm=2000.0)
    geometry = build_pipe_support_geometry(params)
    assert len(geometry.warnings) == 3
    assert any("perfil" in w.lower() and "NO es la seccion real" in w for w in geometry.warnings)
    assert any("OD real" in w for w in geometry.warnings)
    assert any("placa base" in w.lower() for w in geometry.warnings)
