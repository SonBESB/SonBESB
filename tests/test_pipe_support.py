"""Tests for core/models/pipe_support.py — the pedestal pipe support's
real parametric table (AMEC STD No. 86), transcribed verbatim from the
source drawing supplied by the user."""

import pytest

from core.models.pipe_support import (
    BOLT_PATTERN_LARGE,
    BOLT_PATTERN_SMALL,
    CAP_PLATE_THICKNESS_MM,
    COLUMN_HEIGHT_MAX_MM,
    CRADLE_WIDTH_MAX_MM,
    PIPE_SUPPORT_TABLE,
    PipeDiameterOutOfRangeError,
    PipeSupportParameters,
    lookup_table_row,
)


def test_table_has_exactly_the_four_rows_on_the_drawing():
    assert len(PIPE_SUPPORT_TABLE) == 4
    labels = [row.pipe_range_label for row in PIPE_SUPPORT_TABLE]
    assert labels == ['3" @ 4"', '6" @ 10"', '12" @ 16"', '18" @ 24"']


def test_table_values_are_verbatim_from_the_drawing():
    row = PIPE_SUPPORT_TABLE[0]
    assert row.column_profile == "C12.5x8.19"
    assert row.base_plate_profile == "L8x5.96"
    assert row.cap_width_mm == 300.0
    assert row.bolt_hole_diameter_mm == 18.0
    assert row.bolt_diameter_label == '5/8"'

    row = PIPE_SUPPORT_TABLE[3]
    assert row.column_profile == "IC30x53.2"
    assert row.base_plate_profile == "C20x20.3"
    assert row.cap_width_mm == 500.0
    assert row.bolt_hole_diameter_mm == 30.0
    assert row.bolt_diameter_label == '1"'


@pytest.mark.parametrize(
    "diameter_in,expected_label",
    [(3.0, '3" @ 4"'), (4.0, '3" @ 4"'), (8.0, '6" @ 10"'), (12.0, '12" @ 16"'), (24.0, '18" @ 24"')],
)
def test_lookup_table_row_selects_the_right_range(diameter_in, expected_label):
    row = lookup_table_row(diameter_in)
    assert row.pipe_range_label == expected_label


def test_lookup_table_row_never_interpolates_outside_3_to_24_inches():
    for out_of_range in (2.0, 0.5, 25.0, 36.0):
        with pytest.raises(PipeDiameterOutOfRangeError):
            lookup_table_row(out_of_range)


def test_bolt_pattern_grouping_matches_the_drawings_two_section_a_details():
    """Rows 1-2 share the small bolt pattern, rows 3-4 the large one --
    exactly the two "SECCION A" details on the drawing."""
    assert PIPE_SUPPORT_TABLE[0].bolt_pattern is BOLT_PATTERN_SMALL
    assert PIPE_SUPPORT_TABLE[1].bolt_pattern is BOLT_PATTERN_SMALL
    assert PIPE_SUPPORT_TABLE[2].bolt_pattern is BOLT_PATTERN_LARGE
    assert PIPE_SUPPORT_TABLE[3].bolt_pattern is BOLT_PATTERN_LARGE
    assert BOLT_PATTERN_SMALL.overall_height_mm == 130.0
    assert BOLT_PATTERN_SMALL.dim_1_mm == 60.0
    assert BOLT_PATTERN_SMALL.dim_2_mm == 70.0
    assert BOLT_PATTERN_SMALL.dim_3_mm == 45.0
    assert BOLT_PATTERN_LARGE.overall_height_mm == 200.0
    assert BOLT_PATTERN_LARGE.dim_1_mm == 100.0
    assert BOLT_PATTERN_LARGE.dim_2_mm == 100.0
    assert BOLT_PATTERN_LARGE.dim_3_mm == 50.0


def test_fixed_dimensions_match_the_drawing():
    assert CRADLE_WIDTH_MAX_MM == 1500.0
    assert COLUMN_HEIGHT_MAX_MM == 4500.0
    assert CAP_PLATE_THICKNESS_MM == 6.0


def test_parameters_reject_a_height_above_the_drawings_maximum():
    with pytest.raises(ValueError):
        PipeSupportParameters(nominal_pipe_diameter_in=4.0, column_height_mm=4500.1)


def test_parameters_reject_a_non_positive_height():
    with pytest.raises(ValueError):
        PipeSupportParameters(nominal_pipe_diameter_in=4.0, column_height_mm=0.0)


def test_parameters_accept_the_maximum_height_exactly():
    params = PipeSupportParameters(nominal_pipe_diameter_in=4.0, column_height_mm=4500.0)
    assert params.column_height_mm == 4500.0


def test_table_row_property_matches_lookup_table_row():
    params = PipeSupportParameters(nominal_pipe_diameter_in=10.0, column_height_mm=2000.0)
    assert params.table_row is lookup_table_row(10.0)
