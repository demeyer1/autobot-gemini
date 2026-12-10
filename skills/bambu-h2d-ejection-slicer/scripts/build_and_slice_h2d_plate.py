#!/usr/bin/env python3
"""
Generalized Single-Part -> High-Density Bambu Lab H2D Ejection Plate Builder & Slicer.

Zero external Python dependencies (pure Python 3 stdlib).
Transforms any single .stl or .3mf part into a multi-up Bambu Lab H2D production .3mf assembly:
  - 0.40 mm monolithic PLA release sled (Z = 0.00..0.40 mm)
  - Prime Tower negative_part cutout window with >= 4.2 mm rear PLA capture bridge
  - Optional 0.20 mm BVOH zero-touch separation pads (Z = 0.40..0.60 mm) elevating parts to Z = 0.60 mm
  - Automatic overhang detection -> 0 mm Z-gap rectilinear_interlaced BVOH (or PLA) supports
  - Scaled canonical H2D ejection hardware (SledWedge_Z20 + gussets + optional Front/Rear Z40 pry levers)
  - Explicit H2D dual-nozzle routing (Left [0] AMS vs Right [1] External/High-Temp) + +25.0 mm T1 active-tool kinematics
  - Complete 7-stage automated ejection G-code (Nozzle Wipe -> Optional Carbon Scrub -> Door Open ->
    M190 Hysteresis Cool-Down -> Crowbar Lever Peels -> Progressive Wedge Wavefront Peel & Push ->
    6-Lane Sweeps -> 3-Stroke Door Close -> Continuous-Loop External Spool Retention)
"""

import argparse
import datetime
import glob
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile

NS_CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
NS_PROD = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
NS_BBL = "http://schemas.bambulab.com/package/2021"

SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRIMITIVES_DIR = os.path.join(SKILL_ROOT, "resources", "primitives")
DEFAULT_BAMBU_APP = "/Applications/BambuStudio.app"

MATERIAL_CATALOG = {
    "PLA": {
        "filament_type": "PLA",
        "filament_id": "GFA00",
        "color": "#C12E1F",
        "profile_candidates": ["Bambu PLA Basic @BBL H2D {noz} nozzle", "Bambu PLA Basic @BBL H2D"],
        "nozzle_temp": 220,
        "nozzle_temp_initial": 220,
        "bed_temp_initial": 50,
        "bed_temp": 45,
        "max_volumetric_speed": 25.0,
        "fan_min": 60,
        "fan_max": 80,
        "ams_compatible": True,
        "needs_carbon_scrub": False,
        "prefer_bvoh": False,
    },
    "TPU-95A": {
        "filament_type": "TPU",
        "filament_id": "GFU99",
        "color": "#111827",
        "profile_candidates": ["Bambu TPU 95A HF @BBL H2D {noz} nozzle", "Bambu TPU 95A HF @BBL H2D", "Generic TPU @BBL H2D"],
        "nozzle_temp": 220,
        "nozzle_temp_initial": 220,
        "bed_temp_initial": 35,
        "bed_temp": 35,
        "max_volumetric_speed": 8.0,
        "fan_min": 100,
        "fan_max": 100,
        "ams_compatible": False,
        "needs_carbon_scrub": False,
        "prefer_bvoh": True,
    },
    "TPU-90A": {
        "filament_type": "TPU",
        "filament_id": "GFU99",
        "color": "#111827",
        "profile_candidates": ["Bambu TPU 90A @BBL H2D {noz} nozzle", "Bambu TPU 95A HF @BBL H2D", "Generic TPU @BBL H2D"],
        "nozzle_temp": 225,
        "nozzle_temp_initial": 225,
        "bed_temp_initial": 35,
        "bed_temp": 35,
        "max_volumetric_speed": 2.8,
        "fan_min": 100,
        "fan_max": 100,
        "ams_compatible": False,
        "needs_carbon_scrub": False,
        "prefer_bvoh": True,
    },
    "PET-GF": {
        "filament_type": "PETG-CF",
        "filament_id": "GFG98",
        "color": "#15803D",
        "profile_candidates": ["Generic PETG-CF @BBL H2D {noz} nozzle", "Generic PETG-CF @BBL H2D", "Bambu PET-CF @BBL H2D"],
        "nozzle_temp": 300,
        "nozzle_temp_initial": 300,
        "bed_temp_initial": 55,
        "bed_temp": 45,
        "max_volumetric_speed": 16.0,
        "fan_min": 5,
        "fan_max": 20,
        "fan_cooling_layer_time": 30,
        "reduce_fan_stop_start_freq": 0,
        "min_layer_height_ratio": 0.40,
        "fiber_filled": True,
        "ams_compatible": False,
        "needs_carbon_scrub": True,
        "prefer_bvoh": False,
    },
    "PETG-CF": {
        "filament_type": "PETG-CF",
        "filament_id": "GFG98",
        "color": "#1E293B",
        "profile_candidates": ["Bambu PETG-CF @BBL H2D {noz} nozzle", "Generic PETG-CF @BBL H2D"],
        "nozzle_temp": 265,
        "nozzle_temp_initial": 265,
        "bed_temp_initial": 55,
        "bed_temp": 45,
        "max_volumetric_speed": 14.0,
        "fan_min": 20,
        "fan_max": 40,
        "ams_compatible": True,
        "needs_carbon_scrub": False,
        "prefer_bvoh": False,
    },
    "PETG": {
        "filament_type": "PETG",
        "filament_id": "GFG99",
        "color": "#2563EB",
        "profile_candidates": ["Bambu PETG HF @BBL H2D {noz} nozzle", "Bambu PETG Basic @BBL H2D {noz} nozzle", "PolyLite PETG @BBL H2D"],
        "nozzle_temp": 245,
        "nozzle_temp_initial": 245,
        "bed_temp_initial": 55,
        "bed_temp": 45,
        "max_volumetric_speed": 16.0,
        "fan_min": 30,
        "fan_max": 60,
        "ams_compatible": True,
        "needs_carbon_scrub": False,
        "prefer_bvoh": True,
    },
    "ASA": {
        "filament_type": "ASA",
        "filament_id": "GFB98",
        "color": "#334155",
        "profile_candidates": ["Bambu ASA @BBL H2D {noz} nozzle", "Generic ASA @BBL H2D"],
        "nozzle_temp": 260,
        "nozzle_temp_initial": 260,
        "bed_temp_initial": 55,
        "bed_temp": 50,
        "max_volumetric_speed": 16.0,
        "fan_min": 10,
        "fan_max": 30,
        "ams_compatible": True,
        "needs_carbon_scrub": True,
        "prefer_bvoh": False,
    },
    "PA-CF": {
        "filament_type": "PA-CF",
        "filament_id": "GFN98",
        "color": "#0F172A",
        "profile_candidates": ["Bambu PAHT-CF @BBL H2D {noz} nozzle", "Bambu PAHT-CF @BBL H2D", "Generic PA-CF @BBL H2D"],
        "nozzle_temp": 290,
        "nozzle_temp_initial": 290,
        "bed_temp_initial": 55,
        "bed_temp": 45,
        "max_volumetric_speed": 12.0,
        "fan_min": 10,
        "fan_max": 25,
        "ams_compatible": False,
        "needs_carbon_scrub": True,
        "prefer_bvoh": True,
    },
    "BVOH": {
        "filament_type": "BVOH",
        "filament_id": "GFS97",
        "color": "#FACC15",
        "profile_candidates": ["Generic BVOH @BBL H2D {noz} nozzle", "Generic BVOH @BBL H2D"],
        "nozzle_temp": 215,
        "nozzle_temp_initial": 215,
        "bed_temp_initial": 55,
        "bed_temp": 50,
        "max_volumetric_speed": 4.0,
        "fan_min": 50,
        "fan_max": 50,
        "ams_compatible": True,
        "needs_carbon_scrub": False,
        "prefer_bvoh": False,
    },
}


# ---------------------------------------------------------------------------
# 1. Mesh Loading & Parametric Box Generation (STL + 3MF, Pure Stdlib)
# ---------------------------------------------------------------------------

def load_stl_mesh(path):
    """Load binary or ASCII STL into (verts, tris) with deduplicated vertices."""
    with open(path, "rb") as f:
        data = f.read()
    if len(data) >= 84:
        n_tris = struct.unpack_from("<I", data, 80)[0]
        if 84 + n_tris * 50 == len(data):
            vmap = {}
            verts = []
            tris = []
            off = 84
            for _ in range(n_tris):
                vals = struct.unpack_from("<12fH", data, off)
                off += 50
                tri_idx = []
                for j in range(3):
                    pt = (round(vals[3 + 3*j], 5), round(vals[4 + 3*j], 5), round(vals[5 + 3*j], 5))
                    idx = vmap.get(pt)
                    if idx is None:
                        idx = len(verts)
                        verts.append(pt)
                        vmap[pt] = idx
                    tri_idx.append(idx)
                if tri_idx[0] != tri_idx[1] and tri_idx[1] != tri_idx[2] and tri_idx[0] != tri_idx[2]:
                    tris.append(tuple(tri_idx))
            return verts, tris

    # Fallback: ASCII STL
    text = data.decode("utf-8", errors="ignore")
    vmap = {}
    verts = []
    tris = []
    cur = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("vertex "):
            parts = s.split()
            pt = (round(float(parts[1]), 5), round(float(parts[2]), 5), round(float(parts[3]), 5))
            idx = vmap.get(pt)
            if idx is None:
                idx = len(verts)
                verts.append(pt)
                vmap[pt] = idx
            cur.append(idx)
            if len(cur) == 3:
                if cur[0] != cur[1] and cur[1] != cur[2] and cur[0] != cur[2]:
                    tris.append(tuple(cur))
                cur = []
    if not tris:
        raise ValueError(f"Failed to parse any triangles from STL: {path}")
    return verts, tris


