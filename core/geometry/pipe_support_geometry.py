"""Pure geometry for a pedestal pipe support (no cadquery dependency here).

Builds a simplified, schematic 3D layout from core/models/pipe_support.py's
real table — base plate, column, cap plate, pipe saddle. This is explicitly
a FIRST-PASS visualization geometry, not a fabrication-accurate model: two
assumptions are not confirmed against any real catalog (see
PipeSupportGeometry.warnings, populated on every build):

  1. Column/base-plate cross-section: the drawing only gives a steel
     catalog designation code (e.g. "C12.5x8.19"), not the full profile
     (flange width, web/flange thickness, fillet radii). This module
     parses only the leading number of that code and assumes it is a
     nominal depth in CENTIMETERS (common convention for South American
     "canal U"/"ICHA C" catalogs) to get a single representative size in
     mm, then renders the whole profile as a square placeholder block of
     that size -- it is NOT the real channel/angle cross-section.
  2. Pipe outer diameter: approximated as nominal_pipe_diameter_in *
     25.4mm (i.e. NPS taken as if it were the exact OD) -- real pipe
     schedules have an OD larger than the nominal size for most ranges.
     No OD/schedule table has been supplied yet.

Both gaps are closed the same way every other external-data gap in this
project is closed: by adding the real source (a steel profile catalog, a
pipe OD/schedule table) once available, never by silently guessing a
number that could end up on a fabrication drawing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Tuple

from core.models.pipe_support import (
    BASE_PLATE_THICKNESS_MM,
    CAP_PLATE_THICKNESS_MM,
    LEVELING_MORTAR_MM,
    PipeSupportParameters,
    PipeSupportTableRow,
)

_PROFILE_LEADING_NUMBER_RE = re.compile(r"[A-Za-z]+(\d+(?:\.\d+)?)")

# ASSUMPTION (see module docstring, point 1): the leading number in a
# profile code is a nominal depth in centimeters.
_PROFILE_NOMINAL_UNIT_CM_TO_MM = 10.0

# ASSUMPTION (see module docstring, point 2): nominal pipe size treated as
# the pipe's outer diameter.
_INCHES_TO_MM = 25.4


def _parse_profile_nominal_mm(profile_code: str) -> float:
    match = _PROFILE_LEADING_NUMBER_RE.match(profile_code)
    if not match:
        raise ValueError(f"No se pudo interpretar el codigo de perfil '{profile_code}'.")
    return float(match.group(1)) * _PROFILE_NOMINAL_UNIT_CM_TO_MM


@dataclass(frozen=True)
class BasePlateGeometry:
    width_mm: float
    depth_mm: float
    thickness_mm: float


@dataclass(frozen=True)
class ColumnGeometry:
    height_mm: float
    nominal_cross_section_mm: float  # square placeholder side length
    profile_code: str


@dataclass(frozen=True)
class CapPlateGeometry:
    width_mm: float
    depth_mm: float
    thickness_mm: float


@dataclass(frozen=True)
class PipeSaddleGeometry:
    pipe_outer_diameter_mm: float
    length_mm: float  # along the pipe axis, taken as the cap width


@dataclass(frozen=True)
class PipeSupportGeometry:
    table_row: PipeSupportTableRow
    base_plate: BasePlateGeometry
    column: ColumnGeometry
    cap_plate: CapPlateGeometry
    saddle: PipeSaddleGeometry
    leveling_mortar_mm: float
    total_height_mm: float  # mortar + base plate + column + cap plate (saddle sits on the cap)
    warnings: Tuple[str, ...] = field(default_factory=tuple)


_GEOMETRY_WARNINGS = (
    "Perfil de columna/placa base representado como bloque CUADRADO placeholder, "
    "usando solo el numero nominal del codigo de catalogo (asumido en cm) -- NO es "
    "la seccion real del perfil (falta ancho de ala, espesor de alma/ala, radios). "
    "Pendiente: tabla real de perfiles de acero (ICHA/AISC) para reemplazar esto.",
    "Diametro exterior de cañeria aproximado como diametro nominal (NPS) x 25.4mm -- "
    "NO es el OD real de ninguna norma de schedule. Pendiente: tabla real OD/schedule.",
    "Ancho/profundidad de la placa base aproximado igual al ancho de tapa (C) de la "
    "tabla -- el plano no especifica una huella de placa base independiente.",
)


def build_pipe_support_geometry(params: PipeSupportParameters) -> PipeSupportGeometry:
    row = params.table_row
    column_nominal_mm = _parse_profile_nominal_mm(row.column_profile)

    base_plate = BasePlateGeometry(
        width_mm=row.cap_width_mm,
        depth_mm=row.cap_width_mm,
        thickness_mm=BASE_PLATE_THICKNESS_MM,
    )
    column = ColumnGeometry(
        height_mm=params.column_height_mm,
        nominal_cross_section_mm=column_nominal_mm,
        profile_code=row.column_profile,
    )
    cap_plate = CapPlateGeometry(
        width_mm=row.cap_width_mm,
        depth_mm=row.cap_width_mm,
        thickness_mm=CAP_PLATE_THICKNESS_MM,
    )
    saddle = PipeSaddleGeometry(
        pipe_outer_diameter_mm=params.nominal_pipe_diameter_in * _INCHES_TO_MM,
        length_mm=row.cap_width_mm,
    )
    total_height_mm = (
        LEVELING_MORTAR_MM + base_plate.thickness_mm + column.height_mm + cap_plate.thickness_mm
    )

    return PipeSupportGeometry(
        table_row=row,
        base_plate=base_plate,
        column=column,
        cap_plate=cap_plate,
        saddle=saddle,
        leveling_mortar_mm=LEVELING_MORTAR_MM,
        total_height_mm=total_height_mm,
        warnings=_GEOMETRY_WARNINGS,
    )
