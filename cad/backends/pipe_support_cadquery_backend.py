"""CadQuery (OpenCASCADE) solid backend for the pedestal pipe support.

Same guarded-import convention as cad/backends/cadquery_backend.py. The
solid built here is a SCHEMATIC placeholder (see
core/geometry/pipe_support_geometry.py docstring for exactly which
dimensions are assumed rather than sourced from a real steel/pipe
catalog) -- good enough for a first visual check and a STEP/STL file to
open elsewhere, not a fabrication-accurate model yet.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from cad.backends.base_backend import CadBackendUnavailableError
from core.geometry.pipe_support_geometry import PipeSupportGeometry

try:
    import cadquery as cq

    CADQUERY_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only when cadquery is absent
    cq = None
    CADQUERY_AVAILABLE = False


def _require_cadquery() -> None:
    if not CADQUERY_AVAILABLE:
        raise CadBackendUnavailableError(
            "cadquery no esta instalado en este entorno. Instala con: pip install cadquery"
        )


class CadQueryPipeSupportBackend:
    """build_solid() stacks, bottom to top: leveling mortar slab, base
    plate, column, cap plate, half-pipe saddle on top of the cap --
    centered on the vertical (Z) axis, base at Z=0."""

    def build_solid(self, geometry: PipeSupportGeometry) -> Any:
        _require_cadquery()

        z = 0.0
        mortar = (
            cq.Workplane("XY")
            .rect(geometry.base_plate.width_mm, geometry.base_plate.depth_mm)
            .extrude(geometry.leveling_mortar_mm)
        )
        z += geometry.leveling_mortar_mm

        base_plate = (
            cq.Workplane("XY", origin=(0, 0, z))
            .rect(geometry.base_plate.width_mm, geometry.base_plate.depth_mm)
            .extrude(geometry.base_plate.thickness_mm)
        )
        z += geometry.base_plate.thickness_mm

        side = geometry.column.nominal_cross_section_mm
        column = (
            cq.Workplane("XY", origin=(0, 0, z))
            .rect(side, side)
            .extrude(geometry.column.height_mm)
        )
        z += geometry.column.height_mm

        cap_plate = (
            cq.Workplane("XY", origin=(0, 0, z))
            .rect(geometry.cap_plate.width_mm, geometry.cap_plate.depth_mm)
            .extrude(geometry.cap_plate.thickness_mm)
        )
        z += geometry.cap_plate.thickness_mm

        radius = geometry.saddle.pipe_outer_diameter_mm / 2.0
        saddle = (
            cq.Workplane("XZ", origin=(0, -geometry.saddle.length_mm / 2.0, z))
            .circle(radius)
            .extrude(geometry.saddle.length_mm)
        )
        # Keep only the lower half (a cradle, not a full pipe) -- cut away
        # everything above the cap's top face (z).
        half_cutter = (
            cq.Workplane("XY", origin=(0, 0, z))
            .rect(geometry.saddle.pipe_outer_diameter_mm * 3, geometry.saddle.pipe_outer_diameter_mm * 3)
            .extrude(radius * 3)
        )
        saddle = saddle.cut(half_cutter)

        solid = mortar.union(base_plate).union(column).union(cap_plate).union(saddle)
        return solid

    def export_step(self, solid: Any, output_path: Path) -> Path:
        _require_cadquery()
        solid.val().exportStep(str(output_path))
        return output_path

    def export_stl(self, solid: Any, output_path: Path) -> Path:
        _require_cadquery()
        solid.val().exportStl(str(output_path))
        return output_path