def _mat_mul(A, B):
    return [[sum(A[i][k] * B[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _tf_to_mat(s):
    if not s:
        return [[1,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]
    t = [float(x) for x in s.split()]
    return [
        [t[0], t[3], t[6], t[9]],
        [t[1], t[4], t[7], t[10]],
        [t[2], t[5], t[8], t[11]],
        [0.0,  0.0,  0.0,  1.0],
    ]


def _apply_mat(M, pt):
    x, y, z = pt
    return (
        M[0][0]*x + M[0][1]*y + M[0][2]*z + M[0][3],
        M[1][0]*x + M[1][1]*y + M[1][2]*z + M[1][3],
        M[2][0]*x + M[2][1]*y + M[2][2]*z + M[2][3],
    )


def _det3(M):
    return (
        M[0][0]*(M[1][1]*M[2][2] - M[1][2]*M[2][1])
        - M[0][1]*(M[1][0]*M[2][2] - M[1][2]*M[2][0])
        + M[0][2]*(M[1][0]*M[2][1] - M[1][1]*M[2][0])
    )


def load_3mf_single_part(path):
    """Extract combined printable mesh from a single-part .3mf file."""
    ns = {"m": NS_CORE, "p": NS_PROD}
    with zipfile.ZipFile(path, "r") as z:
        root = ET.fromstring(z.read("3D/3dmodel.model"))
        sub_cache = {"3D/3dmodel.model": root}

        def get_model(rel_path):
            p_clean = rel_path.lstrip("/")
            if p_clean not in sub_cache:
                sub_cache[p_clean] = ET.fromstring(z.read(p_clean))
            return sub_cache[p_clean]

        neg_ids = set()
        if "Metadata/model_settings.config" in z.namelist():
            ms = ET.fromstring(z.read("Metadata/model_settings.config"))
            for part_el in ms.findall(".//part"):
                if part_el.attrib.get("subtype") == "negative_part":
                    neg_ids.add(part_el.attrib.get("id"))

        verts_all = []
        tris_all = []

        def collect_obj(model_el, oid, M_acc):
            if oid in neg_ids:
                return
            obj_el = model_el.find(f".//m:resources/m:object[@id='{oid}']", ns)
            if obj_el is None:
                return
            mesh_el = obj_el.find("m:mesh", ns)
            if mesh_el is not None:
                base_idx = len(verts_all)
                flip = _det3(M_acc) < 0
                for v in mesh_el.findall("m:vertices/m:vertex", ns):
                    pt = (float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"]))
                    verts_all.append(_apply_mat(M_acc, pt))
                for tr in mesh_el.findall("m:triangles/m:triangle", ns):
                    i0, i1, i2 = int(tr.attrib["v1"]), int(tr.attrib["v2"]), int(tr.attrib["v3"])
                    if flip:
                        tris_all.append((base_idx + i0, base_idx + i2, base_idx + i1))
                    else:
                        tris_all.append((base_idx + i0, base_idx + i1, base_idx + i2))
            for comp in obj_el.findall("m:components/m:component", ns):
                cid = comp.attrib["objectid"]
                cpath = comp.attrib.get(f"{{{NS_PROD}}}path", "3D/3dmodel.model")
                M_c = _mat_mul(M_acc, _tf_to_mat(comp.attrib.get("transform", "")))
                collect_obj(get_model(cpath), cid, M_c)

        items = root.findall(".//m:build/m:item", ns)
        for it in items:
            if it.attrib.get("printable", "1") == "0":
                continue
            M_it = _tf_to_mat(it.attrib.get("transform", ""))
            collect_obj(root, it.attrib["objectid"], M_it)
            if tris_all:
                break

    if not tris_all:
        raise ValueError(f"No printable mesh found in 3MF: {path}")
    return verts_all, tris_all


def load_part_mesh(path, rotate_z_deg=0.0):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".stl":
        verts, tris = load_stl_mesh(path)
    elif ext == ".3mf":
        verts, tris = load_3mf_single_part(path)
    else:
        raise ValueError(f"Unsupported input format '{ext}' (expected .stl or .3mf)")

    if abs(rotate_z_deg) > 1e-6:
        rad = math.radians(rotate_z_deg)
        ca, sa = math.cos(rad), math.sin(rad)
        verts = [(x*ca - y*sa, x*sa + y*ca, z) for (x, y, z) in verts]

    # Normalize part so X_center = 0, Y_center = 0, Z_min = 0
    xs = [p[0] for p in verts]
    ys = [p[1] for p in verts]
    zs = [p[2] for p in verts]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    zmin = min(zs)
    norm_v = [(p[0] - cx, p[1] - cy, p[2] - zmin) for p in verts]
    size = (max(xs) - min(xs), max(ys) - min(ys), max(zs) - zmin)
    return norm_v, tris, size


def make_box_mesh(sx, sy, sz, origin_mode="center_xy_bottom_z"):
    """Create a watertight 8-vertex, 12-triangle box mesh."""
    if origin_mode == "center_xy_bottom_z":
        x0, x1 = -0.5 * sx, 0.5 * sx
        y0, y1 = -0.5 * sy, 0.5 * sy
        z0, z1 = 0.0, sz
    elif origin_mode == "min_corner":
        x0, x1 = 0.0, sx
        y0, y1 = 0.0, sy
        z0, z1 = 0.0, sz
    else:
        raise ValueError(origin_mode)

    verts = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    tris = [
        (0, 2, 1), (0, 3, 2),  # bottom (-Z)
        (4, 5, 6), (4, 6, 7),  # top (+Z)
        (0, 1, 5), (0, 5, 4),  # front (-Y)
        (2, 3, 7), (2, 7, 6),  # back (+Y)
        (0, 4, 7), (0, 7, 3),  # left (-X)
        (1, 2, 6), (1, 6, 5),  # right (+X)
    ]
    return verts, tris


def analyze_overhang_area(verts, tris, min_z_above_base=0.65, cos_thresh=-0.68):
    """Compute total downward-facing overhang area (mm^2) steeper than ~47 deg from vertical."""
    overhang_mm2 = 0.0
    for i0, i1, i2 in tris:
        p0, p1, p2 = verts[i0], verts[i1], verts[i2]
        z_avg = (p0[2] + p1[2] + p2[2]) / 3.0
        if z_avg <= min_z_above_base:
            continue
        ux, uy, uz = p1[0]-p0[0], p1[1]-p0[1], p1[2]-p0[2]
        vx, vy, vz = p2[0]-p0[0], p2[1]-p0[1], p2[2]-p0[2]
        nx = uy*vz - uz*vy
        ny = uz*vx - ux*vz
        nz = ux*vy - uy*vx
        area2 = math.sqrt(nx*nx + ny*ny + nz*nz)
        if area2 > 1e-9:
            unit_nz = nz / area2
            if unit_nz < cos_thresh:
                overhang_mm2 += 0.5 * area2
    return overhang_mm2


# ---------------------------------------------------------------------------
# 2. Plate Layout, Keep-Outs, Prime-Tower Cutout & Nesting Engine
# ---------------------------------------------------------------------------

def _rects_overlap(a, b, margin=0.0):
    """a, b = (xmin, ymin, xmax, ymax). True if overlapping by more than -margin."""
    return not (
        a[2] + margin <= b[0] or
        b[2] + margin <= a[0] or
        a[3] + margin <= b[1] or
        b[3] + margin <= a[1]
    )


def compute_sled_and_array(part_size, layout_mode, requested_count, part_spacing, use_multi_filament, use_bvoh_pad):
    """
    Compute sled bounds, prime-tower cutout, ejection hardware placements, and part XY centers.
    All coordinates stay strictly inside H2D shared dual-nozzle zone X=[25..325], Y=[0..320].
    When 0.20mm BVOH pads (+1.0mm per side = 2.0mm part-to-part separation) are active,
    pad-to-pad gap is max(0.0, part_spacing - 2.0) so 2.0mm part spacing lets BVOH pads form a contiguous raft!
    """
    px, py, pz = part_size
    pad_margin = 1.0 if use_bvoh_pad else 0.0
    eff_px = px + 2.0 * pad_margin
    eff_py = py + 2.0 * pad_margin
    eff_gap = max(0.0, part_spacing - 2.0 * pad_margin)

    def build_candidate(mode):
        if mode == "coupon":
            # Stage-0 Fast Physical Qualification Mini-Sled (1-2 parts, fast print + cool + eject test!)
            target_n = 1 if (requested_count == 1 or eff_px > 85.0) else 2
            sled_w = max(128.0, min(256.0, target_n * eff_px + 68.0))
            sled_d = max(84.0, min(220.0, eff_py + 48.0))
            sled_rect = (round(175.0 - 0.5*sled_w, 1), round(268.0 - sled_d, 1), round(175.0 + 0.5*sled_w, 1), 268.0)
            pt_w, pt_d = 30.0, 24.0
            wt_x, wt_y = sled_rect[0] + 3.5, sled_rect[3] - 33.0
            cutout_rect = (wt_x - 3.0, wt_y - 3.0, wt_x + pt_w + 6.5, 263.8)
            wedge_left = (cutout_rect[2] + 3.0) if use_multi_filament else (sled_rect[0] + 8.0)
            wedge_right = sled_rect[2] - 5.0
            wedge_w = round(max(60.0, min(123.24, wedge_right - wedge_left)), 2)
            wedge_cx = round(0.5 * (wedge_left + wedge_left + wedge_w), 2)
            wedge_ymin = sled_rect[3] - 3.08
            keepouts = [
                (wedge_cx - 0.5*wedge_w - 2.0, sled_rect[3] - 10.5, wedge_cx + 0.5*wedge_w + 2.0, sled_rect[3] + 8.0),
            ]
            if use_multi_filament:
                keepouts.append((cutout_rect[0] - 0.8, cutout_rect[1] - 0.8, cutout_rect[2] + 0.8, sled_rect[3]))
            usable_x = (sled_rect[0] + 2.5, sled_rect[2] - 2.5)
            usable_y = (sled_rect[1] + 2.0, sled_rect[3] - 12.5)
            front_levers = []
            rear_levers = []
        elif mode == "half":
            # Canonical H2D Half-Plate (236 x 99 mm, centered at X=175.0)
            sled_rect = (57.0, 169.0, 293.0, 268.0)  # 236 x 99 mm, centered at X=175.0
            pt_w, pt_d = 35.0, 28.0
            wt_x, wt_y = 60.5, 231.0
            # Cutout includes H2D prime-tower rib/brim clearance while leaving 4.2 mm rear PLA capture strap!
            cutout_rect = (56.8, 226.5, 104.5, 263.8)
            wedge_w = 120.0
            wedge_cx = 175.0
            wedge_ymin = sled_rect[3] - 3.08  # 264.92
            keepouts = [
                # Rear wedge + compact half-plate gussets footprint (Y=[257.8..275])
                (wedge_cx - 0.5*wedge_w - 2.0, sled_rect[3] - 10.5, wedge_cx + 0.5*wedge_w + 2.0, sled_rect[3] + 8.0),
            ]
            if use_multi_filament:
                keepouts.append((cutout_rect[0] - 0.8, cutout_rect[1] - 0.8, cutout_rect[2] + 0.8, sled_rect[3]))
            usable_x = (sled_rect[0] + 2.0, sled_rect[2] - 2.0)
            usable_y = (sled_rect[1] + 1.5, sled_rect[3] - 13.0)
            front_levers = []
            rear_levers = []
        else:
            # Canonical H2D Full-Plate (272.4 x 260.0 mm, centered at X=175.0)
            sled_rect = (38.8, 8.0, 311.2, 268.0)  # 272.4 x 260.0 mm, centered at X=175.0
            pt_w, pt_d = 35.0, 32.0
            wt_x, wt_y = 43.0, 184.0
            # Generous cutout accommodates H2D prime-tower rib + brim with zero Layer-1 path overlap!
            cutout_rect = (38.6, 179.0, 91.5, 224.0)
            wedge_w = 123.24
            wedge_cx = 175.0
            wedge_ymin = sled_rect[3] - 3.08  # 264.92
            front_levers = [
                (85.8, 0.24),   # Front-Left AntennaLever_Front_Z40
                (285.8, 0.24),  # Front-Right AntennaLever_Front_Z40
            ]
            rear_levers = [
                (68.8, sled_rect[3] - 41.72),   # Back-Left SledLever_Rear_Z40
                (281.8, sled_rect[3] - 41.72),  # Back-Right SledLever_Rear_Z40
            ]
            keepouts = [
                # Rear wedge + full-size gussets (Y=[252.7..275])
                (wedge_cx - 0.5*wedge_w - 2.0, sled_rect[3] - 15.8, wedge_cx + 0.5*wedge_w + 2.0, sled_rect[3] + 8.0),
                # Front-left & front-right levers + 1.0mm stiffener runners (Y=[0..56])
                (76.5, 0.0, 95.5, 56.0),
                (276.5, 0.0, 295.5, 56.0),
                # Front tie-bar strip (Y=[8..11.5])
                (sled_rect[0], 8.0, sled_rect[2], 11.5),
                # Rear-left & rear-right Z40 levers
                (59.5, sled_rect[3] - 42.5, 78.5, sled_rect[3] + 2.0),
                (272.5, sled_rect[3] - 42.5, 291.5, sled_rect[3] + 2.0),
            ]
            if use_multi_filament:
                keepouts.append((cutout_rect[0] - 1.0, cutout_rect[1] - 1.0, cutout_rect[2] + 1.0, cutout_rect[3] + 1.0))
            usable_x = (sled_rect[0] + 2.5, sled_rect[2] - 2.5)
            usable_y = (12.0, sled_rect[3] - 16.0)

        # Pack regular grid (from rear toward front so parts stay close to wedge push line)
        pitch_x = eff_px + eff_gap
        pitch_y = eff_py + eff_gap
        nx = max(0, int(math.floor((usable_x[1] - usable_x[0] + eff_gap + 1e-6) / pitch_x)))
        ny = max(0, int(math.floor((usable_y[1] - usable_y[0] + eff_gap + 1e-6) / pitch_y)))

        slots = []
        if nx > 0 and ny > 0:
            span_x = nx * eff_px + (nx - 1) * eff_gap
            start_cx = 0.5 * (usable_x[0] + usable_x[1]) - 0.5 * span_x + 0.5 * eff_px
            start_cy_rear = usable_y[1] - 0.5 * eff_py
            for r in range(ny):
                cy = start_cy_rear - r * pitch_y
                if cy - 0.5 * eff_py < usable_y[0] - 1e-3:
                    break
                for c in range(nx):
                    cx = start_cx + c * pitch_x
                    prect = (cx - 0.5*eff_px, cy - 0.5*eff_py, cx + 0.5*eff_px, cy + 0.5*eff_py)
                    if any(_rects_overlap(prect, ko, margin=0.2) for ko in keepouts):
                        continue
                    slots.append((round(cx, 3), round(cy, 3)))

        return {
            "mode": mode,
            "sled_rect": sled_rect,
            "wipe_tower": (wt_x, wt_y, pt_w, pt_d),
            "cutout_rect": cutout_rect,
            "wedge": (wedge_cx, wedge_ymin, wedge_w),
            "front_levers": front_levers,
            "rear_levers": rear_levers,
            "slots": slots,
            "keepouts": keepouts,
        }

    if layout_mode == "coupon":
        plan = build_candidate("coupon")
        if requested_count is None:
            requested_count = min(2, len(plan["slots"]))
    elif layout_mode == "half":
        plan = build_candidate("half")
    elif layout_mode == "full":
        plan = build_candidate("full")
    else:
        half_plan = build_candidate("half")
        full_plan = build_candidate("full")
        if requested_count is not None and requested_count <= len(half_plan["slots"]) and len(half_plan["slots"]) > 0:
            plan = half_plan
        elif len(full_plan["slots"]) > len(half_plan["slots"]):
            plan = full_plan
        else:
            plan = half_plan

    if not plan["slots"]:
        raise RuntimeError(
            f"Part footprint ({px:.1f} x {py:.1f} mm) could not fit inside '{plan['mode']}' sled keep-outs. "
            f"Try --layout full or --rotate-z 90."
        )

    if requested_count is not None:
        if requested_count > len(plan["slots"]):
            raise RuntimeError(
                f"Requested --count {requested_count}, but max collision-free capacity for '{plan['mode']}' "
                f"layout is {len(plan['slots'])} parts."
            )
        plan["slots"] = plan["slots"][:requested_count]

    return plan


# ---------------------------------------------------------------------------
# 3. Parameterized 7-Stage Bambu Lab H2D Ejection G-Code Generator
# ---------------------------------------------------------------------------

def generate_ejection_end_gcode(
    plan,
    ends_on_right_nozzle,
    needs_carbon_scrub,
    bed_release_temp,
    m190_blocks,
    soak_minutes,
    door_open_z,
    door_close_stroke_z,
    door_close_latch_z,
    retain_external_spool,
):
    dx = 25.0 if ends_on_right_nozzle else 0.0
    active_hotend = "T1" if ends_on_right_nozzle else "T0"
    park_x = 175.0 + dx

    wedge_cx, _, wedge_w = plan["wedge"]
    wedge_right_x = wedge_cx + 0.5 * wedge_w
    # Calibrated for H2D shroud geometry (T0: corner=222.5, center=162.5; T1: corner=247.5, center=187.5)
    peel_corner_x = round((wedge_right_x - 13.9) + dx, 2)
    peel_center_x = round((wedge_cx - 12.5) + dx, 2)
    sweep_lanes = [round(x + dx, 1) for x in (310.0, 275.0, 215.0, 155.0, 95.0, 40.0)]

    lines = [
        ";=== Ejection Begin ====",
        f"; Generated by bambu-h2d-ejection-slicer | layout={plan['mode']} | final_tool={active_hotend} | dX={dx:+.1f}mm",
        "",
        "; --- Stage 1: Pressure relief, retract, and hot nozzle wipe ---",
        "G1 E1 F300",
        "G1 E-2 F1800",
        "M400",
        "G1 Z60.0 F600",
        f"M104 S250 {active_hotend}",
        "M400 S10",
        f"G1 X{park_x:.1f} Y320 F3000",
        "G150.3        ; park at wipe station",
        "G150.1        ; wipe stroke 1",
        "G150.1        ; wipe stroke 2",
        "M104 S0 T1",
        "M104 S0 T0",
        "M400 S10",
        "G150.1        ; cold wipe stroke 1",
        "G150.1        ; cold wipe stroke 2",
        ";--- End Clean Nozzle ---",
        "",
    ]

    if needs_carbon_scrub:
        lines += [
            "; --- Stage 2: Forced Carbon Filter VOC/Particulate Scrub + Vent Purge ---",
            "M1002 gcode_claim_action : 66",
            "M145 P1          ; airduct -> sealed carbon filter path",
            "M106 P6 S255     ; carbon filter fan 100%",
            "M400 S300        ; scrub 5 minutes",
            "M106 P6 S0",
            "M145 P0          ; airduct -> open cooling/exhaust bypass",
            "M106 P2 S255",
            "M106 P3 S255",
            "M400 S120        ; purge 2 minutes",
            "M106 P2 S0",
            "M106 P3 S0",
            "",
        ]

    lines += [
        "; --- Stage 3: Full-Blast Fans & Mechanical Front Door Open ---",
        "M106 S255        ; part cooling fan",
        "M106 P2 S255     ; auxiliary cooling fan",
        "M106 P3 S255     ; chamber exhaust fan",
        "M106 P9 S255     ; external toolhead cooling fan",
        "M400 S10",
        f"G1 X{park_x:.1f} Y320 F3000",
        "G1 Z60.0 F600",
        ";== begin open ==",
        "G90",
        "G1 Z255 F600   ; approach bottom door release zone",
        "G1 Z245 F600   ; 10mm backlash/pawl settle up-stroke",
        "G1 Z255 F600   ; return to staging height",
        f"G1 Z{door_open_z:.1f} F600   ; depress bottom mechanical door-open actuator",
        "G1 Z255 F600   ; raise bed clear of actuator",
        ";== end open ==",
        "",
        "; --- Stage 4: Hysteresis-Defeating Bed Cool-Down ---",
        "G90",
        f"G1 X{park_x:.1f} Y320 F3000",
        "G1 Z1.0 F600",
        "G1 Z0.5 F100",
        "G1 Z1.0 F600",
        "G1 Y296 F3000",
        "M106 S255",
        "M106 P2 S255",
        "M106 P3 S255",
        "M106 P9 S255",
        ";==== Wait for bed temp ===",
    ]

    for _ in range(m190_blocks):
        for _ in range(5):
            lines.append(f"M190 S{int(bed_release_temp)}\t;wait for bed temp target minus 4 degrees")
        lines.append("M400")
        lines.append("M971 S11 C10 O0")

    lines += [
        "M140 S0 ; turn off bed heater",
        "M400",
        "M971 S11 C10 O0",
        "G1 Z5.0 F100",
        "M400",
        "M971 S11 C10 O0",
    ]

    if soak_minutes > 0:
        lines.append(f"; Post-hysteresis thermal contraction soak ({soak_minutes} min)")
        for _ in range(soak_minutes):
            lines.append("M400 S60")
            lines.append("M400")
            lines.append("M971 S11 C10 O0")

    lines += [
        "",
        "; --- Stage 5: Lever Pry Release ---",
        "; === Begin Lever Ejections ===",
        "G1 Y320 F6000",
        "M400",
        "M971 S11 C10 O0",
        "G1 Z35 F300",
        "G1 Z50 F1800",
        f"G1 X{150.0 + dx:.1f} F6000",
        "M400",
        "M971 S11 C10 O0",
    ]

    if plan["mode"] == "full":
        fl_x = round((plan["front_levers"][0][0] - 12.3) + dx, 2)
        fr_x = round((plan["front_levers"][1][0] - 12.3) + dx, 2)
        bl_x = round((plan["rear_levers"][0][0] - 11.3) + dx, 2)
        br_x = round((plan["rear_levers"][1][0] - 12.3) + dx, 2)

        for label, lx, z_engage in [("Front Left", fl_x, 19), ("Front Right", fr_x, 18)]:
            lines += [
                f";==== Lift {label} Lever ====",
                "G1 Y60 F6000",
                f"G1 X{lx:.1f} F6000",
                "G1 Y43 F6000",
                f"G1 Z{z_engage} F1800",
                "G1 Y36 F6000",
                "G1 Y34 F600",
                "G1 Y28 Z28 F300",
                "G1 Y8 Z24 F300",
                "G1 Y0 Z19 F300",
                "G1 Y8 Z24 F300",
                "G1 Y28 Z28 F300",
                "G1 Y34 F6000",
                "G1 Z50 F1800",
                "M400",
                "M971 S11 C10 O0",
                "G28 X Y",
                f"G1 X{150.0 + dx:.1f} F6000",
                f";==== Finish Lift {label} Lever ====",
            ]

        for label, lx, y_engage in [("Back Right", br_x, 286), ("Back Left", bl_x, 287)]:
            lines += [
                f";==== Lift {label} Lever ====",
                "G1 Y325 F6000",
                "G1 Y200 F6000",
                f"G1 X{lx:.1f} F6000",
                "G1 Y310 F6000",
                "G1 Z18 F1800",
                "G1 Y290 F6000",
                f"G1 Y{y_engage} F600",
                "G1 Y262 Z35 F300",
                "G1 Y300 F6000",
                "G1 Z50 F1800",
                "M400",
                "M971 S11 C10 O0",
                "G28 X Y",
                f"G1 X{150.0 + dx:.1f} F6000",
                f";==== Finish Lift {label} Lever ====",
            ]

    lines += [
        "; === End Lever Ejections ===",
        "",
        "; --- Stage 6: Rear SledWedge_Z20 Corner Crack, Progressive Wavefront Peel & Push-Off ---",
        "; === Begin Lift Ejection ===",
        f"G1 X{peel_corner_x:.1f} F6000",
        "G1 Y310 F3000",
        "G1 Z1.0 F600",
        "G1 Y292 F6000",
        "G1 Z5 F300",
        "G1 Y288 Z15.0 F300",
        "G1 Y280 Z45 F600",
        "M400",
        "M971 S11 C10 O0",
        "; === End Corner Lift ===",
        f"G1 X{peel_center_x:.1f} F6000",
        "G1 Y310 F3000",
        "G1 Z1.0 F600",
        "G1 Y296 F6000",
        "G1 Z45 F300",
        "; Initial center peel",
        "G1 Y310 F3000",
        "G1 Z1.0 F600",
        "G1 Y292 F6000",
        "G1 Y283 Z15.0 F300",
        "G1 Y268 Z45.0 F300",
        "G1 Z100.0 F600",
        "; Backup Peel 1",
        "G1 Y310 F3000",
        "G1 Z1.0 F600",
        "G1 Y292 F6000",
        "G1 Y283 Z15.0 F300",
        "G1 Y253 Z45.0 F300",
        "G1 Z101.0 F600",
        "; Backup Peel 2",
        "G1 Y310 F3000",
        "G1 Z1.0 F600",
        "G1 Y292 F6000",
        "G1 Y274 F600",
        "G1 Y250 Z50.0 F300",
        "G1 Z111.0 F600",
        "; Backup Peel 3",
        "G1 Y310 F3000",
        "G1 Z1.0 F600",
        "G1 Y292 F6000",
        "G1 Y274 F600",
        "G1 Y240 Z30.0 F300",
        "G1 Y200 Z55.0 F600",
        "G1 Z111.0 F600",
        "; Backup Peel 4",
        "G1 Y310 F3000",
        "G1 Z1.0 F600",
        "G1 Y292 F6000",
        "G1 Y274 F600",
        "G1 Y220 Z30.0 F600",
        "G1 Y180 Z60.0 F600",
        "G1 Z111.0 F600",
        "; Backup Peel 5",
        "G1 Y310 F3000",
        "G1 Z1.0 F600",
        "G1 Y292 F6000",
        "G1 Y274 F600",
        "G1 Y200 Z30.0 F600",
        "G1 Y140 Z60.0 F600",
        "G1 Z111.0 F600",
        "G1 Y310 F3000",
        "G1 Z1.0 F600",
        "M400",
        "M971 S11 C10 O0",
        "; Full -Y Sled Push-Off in 20mm increments",
        "G1 Y290 F600",
        "G1 Y270 Z2 F600",
        "G1 Y250 Z2.5 F600",
        "G1 Y230 Z3 F600",
        "G1 Y210 Z3.5 F600",
        "G1 Y190 Z4 F600",
    ]
    for y_step in (170, 150, 130, 110, 90, 70, 50, 30, 10, 0):
        lines.append(f"G1 Y{y_step} F600")
        lines.append("M971 S11 C10 O0")
    lines += [
        "M400",
        "M971 S11 C10 O0",
        "; Finish sled push-off -> 6-Lane Clearing Sweeps",
        "G1 Z40 F3000",
        "G1 Y325 F3000",
    ]

    sweep_y = [310, 325, 320, 320, 320, 300]
    for pass_name in ("Mechanical Clearing Sweeps", "Full-Blast Fan Sweeps"):
        lines.append(f";=== {pass_name} ===")
        if "Fan" in pass_name:
            lines += ["M106 S255", "M106 P2 S255", "M106 P3 S255", "M106 P9 S255", "G1 Z20 F3000"]
        for idx_s, (sx, sy) in enumerate(zip(sweep_lanes, sweep_y)):
            lines += [
                f";Sweep {idx_s}",
                "G1 Z1 F3000",
                f"G1 Y{sy} F3000",
                f"G1 X{sx:.1f} F3000",
                "M971 S11 C10 O0",
                "G1 Y0 F3000",
                "G1 Z20 F3000",
                f"G1 Y{sy} F3000",
                f";End Sweep {idx_s}",
            ]

    lines += [
        "G1 Z25.0 F600",
        f"G1 X{180.0 + dx:.1f} Y160 F3000",
        "M400",
        ";=== Turn Off Fans ===",
        "M106 S0",
        "M106 P2 S0",
        "M106 P3 S0",
        "M106 P9 S0",
        "M400",
        "",
        "; --- Stage 7: Mechanical Front Door Close (3-Stroke Pump + Latch) & Safe Reset ---",
        ";==close==",
        "G1 Z255 F600",
        "G1 Z245 F600",
        "G1 Z255 F600",
        f"G1 Z{door_close_stroke_z:.1f} F600",
        "G1 Z305 F600",
        f"G1 Z{door_close_stroke_z:.1f} F600",
        "G1 Z305 F600",
        f"G1 Z{door_close_stroke_z:.1f} F600",
        "G1 Z305 F600",
        f"G1 Z{door_close_latch_z:.1f} F600",
        "G1 Z45 F1800",
        ";=== Close Finished ==",
        "G28 X Y",
        "",
        ";========== H2D Safe End State ==========",
        "G392 S0 ;turn off nozzle clog detect",
        "M993 A0 B0 C0 ; nozzle cam detection not allowed.",
        "M400",
        "G92 E0",
        "M211 Z1",
        "G90",
        "M141 S0 ; turn off chamber heating",
        "M140 S0 ; turn off bed",
        "M106 S0",
        "M106 P2 S0",
        "M106 P3 S0",
        "M106 P9 S0",
    ]

    if retain_external_spool:
        lines += [
            "; Commented out pulling back filament to avoid unloading External Spool filament in continuous loop",
            ";M620 S65535",
            ";T65535",
            ";G150.2",
            ";M621 S65535",
            ";M620 S65279",
            ";T65279",
            ";G150.2",
            ";M621 S65279",
        ]
    else:
        lines += [
            "M620 S65535",
            "T65535",
            "G150.2",
            "M621 S65535",
            "M620 S65279",
            "T65279",
            "G150.2",
            "M621 S65279",
        ]

    lines += [
        "G150.3",
        "M104 S0 T0",
        "M104 S0 T1",
        "M400",
        "M220 S100",
        "M201.2 K1.0",
        "M73.2 R1.0",
        "M1002 set_gcode_claim_speed_level : 0",
        "M1015.4 S0 K0",
        "M17",
        "M400 S1",
        "M18",
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 4. BambuStudio H2D Preset Resolution & project_settings.config Compiler
# ---------------------------------------------------------------------------

def resolve_bambu_h2d_settings(
    bambu_app_path,
    filaments_spec,
    left_nozzle_diam,
    right_nozzle_diam,
    enable_support,
    support_style_mode,
    support_filament_1idx,
    support_interface_filament_1idx,
    wipe_tower_info,
    end_gcode,
    total_z_mm,
    target_slicer="bambu-studio-2.8",
    layer_height_mm=0.20,
):
    """
    Build a 100% schema-valid H2D project_settings.config by resolving the host's installed
    BambuStudio BBL JSON profiles and overlaying calibrated H2D production parameters.
    """
    bbl_dir = os.path.join(bambu_app_path, "Contents", "Resources", "profiles", "BBL")
    idx = {"machine": {}, "process": {}, "filament": {}}
    for kind in idx:
        kdir = os.path.join(bbl_dir, kind)
        for p in glob.glob(os.path.join(kdir, "**", "*.json"), recursive=True):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                nm = d.get("name") or os.path.splitext(os.path.basename(p))[0]
                idx[kind][nm] = d
                idx[kind][os.path.splitext(os.path.basename(p))[0]] = d
            except Exception:
                pass

    def resolve_one(kind, candidates):
        chosen = None
        for c in candidates:
            if c in idx[kind]:
                chosen = c
                break
        if chosen is None:
            raise RuntimeError(f"Could not find {kind} profile among {candidates} in {bbl_dir}")

        def _rec(name, seen):
            d = dict(idx[kind][name])
            parent = d.get("inherits")
            if parent and parent in idx[kind] and parent not in seen:
                base = _rec(parent, seen | {name})
                base.update(d)
                return base
            return d

        return _rec(chosen, set()), chosen

    m_cfg, m_name = resolve_one(
        "machine",
        [f"Bambu Lab H2D {left_nozzle_diam} nozzle", "Bambu Lab H2D 0.4 nozzle"],
    )
    p_cfg, p_name = resolve_one(
        "process",
        ["0.20mm Standard @BBL H2D"],
    )

    resolved_fils = []
    fil_names = []
    for fspec in filaments_spec:
        noz_str = left_nozzle_diam if fspec["nozzle_0idx"] == 0 else right_nozzle_diam
        cands = [c.format(noz=noz_str) for c in fspec["meta"]["profile_candidates"]]
        fd, fnm = resolve_one("filament", cands)
        resolved_fils.append((fd, fspec))
        fil_names.append(fnm)

    # Start with merged machine + process scalars/lists
    meta_skip = {
        "type", "name", "inherits", "from", "setting_id", "instantiation",
        "description", "compatible_printers", "compatible_printers_condition",
        "filament_id",
    }
    cfg = {}
    for src in (m_cfg, p_cfg):
        for k, v in src.items():
            if k not in meta_skip:
                cfg[k] = v
    if isinstance(cfg.get("enable_long_retraction_when_cut"), list):
        cfg["enable_long_retraction_when_cut"] = str(cfg["enable_long_retraction_when_cut"][0])

    # Determine per-filament variant count V from resolved filament 0 (2 in BS 02.02.x, 3-4 in BS 02.08+)
    v_per_fil = len(resolved_fils[0][0].get("nozzle_temperature", ["220", "220"]))

    # Aggregate filament keys across all K filaments (only true per-filament list keys!)
    all_fil_keys = set()
    for fd, _ in resolved_fils:
        all_fil_keys.update(k for k, v in fd.items() if k not in meta_skip and isinstance(v, list))

    for k in sorted(all_fil_keys):
        merged_list = []
        for fd, _ in resolved_fils:
            val = fd.get(k)
            if val is None and k in resolved_fils[0][0]:
                val = resolved_fils[0][0][k]
            if isinstance(val, list):
                merged_list.extend(str(x) for x in val)
        if merged_list:
            cfg[k] = merged_list

    # Apply per-filament production overrides (temps, bed temps, volumetric flow, cooling, nozzle map)
    K = len(resolved_fils)
    cfg["filament_settings_id"] = fil_names
    cfg["filament_type"] = [fspec["meta"]["filament_type"] for _, fspec in resolved_fils]
    cfg["filament_ids"] = [fspec["meta"]["filament_id"] for _, fspec in resolved_fils]
    cfg["filament_colour"] = [fspec["meta"]["color"] for _, fspec in resolved_fils]
    cfg["filament_nozzle_map"] = [str(fspec["nozzle_0idx"]) for _, fspec in resolved_fils]
    cfg["filament_map"] = ["1" for _ in range(K)]
    cfg["filament_map_mode"] = "Auto For Flush"

    noz_temps = []
    noz_temps_init = []
    vol_speeds = []
    fil_self_idx = []
    fil_ext_variants = []
    for idx_f, (fd, fspec) in enumerate(resolved_fils):
        m = fspec["meta"]
        f_vars = fd.get("filament_extruder_variant", ["Direct Drive Standard", "Direct Drive High Flow"])
        v_cnt = len(f_vars)
        noz_temps.extend([str(m["nozzle_temp"])] * v_cnt)
        noz_temps_init.extend([str(m["nozzle_temp_initial"])] * v_cnt)
        vol_speeds.extend([str(m["max_volumetric_speed"])] * v_cnt)
        fil_self_idx.extend([str(idx_f + 1)] * v_cnt)
        fil_ext_variants.extend([str(v) for v in f_vars])

    cfg["version"] = "02.08.02.61" if target_slicer == "bambu-studio-2.8" else "02.02.02.56"
    cfg["from"] = "project"
    cfg["name"] = "project_settings"
    cfg["filament_self_index"] = fil_self_idx
    cfg["filament_extruder_variant"] = fil_ext_variants
    if "print_extruder_id" not in cfg:
        cfg["print_extruder_id"] = ["1", "1", "2", "2"]
        cfg["print_extruder_variant"] = ["Direct Drive Standard", "Direct Drive High Flow", "Direct Drive Standard", "Direct Drive High Flow"]
    if "printer_extruder_id" not in cfg:
        cfg["printer_extruder_id"] = list(cfg["print_extruder_id"])
        cfg["printer_extruder_variant"] = list(cfg["print_extruder_variant"])
    cfg["flush_volumes_matrix"] = ["0" if i == j else "280" for _ in range(2) for i in range(K) for j in range(K)]
    cfg["flush_volumes_vector"] = ["140"] * (2 * K)

    cfg["nozzle_temperature"] = noz_temps
    cfg["nozzle_temperature_initial_layer"] = noz_temps_init
    cfg["filament_max_volumetric_speed"] = vol_speeds
    bed_init = [str(fspec["meta"]["bed_temp_initial"]) for _, fspec in resolved_fils]
    bed_other = [str(fspec["meta"]["bed_temp"]) for _, fspec in resolved_fils]
    cfg["textured_plate_temp_initial_layer"] = list(bed_init)
    cfg["textured_plate_temp"] = list(bed_other)
    cfg["hot_plate_temp_initial_layer"] = ["55" if fspec["meta"]["filament_type"] != "TPU" else "35" for _, fspec in resolved_fils]
    cfg["hot_plate_temp"] = ["55" if fspec["meta"]["filament_type"] != "TPU" else "35" for _, fspec in resolved_fils]
    # Sync eng_plate_temp too so selecting Engineering Plate never zeroes PLA bed temp to 0C!
    cfg["eng_plate_temp_initial_layer"] = list(bed_init)
    cfg["eng_plate_temp"] = list(bed_other)
    cfg["fan_min_speed"] = [str(fspec["meta"]["fan_min"]) for _, fspec in resolved_fils]
    cfg["fan_max_speed"] = [str(fspec["meta"]["fan_max"]) for _, fspec in resolved_fils]
    cfg["fan_cooling_layer_time"] = [str(fspec["meta"].get("fan_cooling_layer_time", 100)) for _, fspec in resolved_fils]
    cfg["reduce_fan_stop_start_freq"] = [str(fspec["meta"].get("reduce_fan_stop_start_freq", 1)) for _, fspec in resolved_fils]
    cfg["cooling_slowdown_logic"] = ["uniform_cooling" for _ in resolved_fils]
    cfg["filament_idle_travel_cooling_enabled"] = ["1" for _ in resolved_fils]

    # Dual-nozzle diameters
    cfg["printer_model"] = "Bambu Lab H2D"
    cfg["printer_settings_id"] = m_name
    cfg["print_settings_id"] = p_name
    cfg["nozzle_diameter"] = [str(left_nozzle_diam), str(right_nozzle_diam)]
    cfg["extruder_ams_count"] = ["1#0|4#0", "0#0|0#0"]
    cfg["extruder_nozzle_stats"] = ["Standard#1", "Standard#1"]
    cfg["curr_bed_type"] = "Textured PEI Plate"

    # BambuStudio 02.08+ uses "0" (follow part extruder); local 02.02.x requires "1"
    default_fil_idx = "0" if target_slicer == "bambu-studio-2.8" else "1"
    cfg["wall_filament"] = default_fil_idx
    cfg["solid_infill_filament"] = default_fil_idx
    cfg["sparse_infill_filament"] = default_fil_idx

    # Layer heights & travel/surface guardrails learned from hardware failure post-mortems:
    # - Never drop below 0.40 * nozzle_diameter on fiber-filled (-GF/-CF) filaments!
    # - Keep max_travel_detour_distance=10 & reduce_crossing_wall=1 to prevent open-air ooze whiskers!
    # - Keep top_one_wall_type="all top" + monotonicline so narrow curved crests retain true Top surface beads!
    cfg["layer_height"] = f"{layer_height_mm:.2f}".rstrip("0").rstrip(".") if layer_height_mm != 0.2 else "0.2"
    cfg["initial_layer_print_height"] = "0.4"
    cfg["top_surface_pattern"] = "monotonicline"
    cfg["top_one_wall_type"] = "all top"
    cfg["max_travel_detour_distance"] = "10"
    cfg["reduce_crossing_wall"] = "1"
    cfg["brim_type"] = "no_brim"
    cfg["raft_layers"] = "0"
    cfg["ooze_prevention"] = "0"

    # Support & BVOH interface settings
    if enable_support:
        cfg["enable_support"] = "1"
        if support_style_mode == "tree-pla":
            cfg["support_type"] = "tree(auto)"
            cfg["support_style"] = "default"
            cfg["support_interface_pattern"] = "rectilinear"
        else:
            cfg["support_type"] = "normal(auto)"
            cfg["support_style"] = "snug"
            cfg["support_interface_pattern"] = "rectilinear_interlaced"
        cfg["support_on_build_plate_only"] = "0"
        cfg["support_filament"] = str(support_filament_1idx)
        cfg["support_interface_filament"] = str(support_interface_filament_1idx)
        cfg["support_top_z_distance"] = "0"
        cfg["support_bottom_z_distance"] = "0"
        cfg["support_interface_top_layers"] = "2"
        cfg["support_interface_bottom_layers"] = "1"
        cfg["support_interface_spacing"] = "0"
        cfg["support_object_xy_distance"] = "0.8"
        cfg["support_base_pattern"] = "rectilinear"
        cfg["support_base_pattern_spacing"] = "3"
        cfg["flush_into_support"] = "1"
    else:
        cfg["enable_support"] = "0"
        cfg["support_filament"] = str(support_filament_1idx)
        cfg["support_interface_filament"] = str(support_interface_filament_1idx)
        cfg["support_top_z_distance"] = "0"
        cfg["support_bottom_z_distance"] = "0"
        cfg["support_interface_spacing"] = "0"
        cfg["support_interface_pattern"] = "rectilinear_interlaced"

    # Prime Tower inside negative_part cutout window
    wt_x, wt_y, pt_w, _ = wipe_tower_info
    if K > 1:
        cfg["enable_prime_tower"] = "1"
        cfg["prime_tower_width"] = str(int(round(pt_w)))
        cfg["prime_tower_brim_width"] = "0"
        cfg["wipe_tower_x"] = [f"{wt_x:.3f}"]
        cfg["wipe_tower_y"] = [f"{wt_y:.3f}"]
        cfg["wipe_tower_rotation_angle"] = "0"
    else:
        cfg["enable_prime_tower"] = "0"

    # Staged mid-print bed temperature drop (50-55C -> 45C at layer 6 -> optional 30C pre-cool near finish)
    total_layers_est = max(10, int(round((total_z_mm - 0.4) / 0.2)) + 1)
    precool_layer = max(25, total_layers_est - 15) if total_layers_est >= 50 else 99999
    cfg["layer_change_gcode"] = (
        ";======== H2D layer_change ========\n"
        "M73 L{layer_num+1}\n"
        "M991 S0 P{layer_num} ;notify layer change\n"
        "{if layer_num == 5}\n"
        "    M140 S45 ; drop bed to 45C after sled + base layers anchor\n"
        "{endif}\n"
        f"{{if layer_num == {precool_layer}}}\n"
        "    M140 S30 ; pre-cool bed toward 30C on tall upper lever layers\n"
        "{endif}\n"
    )

    cfg["machine_end_gcode"] = end_gcode

    # Track modified keys in different_settings_to_system (process + K filaments + machine)
    proc_diffs = [
        "initial_layer_print_height", "layer_height", "brim_type", "enable_support",
        "support_type", "support_style", "support_on_build_plate_only",
        "support_filament", "support_interface_filament", "support_top_z_distance",
        "support_bottom_z_distance", "support_interface_top_layers",
        "support_interface_bottom_layers", "support_interface_spacing",
        "support_interface_pattern", "enable_prime_tower", "prime_tower_width",
        "prime_tower_brim_width", "wipe_tower_x", "wipe_tower_y",
    ]
    fil_diffs = "nozzle_temperature;nozzle_temperature_initial_layer;filament_max_volumetric_speed;textured_plate_temp;textured_plate_temp_initial_layer;fan_min_speed;fan_max_speed"
    mach_diffs = "layer_change_gcode;machine_end_gcode;nozzle_diameter"
    cfg["different_settings_to_system"] = [";".join(proc_diffs)] + [fil_diffs for _ in range(K)] + [mach_diffs]
    cfg["inherits_group"] = [p_name] + fil_names + [m_name]

    return cfg


# ---------------------------------------------------------------------------
# 5. Standards-Compliant Multi-Part Bambu .3mf Writer
# ---------------------------------------------------------------------------

def write_production_3mf(
    out_3mf_path,
    assembly_parts,
    project_settings_cfg,
    filament_maps_1idx,
    wipe_tower_info,
    bambu_app_version="02.02.02.56",
):
    """
    Write a clean multi-component BambuStudio .3mf file.
    assembly_parts: list of dicts:
      {
        "name": str,
        "subtype": "normal_part" | "negative_part",
        "extruder": int (1-based),
        "verts": [(x,y,z), ...],   # local mesh vertices
        "tris": [(i0,i1,i2), ...], # local mesh triangles
        "pos": (wx, wy, wz),       # world placement of local (0,0,0)
        "scale": (sx, sy, sz),     # optional scale, default (1,1,1)
        "overrides": dict,         # optional per-part metadata overrides
      }
    """
    # Compute world bounding box across all normal_parts to center Assembly item cleanly
    w_xmin, w_ymin, w_zmin = 1e9, 1e9, 1e9
    w_xmax, w_ymax, w_zmax = -1e9, -1e9, -1e9
    total_faces = 0
    for p in assembly_parts:
        sx, sy, sz = p.get("scale", (1.0, 1.0, 1.0))
        tx, ty, tz = p["pos"]
        total_faces += len(p["tris"])
        if p["subtype"] != "normal_part":
            continue
        for vx, vy, vz in p["verts"]:
            wx, wy, wz = vx*sx + tx, vy*sy + ty, vz*sz + tz
            if wx < w_xmin: w_xmin = wx
            if wx > w_xmax: w_xmax = wx
            if wy < w_ymin: w_ymin = wy
            if wy > w_ymax: w_ymax = wy
            if wz < w_zmin: w_zmin = wz
            if wz > w_zmax: w_zmax = wz

    item_cx = 0.5 * (w_xmin + w_xmax)
    item_cy = 0.5 * (w_ymin + w_ymax)
    item_cz = 0.5 * w_zmax  # keeps Z_world_min at 0.000000!

    asm_obj_id = len(assembly_parts) + 1
    today = datetime.date.today().isoformat()

    # Build 3D/Objects/object_1.model containing all component meshes
    obj1_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<model unit="millimeter" xml:lang="en-US" xmlns="{NS_CORE}" xmlns:BambuStudio="{NS_BBL}" xmlns:p="{NS_PROD}" requiredextensions="p">',
        ' <metadata name="BambuStudio:3mfVersion">1</metadata>',
        ' <resources>',
    ]
    comp_lines = []
    part_cfg_lines = []
    assemble_lines = [
        f'   <assemble_item object_id="{asm_obj_id}" instance_id="0" transform="1 0 0 0 1 0 0 0 1 0 0 {item_cz:.6f}" offset="0 0 0" />'
    ]

    for idx_p, p in enumerate(assembly_parts):
        pid = idx_p + 1
        uid_mesh = str(uuid.uuid4())
        uid_comp = str(uuid.uuid4())
        uid_part = str(uuid.uuid4())
        sx, sy, sz = p.get("scale", (1.0, 1.0, 1.0))
        tx, ty, tz = p["pos"]
        rel_x = tx - item_cx
        rel_y = ty - item_cy
        rel_z = tz - item_cz

        obj1_lines.append(f'  <object id="{pid}" p:UUID="{uid_mesh}" type="model">')
        obj1_lines.append('   <mesh>')
        obj1_lines.append('    <vertices>')
        for vx, vy, vz in p["verts"]:
            obj1_lines.append(f'     <vertex x="{vx:.5f}" y="{vy:.5f}" z="{vz:.5f}"/>')
        obj1_lines.append('    </vertices>')
        obj1_lines.append('    <triangles>')
        for i0, i1, i2 in p["tris"]:
            obj1_lines.append(f'     <triangle v1="{i0}" v2="{i1}" v3="{i2}"/>')
        obj1_lines.append('    </triangles>')
        obj1_lines.append('   </mesh>')
        obj1_lines.append('  </object>')

        tf_str = f"{sx:.6f} 0 0 0 {sy:.6f} 0 0 0 {sz:.6f} {rel_x:.6f} {rel_y:.6f} {rel_z:.6f}"
        comp_lines.append(
            f'    <component p:path="/3D/Objects/object_1.model" objectid="{pid}" p:UUID="{uid_comp}" transform="{tf_str}"/>'
        )

        mat4_str = f"{sx:.6f} 0 0 {rel_x:.6f} 0 {sy:.6f} 0 {rel_y:.6f} 0 0 {sz:.6f} {rel_z:.6f} 0 0 0 1"
        part_cfg_lines.append(f'    <part id="{pid}" subtype="{p["subtype"]}" uuid="{uid_part}">')
        part_cfg_lines.append(f'      <metadata key="name" value="{p["name"]}"/>')
        part_cfg_lines.append(f'      <metadata key="matrix" value="{mat4_str}"/>')
        part_cfg_lines.append(f'      <metadata key="extruder" value="{p["extruder"]}"/>')
        for ok, ov in p.get("overrides", {}).items():
            part_cfg_lines.append(f'      <metadata key="{ok}" value="{ov}"/>')
        part_cfg_lines.append('    </part>')

        assemble_lines.append(
            f'   <assemble_item object_id="{asm_obj_id}" volume_id="{idx_p}" transform="{tf_str}" />'
        )

    obj1_lines += [' </resources>', '</model>']

    root_model_xml = "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<model unit="millimeter" xml:lang="en-US" xmlns="{NS_CORE}" xmlns:BambuStudio="{NS_BBL}" xmlns:p="{NS_PROD}" requiredextensions="p">',
        f' <metadata name="Application">BambuStudio-{bambu_app_version}</metadata>',
        ' <metadata name="BambuStudio:3mfVersion">1</metadata>',
        f' <metadata name="CreationDate">{today}</metadata>',
        f' <metadata name="ModificationDate">{today}</metadata>',
        ' <resources>',
        f'  <object id="{asm_obj_id}" p:UUID="{uuid.uuid4()}" type="model">',
        '   <components>',
        *comp_lines,
        '   </components>',
        '  </object>',
        ' </resources>',
        f' <build p:UUID="{uuid.uuid4()}">',
        f'  <item objectid="{asm_obj_id}" p:UUID="{uuid.uuid4()}" transform="1 0 0 0 1 0 0 0 1 {item_cx:.6f} {item_cy:.6f} {item_cz:.6f}" printable="1"/>',
        ' </build>',
        '</model>',
    ])

    fmaps_str = " ".join(str(x) for x in filament_maps_1idx)
    fvmaps_str = " ".join("0" for _ in filament_maps_1idx)
    model_settings_xml = "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<config>',
        f'  <object id="{asm_obj_id}">',
        '    <metadata key="name" value="Assembly"/>',
        '    <metadata key="extruder" value="1"/>',
        f'    <metadata face_count="{total_faces}"/>',
        *part_cfg_lines,
        '  </object>',
        '  <plate>',
        '    <metadata key="plater_id" value="1"/>',
        '    <metadata key="plater_name" value="Bambu_H2D_Ejection"/>',
        '    <metadata key="locked" value="false"/>',
        '    <metadata key="filament_map_mode" value="Manual"/>',
        f'    <metadata key="filament_maps" value="{fmaps_str}"/>',
        f'    <metadata key="filament_volume_maps" value="{fvmaps_str}"/>',
        '    <model_instance>',
        f'      <metadata key="object_id" value="{asm_obj_id}"/>',
        '      <metadata key="instance_id" value="0"/>',
        '      <metadata key="identify_id" value="1001"/>',
        '    </model_instance>',
        '  </plate>',
        '  <assemble>',
        *assemble_lines,
        '  </assemble>',
        '</config>',
    ])

    wt_x, wt_y, pt_w, pt_d = wipe_tower_info
    plate_1_json = json.dumps({
        "bbox_all": [round(w_xmin, 4), round(w_ymin, 4), round(w_xmax, 4), round(w_ymax, 4)],
        "bbox_objects": [
            {
                "area": round((w_xmax - w_xmin) * (w_ymax - w_ymin), 2),
                "bbox": [round(w_xmin, 4), round(w_ymin, 4), round(w_xmax, 4), round(w_ymax, 4)],
                "id": 1001,
                "layer_height": 0.4,
                "name": "Assembly",
            },
            {
                "area": round(pt_w * pt_d, 2),
                "bbox": [round(wt_x, 4), round(wt_y, 4), round(wt_x + pt_w, 4), round(wt_y + pt_d, 4)],
                "id": 1000,
                "layer_height": 0.4,
                "name": "wipe_tower",
            },
        ],
        "bed_type": "textured_plate",
        "filament_colors": project_settings_cfg.get("filament_colour", []),
        "filament_ids": project_settings_cfg.get("filament_ids", []),
        "first_extruder": 0,
        "first_layer_time": 0.0,
        "is_seq_print": False,
        "nozzle_diameter": float(project_settings_cfg["nozzle_diameter"][0]),
        "version": 2,
    }, indent=2)

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        ' <Default Extension="png" ContentType="image/png"/>\n'
        ' <Default Extension="gcode" ContentType="text/x.gcode"/>\n'
        '</Types>\n'
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        '</Relationships>\n'
    )
    model_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/Objects/object_1.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        '</Relationships>\n'
    )
    cut_info_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<objects>\n'
        f' <object id="{asm_obj_id}">\n'
        '  <cut_id id="0" check_sum="1" connectors_cnt="0"/>\n'
        ' </object>\n'
        '</objects>\n'
    )

    os.makedirs(os.path.dirname(os.path.abspath(out_3mf_path)), exist_ok=True)
    with zipfile.ZipFile(out_3mf_path, "w", zipfile.ZIP_DEFLATED) as zout:
        zout.writestr("[Content_Types].xml", content_types_xml.encode("utf-8"))
        zout.writestr("_rels/.rels", root_rels_xml.encode("utf-8"))
        zout.writestr("3D/_rels/3dmodel.model.rels", model_rels_xml.encode("utf-8"))
        zout.writestr("3D/3dmodel.model", root_model_xml.encode("utf-8"))
        zout.writestr("3D/Objects/object_1.model", "\n".join(obj1_lines).encode("utf-8"))
        zout.writestr("Metadata/model_settings.config", model_settings_xml.encode("utf-8"))
        zout.writestr("Metadata/project_settings.config", json.dumps(project_settings_cfg, indent=2).encode("utf-8"))
        zout.writestr("Metadata/plate_1.json", plate_1_json.encode("utf-8"))
        zout.writestr("Metadata/cut_information.xml", cut_info_xml.encode("utf-8"))


