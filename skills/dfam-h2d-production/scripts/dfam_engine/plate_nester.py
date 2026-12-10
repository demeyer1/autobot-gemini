"""Quality-first high-density 2D polygon nester & toolpath tour optimizer for Bambu Lab H2D.

Enforces:
  - H2D Dual-Nozzle Shared Envelope: X in [25, 325] mm, Y in [0, 320] mm (300 x 320 mm)
  - H2D Single-Nozzle Right (T1): X in [25, 350] mm, Y in [0, 320] mm
  - Ejection fixture keepouts (SledWedge_Z20, AntennaWedgeTriangle, Z40 levers, stiffeners)
  - Prime-Tower cutout keepout + >= 4.5 mm rear PLA capture bridge
  - Unobstructed -Y front-door ejection corridor
  - Serpentine / nearest-neighbor print tour to minimize open-air travels and thermal gradients
"""

from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import trimesh
from shapely.affinity import rotate as shp_rotate, translate as shp_translate
from shapely.geometry import Polygon, box
from shapely.ops import unary_union


H2D_DUAL_BOUNDS = (25.0, 0.0, 325.0, 320.0)
H2D_T1_BOUNDS = (25.0, 0.0, 350.0, 320.0)

# Canonical full & half sled geometry constants (mm in H2D bed coords)
FULL_SLED_RECT = (38.8, 8.0, 311.2, 268.0)       # 272.4 x 260.0 mm
HALF_SLED_RECT = (57.0, 169.0, 293.0, 268.0)     # 236.0 x 99.0 mm
COUPON_MAX_RECT = (57.0, 120.0, 293.0, 268.0)

PRIME_TOWER_SIZE = (33.0, 33.0)
PRIME_TOWER_MARGIN = 4.5


@dataclass
class Placement:
    index: int
    cx: float
    cy: float
    rotation_z_deg: float
    bbox_min_x: float
    bbox_min_y: float
    bbox_max_x: float
    bbox_max_y: float


@dataclass
class NestingPlan:
    layout_mode: str  # "first_article_1x", "coupon", "half", "full", "direct_pei"
    count: int
    sled_bounds_mm: Optional[Tuple[float, float, float, float]]
    prime_tower_xy_mm: Optional[Tuple[float, float]]
    prime_tower_cutout_mm: Optional[Tuple[float, float, float, float]]
    part_gap_mm: float
    utilization_pct: float
    estimated_travel_tour_mm: float
    placements: List[Placement]
    keepouts_summary: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            **asdict(self),
            "placements": [asdict(p) for p in self.placements],
        }


def extract_xy_footprint(mesh: trimesh.Trimesh) -> Polygon:
    """Compute a conservative 2D XY silhouette polygon (centered at X=0, Y=0) from mesh vertices/tris."""
    verts = mesh.vertices[:, :2]
    cx = 0.5 * (verts[:, 0].min() + verts[:, 0].max())
    cy = 0.5 * (verts[:, 1].min() + verts[:, 1].max())
    centered = verts - np.array([cx, cy])
    # Slice at multiple Z heights + convex hull fallback to capture true concave/L silhouettes safely
    polys = []
    bmin_z, bmax_z = float(mesh.bounds[0][2]), float(mesh.bounds[1][2])
    for frac in (0.05, 0.20, 0.45, 0.70, 0.90):
        z = bmin_z + frac * max(bmax_z - bmin_z, 0.1)
        try:
            sec = mesh.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
            if sec is not None:
                planar, to_3d = sec.to_2D()
                for p in getattr(planar, "polygons_full", []):
                    ext = np.asarray(p.exterior.coords)
                    pts3 = np.column_stack([ext, np.zeros(len(ext)), np.ones(len(ext))])
                    wpts = (to_3d @ pts3.T).T[:, :2] - np.array([cx, cy])
                    if len(wpts) >= 3:
                        gp = Polygon(wpts).buffer(0)
                        if not gp.is_empty and gp.area > 1.0:
                            polys.append(gp)
        except Exception:
            continue
    if polys:
        u = unary_union(polys)
        if u.geom_type == "MultiPolygon":
            # Union with a tiny bridge or convex hull if disconnected islands
            return u.convex_hull.simplify(0.25, preserve_topology=True)
        return u.simplify(0.25, preserve_topology=True)
    # Fallback: convex hull of XY vertices
    from scipy.spatial import ConvexHull
    hull = ConvexHull(centered)
    return Polygon(centered[hull.vertices]).buffer(0)


