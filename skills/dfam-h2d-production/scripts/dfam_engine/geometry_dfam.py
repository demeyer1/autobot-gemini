"""3D Mesh DfAM Analyzer: SO(3) orientation scoring, bore/slot detection, overhangs, and narrow crests."""

from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import trimesh
from scipy.spatial.transform import Rotation


@dataclass
class BoreFeature:
    id: str
    axis: str  # "X", "Y", "Z"
    center_mm: List[float]
    radius_mm: float
    length_mm: float
    min_pt: List[float]
    max_pt: List[float]


@dataclass
class OrientationCandidate:
    name: str
    euler_deg: List[float]  # extrinsic XYZ deg
    bounds_mm: List[float]  # [dx, dy, dz]
    bed_contact_area_mm2: float
    overhang_area_gt45_mm2: float
    overhang_area_gt60_mm2: float
    flat_ceiling_area_mm2: float
    aspect_ratio_h_over_wmin: float
    z_bores_count: int
    xy_bores_count: int
    score: float
    rationale: str


@dataclass
class MeshDfamReport:
    source_path: str
    watertight: bool
    volume_mm3: float
    surface_area_mm2: float
    triangle_count: int
    original_bounds_mm: List[float]
    recommended_orientation: OrientationCandidate
    candidates: List[OrientationCandidate]
    detected_bores: List[BoreFeature]
    has_narrow_curved_crests: bool
    has_critical_overhangs: bool
    has_internal_cavities: bool
    min_wall_thickness_est_mm: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def load_mesh_mm(path: str) -> trimesh.Trimesh:
    """Load an STL or 3MF into a single merged Trimesh in millimeter coordinates."""
    loaded = trimesh.load(path, force=None)
    if isinstance(loaded, trimesh.Scene):
        meshes = []
        for g in loaded.dump():
            if isinstance(g, trimesh.Trimesh) and len(g.faces) > 0:
                meshes.append(g)
        if not meshes:
            raise ValueError(f"No triangle geometry found in {path}")
        mesh = trimesh.util.concatenate(meshes)
    elif isinstance(loaded, trimesh.Trimesh):
        mesh = loaded
    else:
        raise ValueError(f"Unsupported geometry object in {path}: {type(loaded)}")
    mesh.merge_vertices()
    return mesh


def detect_cylindrical_bores(mesh: trimesh.Trimesh) -> List[BoreFeature]:
    """Detect cylindrical bore / hole features aligned with X, Y, or Z via normal clustering + circle slicing."""
    bores: List[BoreFeature] = []
    # Slice along Z, X, Y to find closed interior contours (holes)
    axes = [("Z", 2), ("X", 0), ("Y", 1)]
    bmin, bmax = mesh.bounds
    seen_centers: List[Tuple[str, np.ndarray, float]] = []

    for ax_name, ax_idx in axes:
        span = float(bmax[ax_idx] - bmin[ax_idx])
        if span < 2.0:
            continue
        # Sample 12 interior planes
        plane_norm = np.zeros(3)
        plane_norm[ax_idx] = 1.0
        vals = np.linspace(bmin[ax_idx] + 0.08 * span, bmax[ax_idx] - 0.08 * span, 12)
        for v in vals:
            origin = np.zeros(3)
            origin[ax_idx] = v
            try:
                sec = mesh.section(plane_origin=origin, plane_normal=plane_norm)
                if sec is None:
                    continue
                planar, to_3d = sec.to_2D()
            except Exception:
                continue
            # Interior holes have negative signed area or sit inside another polygon
            polys = getattr(planar, "polygons_full", [])
            for poly in polys:
                for interior in poly.interiors:
                    coords = np.asarray(interior.coords)
                    if len(coords) < 8:
                        continue
                    minx, miny, maxx, maxy = interior.bounds
                    w, h = maxx - minx, maxy - miny
                    if w < 1.2 or h < 1.2 or max(w, h) > 25.0:
                        continue
                    # Roughly circular/slot hole
                    cx2, cy2 = 0.5 * (minx + maxx), 0.5 * (miny + maxy)
                    p3 = (to_3d @ np.array([cx2, cy2, 0.0, 1.0]))[:3]
                    rad = 0.25 * (w + h)
                    # Deduplicate against existing bores on same axis
                    dup = False
                    for sax, sc, sr in seen_centers:
                        if sax == ax_name:
                            dist_perp = float(np.linalg.norm(np.delete(p3 - sc, ax_idx)))
                            if dist_perp < max(1.5, 0.8 * sr):
                                dup = True
                                break
                    if not dup:
                        seen_centers.append((ax_name, p3.copy(), rad))
                        lo = p3.copy()
                        hi = p3.copy()
                        lo[ax_idx] = float(bmin[ax_idx])
                        hi[ax_idx] = float(bmax[ax_idx])
                        bores.append(
                            BoreFeature(
                                id=f"BORE_{ax_name}_{len(bores)+1:02d}",
                                axis=ax_name,
                                center_mm=[round(float(x), 2) for x in p3],
                                radius_mm=round(float(rad), 2),
                                length_mm=round(span, 2),
                                min_pt=[round(float(x), 2) for x in lo],
                                max_pt=[round(float(x), 2) for x in hi],
                            )
                        )
    return bores