# ---------------------------------------------------------------------------
# 6. Headless CLI Slicer + Package Helper for BambuStudio 02.02.x Temp G-Code
# ---------------------------------------------------------------------------

def package_gcode_into_sliced_3mf(source_3mf, gcode_path, out_sliced_3mf, filaments_spec):
    """Package a compiled BambuStudio plate_1.gcode + slice_info.config + MD5 into a valid .gcode.3mf."""
    with open(gcode_path, "rb") as f:
        gcode_bytes = f.read()
    md5_hex = hashlib.md5(gcode_bytes).hexdigest()
    head_txt = gcode_bytes[:24000].decode("utf-8", errors="ignore")

    # Parse estimated print time & filament weights/lengths from BambuStudio G-code header
    pred_sec = 0
    mt = re.search(r"total estimated time:\s*(?:(\d+)d\s*)?(?:(\d+)h\s*)?(?:(\d+)m\s*)?(?:(\d+)s)?", head_txt)
    if mt and any(mt.groups()):
        d_v, h_v, m_v, s_v = [int(x) if x else 0 for x in mt.groups()]
        pred_sec = d_v*86400 + h_v*3600 + m_v*60 + s_v

    ml = re.search(r"; total filament length \[mm\]\s*:\s*([0-9.,\s]+)", head_txt)
    mw = re.search(r"; total filament weight \[g\]\s*:\s*([0-9.,\s]+)", head_txt)
    lens_m = [float(x)/1000.0 for x in ml.group(1).split(",") if x.strip()] if ml else [0.0]*len(filaments_spec)
    weights_g = [float(x) for x in mw.group(1).split(",") if x.strip()] if mw else [0.0]*len(filaments_spec)
    total_w = sum(weights_g)

    fil_xml = []
    for idx_f, fspec in enumerate(filaments_spec):
        fid = idx_f + 1
        m = fspec["meta"]
        u_m = lens_m[idx_f] if idx_f < len(lens_m) else 0.0
        u_g = weights_g[idx_f] if idx_f < len(weights_g) else 0.0
        if u_g <= 0.0001 and u_m <= 0.0001:
            continue
        fil_xml.append(
            f'    <filament id="{fid}" tray_info_idx="{m["filament_id"]}" type="{m["filament_type"]}" '
            f'color="{m["color"]}" used_m="{u_m:.2f}" used_g="{u_g:.2f}" '
            f'group_id="{fspec["nozzle_0idx"]}" nozzle_diameter="{fspec["nozzle_diam"]}" volume_type="Standard"/>'
        )

    slice_info_xml = "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<config>',
        '  <header>',
        '    <header_item key="X-BBL-Client-Type" value="slicer"/>',
        '    <header_item key="X-BBL-Client-Version" value="02.02.02.56"/>',
        '  </header>',
        '  <plate>',
        '    <metadata key="index" value="1"/>',
        '    <metadata key="printer_model_id" value="O1D"/>',
        f'    <metadata key="nozzle_diameters" value="{filaments_spec[0]["nozzle_diam"]},{filaments_spec[-1]["nozzle_diam"]}"/>',
        '    <metadata key="timelapse_type" value="0"/>',
        f'    <metadata key="prediction" value="{pred_sec}"/>',
        f'    <metadata key="weight" value="{total_w:.2f}"/>',
        '    <metadata key="outside" value="false"/>',
        '    <metadata key="support_used" value="true"/>',
        *fil_xml,
        '  </plate>',
        '</config>',
    ])

    os.makedirs(os.path.dirname(os.path.abspath(out_sliced_3mf)), exist_ok=True)
    with zipfile.ZipFile(source_3mf, "r") as zin, zipfile.ZipFile(out_sliced_3mf, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            if item.filename in ("Metadata/plate_1.gcode", "Metadata/plate_1.gcode.md5", "Metadata/slice_info.config"):
                continue
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("Metadata/plate_1.gcode", gcode_bytes)
        zout.writestr("Metadata/plate_1.gcode.md5", md5_hex.encode("ascii"))
        zout.writestr("Metadata/slice_info.config", slice_info_xml.encode("utf-8"))


def try_cli_slice(bambu_app_path, in_3mf, out_sliced_3mf):
    """Attempt direct headless BambuStudio CLI slice (succeeds on BambuStudio >= 02.04 / Cloud)."""
    bin_path = os.path.join(bambu_app_path, "Contents", "MacOS", "BambuStudio")
    out_dir = os.path.dirname(os.path.abspath(out_sliced_3mf))
    out_base = os.path.basename(out_sliced_3mf)
    os.makedirs(out_dir, exist_ok=True)
    cmd = [
        bin_path,
        "--allow-newer-file",
        "--allow-mix-temp",
        "--slice", "0",
        "--debug", "1",
        "--outputdir", out_dir,
        "--export-3mf", out_base,
        os.path.abspath(in_3mf),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if res.returncode == 0 and os.path.exists(out_sliced_3mf):
        with zipfile.ZipFile(out_sliced_3mf, "r") as z:
            if "Metadata/plate_1.gcode" in z.namelist():
                return True, "Headless BambuStudio CLI slice succeeded."
    return False, f"CLI exited {res.returncode} (BambuStudio 02.02.x macOS dual-nozzle H2D CLI limitation if -11/139)."


# ---------------------------------------------------------------------------
# 7. Main Entrypoint
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Build & slice a high-density Bambu Lab H2D production ejection plate from a single part.")
    ap.add_argument("-i", "--input", required=True, help="Input single-part .stl or .3mf path")
    ap.add_argument("-o", "--output-3mf", required=True, help="Output production .3mf path")
    ap.add_argument("-s", "--output-sliced", default=None, help="Output sliced .gcode.3mf path")
    ap.add_argument("--bundle-gcode", default=None, help="Bundle an already-sliced plate_1.gcode file into --output-sliced")
    ap.add_argument("--part-material", default="TPU-95A", choices=sorted(MATERIAL_CATALOG.keys()), help="Production part material")
    ap.add_argument("--sled-material", default="PLA", choices=["PLA"], help="Release sled & lever material (PLA)")
    ap.add_argument("--use-bvoh", default="auto", choices=["auto", "true", "false"], help="Enable BVOH zero-touch separation & support interface")
    ap.add_argument("--bvoh-pad", default="auto", choices=["auto", "true", "false"], help="Insert 0.20mm BVOH base separation pad (Z=0.40..0.60mm) under every part")
    ap.add_argument("--support-mode", default="auto", choices=["auto", "snug-bvoh", "tree-pla", "none"], help="Overhang support strategy")
    ap.add_argument("--left-nozzle-diameter", default="0.4", choices=["0.2", "0.4", "0.6", "0.8"])
    ap.add_argument("--right-nozzle-diameter", default="0.4", choices=["0.2", "0.4", "0.6", "0.8"])
    ap.add_argument("--left-source", default="ams", choices=["ams", "external"])
    ap.add_argument("--right-source", default="external", choices=["ams", "external"])
    ap.add_argument("--part-nozzle", default="auto", choices=["auto", "left", "right"])
    ap.add_argument("--layout", default="auto", choices=["auto", "coupon", "half", "full"], help="Sled ejection layout ('coupon' = 1-2 part fast physical qualification mini-sled)")
    ap.add_argument("--layer-height", type=float, default=0.20, help="Standard layer height in mm (enforces >= 0.40*nozzle floor on -GF/-CF)")
    ap.add_argument("--target-slicer", default="bambu-studio-2.8", choices=["bambu-studio-2.8", "local-preview-2.2"], help="Target slicer schema ('bambu-studio-2.8' for production upload, 'local-preview-2.2' ONLY for local BS 2.2 geometry preview)")
    ap.add_argument("--count", default="max", help="Number of part instances ('max' or integer N)")
    ap.add_argument("--part-spacing", type=float, default=3.0, help="Minimum XY spacing (mm) between adjacent parts/pads")
    ap.add_argument("--rotate-z", type=float, default=0.0, help="Rotate single part around Z (deg) before nesting")
    ap.add_argument("--door-rig", default="z320", choices=["z320", "z325"], help="H2D bottom door-actuator Z calibration preset")
    ap.add_argument("--bed-release-temp", type=int, default=0, help="Override M190 release target C (0 = auto: 24C or 21C)")
    ap.add_argument("--soak-minutes", type=int, default=10, help="Post-M190 equilibrium soak minutes (default 10)")
    ap.add_argument("--bambu-app", default=DEFAULT_BAMBU_APP, help="Path to BambuStudio.app")
    ap.add_argument("--slice", action="store_true", help="Attempt headless CLI slice immediately after generating .3mf")
    args = ap.parse_args()

    # Load single part mesh
    part_verts, part_tris, part_size = load_part_mesh(args.input, rotate_z_deg=args.rotate_z)
    overhang_area = analyze_overhang_area(part_verts, part_tris)

    part_meta = MATERIAL_CATALOG[args.part_material]
    sled_meta = MATERIAL_CATALOG[args.sled_material]

    # Enforce fiber-filled (-GF/-CF) minimum layer height floor (>= 0.40 * nozzle_diameter)
    part_noz_mm = float(args.right_nozzle_diameter if args.part_nozzle != "left" else args.left_nozzle_diameter)
    is_fiber = any(tag in args.part_material for tag in ("-GF", "-CF")) or part_meta.get("fiber_filled", False)
    if is_fiber and args.layer_height < 0.40 * part_noz_mm - 1e-6:
        raise ValueError(
            f"Refusing layer_height={args.layer_height}mm on fiber-filled {args.part_material} with {part_noz_mm}mm nozzle: "
            f"chopped glass/carbon fibers plow and tear skins below {0.40*part_noz_mm:.2f}mm (0.40 * nozzle_diameter)."
        )

    # Decide BVOH usage
    if args.use_bvoh == "true":
        use_bvoh = True
    elif args.use_bvoh == "false":
        use_bvoh = False
    else:
        use_bvoh = bool(part_meta["prefer_bvoh"] or overhang_area > 8.0)

    if not use_bvoh:
        use_bvoh_pad = False
    elif args.bvoh_pad == "true":
        use_bvoh_pad = True
    elif args.bvoh_pad == "false":
        use_bvoh_pad = False
    else:
        use_bvoh_pad = (args.part_material != "PLA")

    # Decide part nozzle (0 = Left, 1 = Right)
    if args.part_nozzle == "left":
        part_nozzle_0idx = 0
    elif args.part_nozzle == "right":
        part_nozzle_0idx = 1
    else:
        part_nozzle_0idx = 0 if (args.part_material == "PLA" and not use_bvoh) else 1

    # Assemble Filament Slots:
    # Slot 1: PLA (Sled + Levers + Wedge) on Left Nozzle (0)
    # Slot 2: Part Material (if distinct from PLA or on Right Nozzle)
    # Slot 3: BVOH (if enabled) co-hosted with PLA on Left Nozzle (0) AMS!
    filaments_spec = [
        {"slot_1idx": 1, "name": args.sled_material, "meta": sled_meta, "nozzle_0idx": 0, "nozzle_diam": args.left_nozzle_diameter}
    ]
    if args.part_material == "PLA" and part_nozzle_0idx == 0:
        part_extruder_1idx = 1
    else:
        filaments_spec.append({
            "slot_1idx": 2,
            "name": args.part_material,
            "meta": part_meta,
            "nozzle_0idx": part_nozzle_0idx,
            "nozzle_diam": args.left_nozzle_diameter if part_nozzle_0idx == 0 else args.right_nozzle_diameter,
        })
        part_extruder_1idx = 2

    bvoh_extruder_1idx = None
    if use_bvoh:
        bvoh_slot = len(filaments_spec) + 1
        filaments_spec.append({
            "slot_1idx": bvoh_slot,
            "name": "BVOH",
            "meta": MATERIAL_CATALOG["BVOH"],
            "nozzle_0idx": 0,  # Co-hosted with PLA on Left Nozzle AMS!
            "nozzle_diam": args.left_nozzle_diameter,
        })
        bvoh_extruder_1idx = bvoh_slot

    # Support mode decision
    if args.support_mode == "none":
        enable_support = False
        support_style_mode = "snug-bvoh"
    elif args.support_mode in ("snug-bvoh", "tree-pla"):
        enable_support = True
        support_style_mode = args.support_mode
    else:
        enable_support = (overhang_area >= 4.0)
        support_style_mode = "snug-bvoh" if use_bvoh else "tree-pla"

    supp_fil_1idx = bvoh_extruder_1idx if (use_bvoh and bvoh_extruder_1idx) else 1
    supp_iface_1idx = bvoh_extruder_1idx if (use_bvoh and bvoh_extruder_1idx) else 1

    req_count = None if str(args.count).lower() == "max" else int(args.count)
    plan = compute_sled_and_array(
        part_size=part_size,
        layout_mode=args.layout,
        requested_count=req_count,
        part_spacing=args.part_spacing,
        use_multi_filament=(len(filaments_spec) > 1),
        use_bvoh_pad=use_bvoh_pad,
    )

    # Load canonical watertight ejection primitives
    wedge_v, wedge_t = load_stl_mesh(os.path.join(PRIMITIVES_DIR, "SledWedge_Z20.stl"))
    tri_v, tri_t = load_stl_mesh(os.path.join(PRIMITIVES_DIR, "AntennaWedgeTriangle.stl"))
    flev_v, flev_t = load_stl_mesh(os.path.join(PRIMITIVES_DIR, "AntennaLever_Front_Z40.stl"))
    rlev_v, rlev_t = load_stl_mesh(os.path.join(PRIMITIVES_DIR, "SledLever_Rear_Z40.stl"))

    # Build assembly component list
    assembly_parts = []
    sr = plan["sled_rect"]
    sled_sx = sr[2] - sr[0]
    sled_sy = sr[3] - sr[1]
    sled_v, sled_t = make_box_mesh(sled_sx, sled_sy, 0.40, origin_mode="center_xy_bottom_z")
    assembly_parts.append({
        "name": "PLA_Release_Sled_0p40mm",
        "subtype": "normal_part",
        "extruder": 1,
        "verts": sled_v,
        "tris": sled_t,
        "pos": (0.5*(sr[0] + sr[2]), 0.5*(sr[1] + sr[3]), 0.0),
        "overrides": {"sparse_infill_density": "100%", "wall_loops": "2"},
    })

    # Prime-Tower negative_part cutout window inside sled
    if len(filaments_spec) > 1:
        cr = plan["cutout_rect"]
        cut_v, cut_t = make_box_mesh(cr[2] - cr[0], cr[3] - cr[1], 0.60, origin_mode="center_xy_bottom_z")
        assembly_parts.append({
            "name": "PrimeTower_Sled_Cutout",
            "subtype": "negative_part",
            "extruder": 1,
            "verts": cut_v,
            "tris": cut_t,
            "pos": (0.5*(cr[0] + cr[2]), 0.5*(cr[1] + cr[3]), -0.05),
        })

    # Rear SledWedge_Z20 + 4x AntennaWedgeTriangle gussets
    wedge_cx, wedge_ymin, wedge_w = plan["wedge"]
    wedge_scale_x = wedge_w / 123.24
    assembly_parts.append({
        "name": "SledWedge_Z20",
        "subtype": "normal_part",
        "extruder": 1,
        "verts": wedge_v,
        "tris": wedge_t,
        "pos": (wedge_cx, wedge_ymin, 0.0),
        "scale": (wedge_scale_x, 1.0, 1.0),
        "overrides": {"wall_loops": "3", "sparse_infill_density": "20%"},
    })
    gusset_offsets = [-0.38, 0.38] if plan["mode"] == "coupon" else [-0.46, -0.15, 0.16, 0.46]
    gusset_sy = 0.60 if plan["mode"] in ("half", "coupon") else 1.0
    gusset_y0 = (sr[3] - 10.0) if plan["mode"] in ("half", "coupon") else (sr[3] - 15.27)
    for idx_g, frac in enumerate(gusset_offsets):
        gx = wedge_cx + frac * wedge_w
        assembly_parts.append({
            "name": f"WedgeGusset_{idx_g+1}",
            "subtype": "normal_part",
            "extruder": 1,
            "verts": tri_v,
            "tris": tri_t,
            "pos": (gx, gusset_y0, 0.0),
            "scale": (1.0, gusset_sy, 1.0),
            "overrides": {"wall_loops": "3", "sparse_infill_density": "25%"},
        })

    ejection_pla_max_z = 20.0
    if plan["mode"] == "full":
        ejection_pla_max_z = 40.0
        # Front tie-bar + 2x front levers + 2x stiffener runners + 2x rear Z40 levers
        tie_v, tie_t = make_box_mesh(sled_sx - 2.0, 2.0, 0.60, origin_mode="center_xy_bottom_z")
        assembly_parts.append({
            "name": "Front_Edge_TieBar",
            "subtype": "normal_part",
            "extruder": 1,
            "verts": tie_v,
            "tris": tie_t,
            "pos": (0.5*(sr[0] + sr[2]), sr[1] + 1.2, 0.0),
        })
        run_v, run_t = make_box_mesh(16.0, 45.0, 1.00, origin_mode="center_xy_bottom_z")
        for idx_l, (flx, fly) in enumerate(plan["front_levers"]):
            assembly_parts.append({
                "name": f"AntennaLever_Front_{idx_l+1}",
                "subtype": "normal_part",
                "extruder": 1,
                "verts": flev_v,
                "tris": flev_t,
                "pos": (flx, fly, 0.0),
                "overrides": {"wall_loops": "3", "sparse_infill_density": "20%"},
            })
            assembly_parts.append({
                "name": f"FrontLever_Runner_{idx_l+1}",
                "subtype": "normal_part",
                "extruder": 1,
                "verts": run_v,
                "tris": run_t,
                "pos": (flx, sr[1] + 25.0, 0.0),
            })
        for idx_r, (rlx, rly) in enumerate(plan["rear_levers"]):
            assembly_parts.append({
                "name": f"SledLever_Rear_Z40_{idx_r+1}",
                "subtype": "normal_part",
                "extruder": 1,
                "verts": rlev_v,
                "tris": rlev_t,
                "pos": (rlx, rly, 0.0),
                "overrides": {"wall_loops": "3", "sparse_infill_density": "20%"},
            })

    # Add BVOH 0.20mm separation pads (if enabled) + arrayed production part instances!
    part_z0 = 0.60 if use_bvoh_pad else 0.40
    part_max_z = part_z0 + part_size[2]
    if use_bvoh_pad:
        pad_v, pad_t = make_box_mesh(part_size[0] + 2.0, part_size[1] + 2.0, 0.20, origin_mode="center_xy_bottom_z")

    base_part_name = os.path.splitext(os.path.basename(args.input))[0]
    for idx_inst, (cx, cy) in enumerate(plan["slots"]):
        if use_bvoh_pad:
            assembly_parts.append({
                "name": f"BVOH_Pad_{idx_inst+1:03d}",
                "subtype": "normal_part",
                "extruder": bvoh_extruder_1idx,
                "verts": pad_v,
                "tris": pad_t,
                "pos": (cx, cy, 0.40),
                "overrides": {
                    "wall_loops": "1",
                    "top_shell_layers": "1",
                    "bottom_shell_layers": "1",
                    "sparse_infill_density": "100%",
                },
            })
        assembly_parts.append({
            "name": f"{base_part_name}_{idx_inst+1:03d}",
            "subtype": "normal_part",
            "extruder": part_extruder_1idx,
            "verts": part_verts,
            "tris": part_tris,
            "pos": (cx, cy, part_z0),
        })

    # Determine which nozzle finishes the very top layer (controls +25.0 mm H2D X-offset!)
    ends_on_right_nozzle = (part_nozzle_0idx == 1) and (part_max_z > ejection_pla_max_z + 0.05)
    total_z_mm = max(ejection_pla_max_z, part_max_z)

    if args.door_rig == "z325":
        door_open_z, door_close_stroke_z, door_close_latch_z = 321.0, 324.0, 325.0
    else:
        door_open_z, door_close_stroke_z, door_close_latch_z = 317.0, 319.0, 320.0

    bed_release_temp = args.bed_release_temp or (21 if part_meta["needs_carbon_scrub"] else 24)
    m190_blocks = 6 if bed_release_temp <= 21 else 12
    retain_external = (args.right_source == "external" or args.left_source == "external" or not part_meta["ams_compatible"])

    end_gcode = generate_ejection_end_gcode(
        plan=plan,
        ends_on_right_nozzle=ends_on_right_nozzle,
        needs_carbon_scrub=part_meta["needs_carbon_scrub"],
        bed_release_temp=bed_release_temp,
        m190_blocks=m190_blocks,
        soak_minutes=args.soak_minutes,
        door_open_z=door_open_z,
        door_close_stroke_z=door_close_stroke_z,
        door_close_latch_z=door_close_latch_z,
        retain_external_spool=retain_external,
    )

    proj_cfg = resolve_bambu_h2d_settings(
        bambu_app_path=args.bambu_app,
        filaments_spec=filaments_spec,
        left_nozzle_diam=args.left_nozzle_diameter,
        right_nozzle_diam=args.right_nozzle_diameter,
        enable_support=enable_support,
        support_style_mode=support_style_mode,
        support_filament_1idx=supp_fil_1idx,
        support_interface_filament_1idx=supp_iface_1idx,
        wipe_tower_info=plan["wipe_tower"],
        end_gcode=end_gcode,
        total_z_mm=total_z_mm,
        target_slicer=args.target_slicer,
        layer_height_mm=args.layer_height,
    )

    app_ver_str = "02.08.02.61" if args.target_slicer == "bambu-studio-2.8" else "02.02.02.56"
    filament_maps_1idx = [f["nozzle_0idx"] + 1 for f in filaments_spec]
    write_production_3mf(
        out_3mf_path=args.output_3mf,
        assembly_parts=assembly_parts,
        project_settings_cfg=proj_cfg,
        filament_maps_1idx=filament_maps_1idx,
        wipe_tower_info=plan["wipe_tower"],
        bambu_app_version=app_ver_str,
    )

    summary = {
        "input_part": os.path.abspath(args.input),
        "part_dimensions_mm": [round(x, 2) for x in part_size],
        "detected_overhang_area_mm2": round(overhang_area, 2),
        "layout_mode": plan["mode"],
        "part_count": len(plan["slots"]),
        "sled_bounds_mm": plan["sled_rect"],
        "prime_tower_cutout_mm": plan["cutout_rect"] if len(filaments_spec) > 1 else None,
        "use_bvoh": use_bvoh,
        "use_bvoh_base_pad_0p20mm": use_bvoh_pad,
        "part_z_span_mm": [round(part_z0, 2), round(part_max_z, 2)],
        "ejection_pla_max_z_mm": ejection_pla_max_z,
        "ends_on_right_nozzle_T1": ends_on_right_nozzle,
        "ejection_x_offset_mm": 25.0 if ends_on_right_nozzle else 0.0,
        "enable_overhang_support": enable_support,
        "support_mode": support_style_mode if enable_support else "none",
        "filaments": [
            {
                "slot": f["slot_1idx"],
                "material": f["name"],
                "h2d_nozzle": "Left (T0)" if f["nozzle_0idx"] == 0 else "Right (T1)",
                "nozzle_diameter_mm": f["nozzle_diam"],
            }
            for f in filaments_spec
        ],
        "output_3mf": os.path.abspath(args.output_3mf),
    }

    if args.bundle_gcode and args.output_sliced:
        package_gcode_into_sliced_3mf(args.output_3mf, args.bundle_gcode, args.output_sliced, filaments_spec)
        summary["output_sliced_3mf"] = os.path.abspath(args.output_sliced)
        summary["slice_method"] = "bundled_from_compiled_gcode"
    elif args.slice and args.output_sliced:
        ok, msg = try_cli_slice(args.bambu_app, args.output_3mf, args.output_sliced)
        summary["cli_slice_ok"] = ok
        summary["cli_slice_message"] = msg
        if ok:
            summary["output_sliced_3mf"] = os.path.abspath(args.output_sliced)

    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
