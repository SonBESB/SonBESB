"""Parametric model for a pedestal-type horizontal pipe support.

Source: real fabrication standard drawing supplied by the user —
AMEC International (Chile) S.A., "Proyecto Hipogeno", Compania Minera
Carmen de Andacollo, "ESTANDAR DE SOPORTES - TIPO PEDESTAL P/CAÑ.
HORIZONTAL, HASTA 24"", Plano STD No. 86, Hoja 1/1, Rev. 1.

Every numeric value below is transcribed verbatim from that drawing — no
dimension is guessed. Two things are NOT on the drawing and are therefore
explicitly left unmodeled (see PipeSupportParameters docstring and
cad/backends/pipe_support_cadquery_backend.py):

  1. The full cross-section of the referenced steel profiles (C12.5x8.19,
     L8x5.96, IC20x40.7, IC30x53.2, C20x20.3, etc.) — the drawing only
     gives the designation code, not flange width/thickness/fillet radii.
     Those codes follow a local steel-catalog convention (nominal size x
     linear weight in kg/m), but no such catalog has been supplied yet.
  2. Column height — the drawing gives "4500 (MAXIMO)" as an upper bound,
     not a fixed value; the real height is site-specific.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

COMPONENT_TYPE_PEDESTAL_PIPE_SUPPORT = "PEDESTAL_PIPE_SUPPORT"

SOURCE_DRAWING = (
    'AMEC International (Chile) S.A. -- "Proyecto Hipogeno", Compania Minera '
    'Carmen de Andacollo -- "ESTANDAR DE SOPORTES - TIPO PEDESTAL P/CAÑERIA '
    'HORIZONTAL, HASTA 24\"" -- Plano STD No. 86, Hoja 1/1, Rev. 1.'
)

# Fixed values, independent of pipe diameter range (verbatim from the drawing).
CRADLE_WIDTH_MAX_MM = 1500.0
COLUMN_HEIGHT_MAX_MM = 4500.0
LEVELING_MORTAR_MM = 25.0
CAP_PLATE_THICKNESS_MM = 6.0  # "PL.6"
BASE_PLATE_THICKNESS_MM = 10.0  # "PL. 10mm"
MATERIAL_STANDARD = "ASTM A36"
FINISH_STANDARD = "Pintura antioxido o galvanizado"


@dataclass(frozen=True)
class BoltPatternDetail:
    """One of the two "SECCION A" bolt-pattern details on the drawing,
    shared across the pipe-diameter ranges it lists."""

    applies_to_label: str  # e.g. 'P/CAÑ. Ø3" @ 10"' (verbatim label on the drawing)
    overall_height_mm: float
    dim_1_mm: float
    dim_2_mm: float
    dim_3_mm: float


# The two bolt-pattern details shown on the drawing, keyed by which table
# rows they apply to (see PIPE_SUPPORT_TABLE below).
BOLT_PATTERN_SMALL = BoltPatternDetail(
    applies_to_label='P/CAÑ. Ø3" @ 10"',
    overall_height_mm=130.0,
    dim_1_mm=60.0,
    dim_2_mm=70.0,
    dim_3_mm=45.0,
)
BOLT_PATTERN_LARGE = BoltPatternDetail(
    applies_to_label='P/CAÑ. Ø12" @ 24"',
    overall_height_mm=200.0,
    dim_1_mm=100.0,
    dim_2_mm=100.0,
    dim_3_mm=50.0,
)


@dataclass(frozen=True)
class PipeSupportTableRow:
    """One row of the drawing's parametric table, verbatim.

    column_profile / base_plate_profile are the LOCAL STEEL CATALOG
    designation codes as printed on the drawing (e.g. "C12.5x8.19") --
    NOT a full cross-section (see module docstring, point 1). They are
    kept as opaque strings on purpose: this project never invents the
    flange/web dimensions a code like that implies.
    """

    pipe_range_label: str  # e.g. '3" @ 4"' (verbatim)
    pipe_range_min_in: float
    pipe_range_max_in: float
    column_profile: str  # "A" column in the drawing
    base_plate_profile: str  # "B" column in the drawing
    cap_width_mm: float  # "C" column in the drawing
    bolt_hole_diameter_mm: float  # "D -> Ø PERF."
    bolt_diameter_label: str  # "D -> Ø PERNO" (kept as the printed fraction label)
    bolt_pattern: BoltPatternDetail


PIPE_SUPPORT_TABLE: Tuple[PipeSupportTableRow, ...] = (
    PipeSupportTableRow(
        pipe_range_label='3" @ 4"',
        pipe_range_min_in=3.0,
        pipe_range_max_in=4.0,
        column_profile="C12.5x8.19",
        base_plate_profile="L8x5.96",
        cap_width_mm=300.0,
        bolt_hole_diameter_mm=18.0,
        bolt_diameter_label='5/8"',
        bolt_pattern=BOLT_PATTERN_SMALL,
    ),
    PipeSupportTableRow(
        pipe_range_label='6" @ 10"',
        pipe_range_min_in=6.0,
        pipe_range_max_in=10.0,
        column_profile="C15x7.53",
        base_plate_profile="L10x7.53",
        cap_width_mm=350.0,
        bolt_hole_diameter_mm=22.0,
        bolt_diameter_label='3/4"',
        bolt_pattern=BOLT_PATTERN_SMALL,
    ),
    PipeSupportTableRow(
        pipe_range_label='12" @ 16"',
        pipe_range_min_in=12.0,
        pipe_range_max_in=16.0,
        column_profile="IC20x40.7",
        base_plate_profile="C20x20.3",
        cap_width_mm=400.0,
        bolt_hole_diameter_mm=24.0,
        bolt_diameter_label='7/8"',
        bolt_pattern=BOLT_PATTERN_LARGE,
    ),
    PipeSupportTableRow(
        pipe_range_label='18" @ 24"',
        pipe_range_min_in=18.0,
        pipe_range_max_in=24.0,
        column_profile="IC30x53.2",
        base_plate_profile="C20x20.3",
        cap_width_mm=500.0,
        bolt_hole_diameter_mm=30.0,
        bolt_diameter_label='1"',
        bolt_pattern=BOLT_PATTERN_LARGE,
    ),
)


class PipeDiameterOutOfRangeError(Exception):
    """Raised when a nominal pipe diameter falls outside every row of
    PIPE_SUPPORT_TABLE (the drawing covers 3" through 24" only)."""


def lookup_table_row(nominal_pipe_diameter_in: float) -> PipeSupportTableRow:
    """Selects the table row whose range contains the given diameter.
    Never interpolates or extrapolates — only the four rows printed on
    the drawing are valid inputs."""
    for row in PIPE_SUPPORT_TABLE:
        if row.pipe_range_min_in <= nominal_pipe_diameter_in <= row.pipe_range_max_in:
            return row
    raise PipeDiameterOutOfRangeError(
        f"{nominal_pipe_diameter_in}\" esta fuera del rango cubierto por {SOURCE_DRAWING} "
        f"(3\" a 24\")."
    )


@dataclass(frozen=True)
class PipeSupportParameters:
    """Complete parametric definition of one pedestal pipe support instance.

    nominal_pipe_diameter_in selects the table row (column_profile,
    base_plate_profile, cap_width_mm, bolt_hole_diameter_mm,
    bolt_diameter_label, bolt_pattern) -- those are never user-editable
    independently of the diameter, since the drawing ties them together.

    column_height_mm is the one genuinely site-specific input: the
    drawing only bounds it ("4500 MAXIMO"), it does not fix it.
    """

    component_type: str = COMPONENT_TYPE_PEDESTAL_PIPE_SUPPORT
    nominal_pipe_diameter_in: float = 4.0
    column_height_mm: float = COLUMN_HEIGHT_MAX_MM
    notes: Optional[str] = None

    def __post_init__(self) -> None:
        if not (0.0 < self.column_height_mm <= COLUMN_HEIGHT_MAX_MM):
            raise ValueError(
                f"column_height_mm debe estar en (0, {COLUMN_HEIGHT_MAX_MM}] mm "
                f"('4500 (MAXIMO)' en {SOURCE_DRAWING}); recibido {self.column_height_mm}."
            )

    @property
    def table_row(self) -> PipeSupportTableRow:
        return lookup_table_row(self.nominal_pipe_diameter_in)