def estimate_narrow_crests(mesh: trimesh.Trimesh) -> bool:
    """Detect whether the top-facing geometry contains narrow ridges/arcs (<= 4.0 mm wide)."""
    bmin, bmax = mesh.bounds
    z_span = float(bmax[2] - bmin[2])
    if z_span < 1.0:
        return False
    # Check slice near 92% height and 50% height
    for frac in (0.90, 0.65):
        z = float(bmin[2] + frac * z_span)
        try:
            sec = mesh.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
            if sec is None:
                continue
            planar, _ = sec.to_2D()
            for poly in getattr(planar, "polygons_full", []):
                if poly.area <= 0:
                    continue
                # Hydraulic width estimate ~ 2 * Area / Perimeter
                w_est = 2.0 * poly.area / max(poly.length, 1e-6)
                if 0.6 <= w_est <= 3.8:
                    return True
        except Exception:
            continue
    return False


def _evaluate_pose(mesh: trimesh.Trimesh, name: str, euler_deg: List[float], bores: List[BoreFeature]) -> OrientationCandidate:
    rot = Rotation.from_euler("xyz", euler_deg, degrees=True)
    verts = rot.apply(mesh.vertices)
    verts[:, 2] -= verts[:, 2].min()
    norms = rot.apply(mesh.face_normals)
    areas = mesh.area_faces

    bmin = verts.min(axis=0)
    bmax = verts.max(axis=0)
    dims = (bmax - bmin).tolist()

    # Bed contact: downward faces within 0.35 mm of z=0
    tri_z_max = verts[mesh.faces][:, :, 2].max(axis=1)
    on_bed_mask = (tri_z_max <= 0.35) & (norms[:, 2] < -0.92)
    bed_area = float(areas[on_bed_mask].sum())

    # Overhangs: excluding bed faces, downward normals nz < -cos(45 deg) = -0.707
    above_bed = tri_z_max > 0.35
    ov45_mask = above_bed & (norms[:, 2] < -0.7071)
    ov60_mask = above_bed & (norms[:, 2] < -0.8660)
    flat_ceil_mask = above_bed & (norms[:, 2] < -0.985)

    ov45_area = float(areas[ov45_mask].sum())
    ov60_area = float(areas[ov60_mask].sum())
    flat_ceil_area = float(areas[flat_ceil_mask].sum())

    w_min = max(min(dims[0], dims[1]), 1.0)
    aspect = float(dims[2] / w_min)

    # Transform bores to see how many align vertically (Z) vs horizontally (X/Y)
    z_bores = 0
    xy_bores = 0
    for b in bores:
        v = np.zeros(3)
        v[{"X": 0, "Y": 1, "Z": 2}[b.axis]] = 1.0
        rv = np.abs(rot.apply(v))
        if rv[2] > 0.85:
            z_bores += 1
        else:
            xy_bores += 1

    # DfAM composite score (higher is better):
    # - Reward broad bed contact (stability + thermal anchor)
    # - Heavily penalize overhangs >45 deg and flat ceilings
    # - Penalize extreme slenderness (aspect > 3.5)
    # - Slightly prefer vertical Z bores (circularity + zero sag)
    total_area = max(float(areas.sum()), 1.0)
    bed_bonus = min(bed_area / max(dims[0] * dims[1], 1.0), 1.0) * 35.0
    if bed_area < 20.0:
        bed_bonus -= 40.0  # tiny point contact is unstable
    ov_pen = (ov45_area / total_area) * 80.0 + (flat_ceil_area / total_area) * 60.0
    aspect_pen = max(0.0, aspect - 2.5) * 10.0
    bore_bonus = z_bores * 2.5 - xy_bores * 0.5
    score = round(100.0 + bed_bonus - ov_pen - aspect_pen + bore_bonus, 2)

    rationale_parts = [
        f"bed={bed_area:.0f}mm2",
        f"ov45={ov45_area:.0f}mm2",
        f"ceil={flat_ceil_area:.0f}mm2",
        f"H/W={aspect:.2f}",
    ]
    return OrientationCandidate(
        name=name,
        euler_deg=[float(x) for x in euler_deg],
        bounds_mm=[round(float(d), 2) for d in dims],
        bed_contact_area_mm2=round(bed_area, 2),
        overhang_area_gt45_mm2=round(ov45_area, 2),
        overhang_area_gt60_mm2=round(ov60_area, 2),
        flat_ceiling_area_mm2=round(flat_ceil_area, 2),
        aspect_ratio_h_over_wmin=round(aspect, 2),
        z_bores_count=z_bores,
        xy_bores_count=xy_bores,
        score=score,
        rationale=", ".join(rationale_parts),
    )