def build_ejection_keepouts(layout_mode: str, sled_bounds: Optional[Tuple[float, float, float, float]]) -> Tuple[List[Polygon], Optional[Tuple[float, float]], Optional[Tuple[float, float, float, float]], List[str]]:
    """Build exact XY keepout zones for Prime Tower, SledWedge_Z20, gussets, and Z40 levers."""
    keepouts: List[Polygon] = []
    summary: List[str] = []
    if layout_mode == "first_article_1x":
        return keepouts, None, None, ["first_article_no_ejection"]

    if layout_mode == "direct_pei":
        # Reserve rear 28 mm for toolhead push approach + 40x35 mm purge tower if dual-material
        rear_strip = box(25.0, 292.0, 325.0, 320.0)
        keepouts.append(rear_strip)
        summary.append("rear_toolhead_push_staging(Y=292..320)")
        return keepouts, None, None, summary

    assert sled_bounds is not None
    sx0, sy0, sx1, sy1 = sled_bounds
    sled_cx = 0.5 * (sx0 + sx1)

    # Rear SledWedge_Z20: 123.24 mm wide centered on sled, Y=[sy1-3.1..sy1+6.3] + gussets to sy1-16
    wedge_box = box(sled_cx - 63.0, sy1 - 17.5, sled_cx + 63.0, sy1 + 8.0)
    keepouts.append(wedge_box)
    summary.append(f"SledWedge_Z20+gussets(X=[{sled_cx-63:.1f}..{sled_cx+63:.1f}], Y=[{sy1-17.5:.1f}..{sy1+8.0:.1f}])")

    # Prime Tower inside rear-left gap between SledLever_Rear (X<=66) and SledWedge (X>=113.4),
    # preserving >= 4.5 mm solid rear PLA capture strap at Y=[263.5..268.0].
    pt_w, pt_h = PRIME_TOWER_SIZE
    pt_x = sx0 + 36.0 if layout_mode == "full" else sx0 + 18.0
    # Cutout top must be <= sy1 - 4.5 mm -> tower max Y <= sy1 - 4.5 - PRIME_TOWER_MARGIN
    pt_y = sy1 - 4.5 - PRIME_TOWER_MARGIN - pt_h
    cutout = (
        round(pt_x - PRIME_TOWER_MARGIN, 2),
        round(pt_y - PRIME_TOWER_MARGIN, 2),
        round(pt_x + pt_w + PRIME_TOWER_MARGIN, 2),
        round(pt_y + pt_h + PRIME_TOWER_MARGIN, 2),
    )
    keepouts.append(box(*cutout))
    summary.append(f"PrimeTowerCutout(X=[{cutout[0]}..{cutout[2]}], Y=[{cutout[1]}..{cutout[3]}], rear_strap={sy1-cutout[3]:.1f}mm)")

    if layout_mode == "full":
        # 2x Front Z40 Levers + stiffeners (Y = 0..56 mm) + front tie-bar
        fl = box(64.0, 0.0, 84.0, 57.0)
        fr = box(264.0, 0.0, 284.0, 57.0)
        tie = box(50.0, 7.5, 300.0, 12.0)
        # 2x Rear Z40 Levers (Y = 224..268 mm)
        bl = box(48.0, 224.0, 68.0, 270.0)
        br = box(260.0, 224.0, 280.0, 270.0)
        keepouts.extend([fl, fr, tie, bl, br])
        summary.append("4x_Z40_Levers+stiffeners+front_tie_bar")

    return keepouts, (round(pt_x, 2), round(pt_y, 2)), cutout, summary