def analyze_part_geometry(path: str, preserve_supplied_pose: bool = False) -> MeshDfamReport:
    """Run full 3D DfAM inspection & orientation optimization on an STL or 3MF part."""
    mesh = load_mesh_mm(path)
    bores = detect_cylindrical_bores(mesh)
    narrow_crests = estimate_narrow_crests(mesh)

    # 6 canonical axis-aligned poses + supplied pose
    candidate_poses = [
        ("supplied_upright", [0.0, 0.0, 0.0]),
        ("flip_upside_down_X180", [180.0, 0.0, 0.0]),
        ("tilt_X90", [90.0, 0.0, 0.0]),
        ("tilt_X-90", [-90.0, 0.0, 0.0]),
        ("tilt_Y90", [0.0, 90.0, 0.0]),
        ("tilt_Y-90", [0.0, -90.0, 0.0]),
    ]
    evals = [_evaluate_pose(mesh, nm, eul, bores) for nm, eul in candidate_poses]
    if preserve_supplied_pose:
        best = evals[0]
    else:
        best = max(evals, key=lambda c: c.score)

    # Estimate minimum wall thickness via cross-section area/perimeter heuristic
    bmin, bmax = mesh.bounds
    dims = (bmax - bmin).tolist()
    min_wall_est = 1.6
    try:
        z_mid = float(0.5 * (bmin[2] + bmax[2]))
        sec = mesh.section(plane_origin=[0, 0, z_mid], plane_normal=[0, 0, 1])
        if sec is not None:
            planar, _ = sec.to_2D()
            widths = [2.0 * p.area / max(p.length, 1e-6) for p in getattr(planar, "polygons_full", []) if p.area > 0.5]
            if widths:
                min_wall_est = round(float(min(widths)), 2)
    except Exception:
        pass

    return MeshDfamReport(
        source_path=path,
        watertight=bool(mesh.is_watertight),
        volume_mm3=round(float(abs(mesh.volume)) if mesh.is_watertight else 0.0, 2),
        surface_area_mm2=round(float(mesh.area), 2),
        triangle_count=int(len(mesh.faces)),
        original_bounds_mm=[round(float(d), 2) for d in dims],
        recommended_orientation=best,
        candidates=sorted(evals, key=lambda c: c.score, reverse=True),
        detected_bores=bores,
        has_narrow_curved_crests=narrow_crests,
        has_critical_overhangs=bool(best.overhang_area_gt45_mm2 > 25.0 or best.flat_ceiling_area_mm2 > 15.0),
        has_internal_cavities=bool(len(bores) > 0),
        min_wall_thickness_est_mm=min_wall_est,
    )