def _order_serpentine_tour(placements: List[Placement]) -> Tuple[List[Placement], float]:
    """Reorder placed parts into a row-serpentine tour to minimize long open-air travels."""
    if not placements:
        return [], 0.0
    # Quantize Y into 20 mm bands and alternate X direction
    ordered = sorted(placements, key=lambda p: (round(-p.cy / 20.0), p.cx))
    # Nearest-neighbor refinement
    remaining = list(ordered)
    tour = [remaining.pop(0)]
    total_dist = 0.0
    while remaining:
        last = tour[-1]
        best_i = min(range(len(remaining)), key=lambda i: math.hypot(remaining[i].cx - last.cx, remaining[i].cy - last.cy))
        nxt = remaining.pop(best_i)
        total_dist += math.hypot(nxt.cx - last.cx, nxt.cy - last.cy)
        tour.append(nxt)
    for idx, p in enumerate(tour):
        p.index = idx + 1
    return tour, round(total_dist, 1)


def nest_plate_high_density(
    mesh: trimesh.Trimesh,
    layout_mode: str = "auto",
    part_gap_mm: float = 5.0,
    allow_rotations_deg: Optional[List[float]] = None,
    max_parts: Optional[int] = None,
    dual_nozzle: bool = True,
) -> NestingPlan:
    """Pack parts at high density inside H2D printable & ejection bounds while prioritizing print quality."""
    fp = extract_xy_footprint(mesh)
    bmin_x, bmin_y, bmax_x, bmax_y = fp.bounds
    part_w = bmax_x - bmin_x
    part_d = bmax_y - bmin_y
    part_h = float(mesh.bounds[1][2] - mesh.bounds[0][2])

    if layout_mode == "first_article_1x":
        poly = shp_translate(fp, xoff=175.0, yoff=160.0)
        bx0, by0, bx1, by1 = poly.bounds
        return NestingPlan(
            layout_mode="first_article_1x",
            count=1,
            sled_bounds_mm=None,
            prime_tower_xy_mm=None,
            prime_tower_cutout_mm=None,
            part_gap_mm=part_gap_mm,
            utilization_pct=round(100.0 * poly.area / (300.0 * 320.0), 2),
            estimated_travel_tour_mm=0.0,
            placements=[Placement(1, 175.0, 160.0, 0.0, round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2))],
            keepouts_summary=["first_article_1x_center(175,160)"],
        )

    if layout_mode == "auto":
        if part_h > 25.0 and max(part_w, part_d) < 55.0:
            layout_mode = "half"
        else:
            layout_mode = "full"

    if layout_mode == "full":
        sled_bounds = FULL_SLED_RECT
        work_rect = (FULL_SLED_RECT[0] + 4.0, FULL_SLED_RECT[1] + 5.0, FULL_SLED_RECT[2] - 4.0, FULL_SLED_RECT[3] - 4.0)
    elif layout_mode == "half":
        sled_bounds = HALF_SLED_RECT
        work_rect = (HALF_SLED_RECT[0] + 4.0, HALF_SLED_RECT[1] + 4.0, HALF_SLED_RECT[2] - 4.0, HALF_SLED_RECT[3] - 4.0)
    elif layout_mode == "coupon":
        w_need = max(128.0, min(256.0, part_w * 2.4 + 75.0))
        x0 = round(175.0 - w_need / 2.0, 1)
        x1 = round(175.0 + w_need / 2.0, 1)
        y1 = 268.0
        y0 = round(max(80.0, y1 - max(90.0, part_d + 60.0)), 1)
        sled_bounds = (x0, y0, x1, y1)
        work_rect = (x0 + 4.0, y0 + 4.0, x1 - 4.0, y1 - 4.0)
        if max_parts is None:
            max_parts = 2
    elif layout_mode == "direct_pei":
        sled_bounds = None
        bounds = H2D_DUAL_BOUNDS if dual_nozzle else H2D_T1_BOUNDS
        work_rect = (bounds[0] + 0.5, bounds[1] + 6.0, bounds[2] - 0.5, 288.0)
    else:
        raise ValueError(f"Unsupported layout_mode: {layout_mode}")

    keepouts, pt_xy, cutout, summary = build_ejection_keepouts(layout_mode, sled_bounds)
    keepout_union = unary_union(keepouts) if keepouts else None
    work_box = box(*work_rect)

    rotations = allow_rotations_deg or [0.0, 180.0, 90.0, -90.0]
    best_placements: List[Placement] = []

    # Try multiple rotation strategies (uniform and alternating 0/180 interlocking)
    strategies = [[r] for r in rotations] + [[0.0, 180.0], [90.0, -90.0]]
    half_gap = max(part_gap_mm * 0.5, 2.0)

    for strat in strategies:
        placed_polys: List[Polygon] = []
        placements: List[Placement] = []
        # Step size tuned for packing speed vs density
        step_x = max(2.5, min(part_w, part_d) * 0.18)
        step_y = max(2.5, min(part_w, part_d) * 0.18)

        # Precompute rotated polygons and buffered collision shapes
        rot_shapes = {}
        for rdeg in set(strat):
            rp = shp_rotate(fp, rdeg, origin=(0.0, 0.0))
            rot_shapes[rdeg] = (rp, rp.buffer(half_gap, join_style=2))

        # Include exact plate center so wide/tight single parts hit cleanly without grid quantization misses
        mid_x = 0.5 * (work_rect[0] + work_rect[2])
        mid_y = 0.5 * (work_rect[1] + work_rect[3])
        y_vals = sorted(set(list(np.arange(work_rect[1] + 2.0, work_rect[3] - 2.0, step_y)) + [mid_y]))
        x_vals = sorted(set(list(np.arange(work_rect[0] + 2.0, work_rect[2] - 2.0, step_x)) + [mid_x]))

        row_idx = 0
        for cy in y_vals:
            row_idx += 1
            for cx in x_vals:
                if max_parts is not None and len(placements) >= max_parts:
                    break
                rdeg = strat[(len(placements)) % len(strat)]
                rp, rbuf = rot_shapes[rdeg]
                cand_real = shp_translate(rp, xoff=float(cx), yoff=float(cy))
                if not work_box.contains(cand_real):
                    continue
                cand_buf = shp_translate(rbuf, xoff=float(cx), yoff=float(cy))
                if keepout_union is not None and cand_buf.intersects(keepout_union):
                    continue
                if any(cand_buf.intersects(pp) for pp in placed_polys):
                    continue
                bx0, by0, bx1, by1 = cand_real.bounds
                placed_polys.append(cand_buf)
                placements.append(
                    Placement(
                        index=len(placements) + 1,
                        cx=round(float(cx), 2),
                        cy=round(float(cy), 2),
                        rotation_z_deg=float(rdeg),
                        bbox_min_x=round(float(bx0), 2),
                        bbox_min_y=round(float(by0), 2),
                        bbox_max_x=round(float(bx1), 2),
                        bbox_max_y=round(float(by1), 2),
                    )
                )
            if max_parts is not None and len(placements) >= max_parts:
                break

        if len(placements) > len(best_placements):
            best_placements = placements

    ordered_placements, tour_mm = _order_serpentine_tour(best_placements)
    if not ordered_placements and layout_mode in ("full", "half", "coupon"):
        # Wide-part automatic fallback: direct PEI push without sled border encroachment
        # Keep dual_nozzle=True (centered X=175, [25..325]) so left & right nozzles both reach the full part width
        return nest_plate_high_density(
            mesh,
            layout_mode="direct_pei",
            part_gap_mm=part_gap_mm,
            allow_rotations_deg=allow_rotations_deg,
            max_parts=max_parts,
            dual_nozzle=True,
        )
    total_area = sum(fp.area for _ in ordered_placements)
    avail_area = (work_rect[2] - work_rect[0]) * (work_rect[3] - work_rect[1])

    return NestingPlan(
        layout_mode=layout_mode,
        count=len(ordered_placements),
        sled_bounds_mm=sled_bounds,
        prime_tower_xy_mm=pt_xy,
        prime_tower_cutout_mm=cutout,
        part_gap_mm=part_gap_mm,
        utilization_pct=round(100.0 * total_area / max(avail_area, 1.0), 2),
        estimated_travel_tour_mm=tour_mm,
        placements=ordered_placements,
        keepouts_summary=summary,
    )
