#!/usr/bin/env python3
"""OrcaSlicer Stdio MCP Server for Antigravity (macOS Apple Silicon).

Provides five tools:
  1. orcaslicer_info
  2. list_bambu_profiles
  3. inspect_mesh
  4. slice_plate
  5. verify_bambu_plate
"""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

# Ensure sibling module imports work regardless of working directory
SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from opc_profiles import (  # noqa: E402
    BBL_DIR,
    BBL_OPC,
    ORCASLICER_APP,
    ORCASLICER_BIN,
    PROFILES_DIR,
    STORE,
)
from conical_slicer import unwarp_gcode_conical, warp_stl_conical  # noqa: E402

try:
    from mcp.server.mcpserver import MCPServer as _MCPServerClass
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServerClass  # type: ignore[no-redef]

mcp = _MCPServerClass(
    "orcaslicer",
    instructions=(
        "Headless OrcaSlicer MCP server for Bambu Lab 3D printer profile discovery, "
        "STL/3MF mesh inspection, isolated headless plate slicing (.gcode.3mf), and "
        "Bambu Lab plate printability verification. Never initiates physical prints."
    ),
)

# Known Bambu Lab build volumes (X, Y, Z in mm) fallback table by model_id and printer_model
BAMBU_BUILD_VOLUMES: dict[str, tuple[float, float, float]] = {
    "C12": (256.0, 256.0, 256.0),  # Bambu Lab P1S
    "C11": (256.0, 256.0, 256.0),  # Bambu Lab P1P
    "BL-P001": (256.0, 256.0, 256.0),  # Bambu Lab X1 Carbon
    "BL-P002": (256.0, 256.0, 256.0),  # Bambu Lab X1
    "C13": (256.0, 256.0, 256.0),  # Bambu Lab X1E
    "N2S": (256.0, 256.0, 256.0),  # Bambu Lab A1
    "N1": (180.0, 180.0, 180.0),  # Bambu Lab A1 mini
    "N7": (256.0, 256.0, 256.0),  # Bambu Lab P2S
    "O1D": (350.0, 320.0, 325.0),  # Bambu Lab H2D
    "O1E": (350.0, 320.0, 325.0),  # Bambu Lab H2D Pro
    "O1S": (340.0, 320.0, 340.0),  # Bambu Lab H2S
    "O1C2": (350.0, 320.0, 325.0),  # Bambu Lab H2C
    "Bambu Lab P1S": (256.0, 256.0, 256.0),
    "Bambu Lab P1P": (256.0, 256.0, 256.0),
    "Bambu Lab X1 Carbon": (256.0, 256.0, 256.0),
    "Bambu Lab X1": (256.0, 256.0, 256.0),
    "Bambu Lab X1E": (256.0, 256.0, 256.0),
    "Bambu Lab A1": (256.0, 256.0, 256.0),
    "Bambu Lab A1 mini": (180.0, 180.0, 180.0),
    "Bambu Lab H2D": (350.0, 320.0, 325.0),
    "Bambu Lab H2D Pro": (350.0, 320.0, 325.0),
    "Bambu Lab H2S": (340.0, 320.0, 340.0),
    "Bambu Lab H2C": (350.0, 320.0, 325.0),
}


def _get_orcaslicer_version() -> str:
    plist_path = ORCASLICER_APP / "Contents" / "Info.plist"
    if plist_path.is_file():
        try:
            with plist_path.open("rb") as fp:
                pl = plistlib.load(fp)
            ver = pl.get("CFBundleShortVersionString")
            if ver:
                return str(ver)
        except Exception:
            pass
    if ORCASLICER_BIN.is_file():
        res = subprocess.run([str(ORCASLICER_BIN), "--help"], capture_output=True, text=True, timeout=10)
        first_line = (res.stdout or res.stderr).splitlines()[0] if (res.stdout or res.stderr) else ""
        return first_line.strip().rstrip(":")
    return "unknown"


def _parse_stl_stats(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    if len(raw) >= 84:
        (tri_cnt,) = struct.unpack_from("<I", raw, 80)
        if 84 + tri_cnt * 50 == len(raw) and not raw[:5].lower().startswith(b"solid"):
            min_x = min_y = min_z = float("inf")
            max_x = max_y = max_z = float("-inf")
            offset = 84
            for _ in range(tri_cnt):
                vals = struct.unpack_from("<12f", raw, offset)
                offset += 50
                for vi in (3, 6, 9):
                    vx, vy, vz = vals[vi], vals[vi + 1], vals[vi + 2]
                    if vx < min_x:
                        min_x = vx
                    if vx > max_x:
                        max_x = vx
                    if vy < min_y:
                        min_y = vy
                    if vy > max_y:
                        max_y = vy
                    if vz < min_z:
                        min_z = vz
                    if vz > max_z:
                        max_z = vz
            if tri_cnt == 0:
                min_x = min_y = min_z = max_x = max_y = max_z = 0.0
            return {
                "format": "STL (binary)",
                "triangle_count": tri_cnt,
                "object_count": 1,
                "plate_count": 1,
                "bbox_min_mm": [round(min_x, 4), round(min_y, 4), round(min_z, 4)],
                "bbox_max_mm": [round(max_x, 4), round(max_y, 4), round(max_z, 4)],
                "dimensions_mm": {
                    "x": round(max_x - min_x, 4),
                    "y": round(max_y - min_y, 4),
                    "z": round(max_z - min_z, 4),
                },
            }

    # Check binary STL even if header happens to start with "solid"
    if len(raw) >= 84:
        (tri_cnt,) = struct.unpack_from("<I", raw, 80)
        if 84 + tri_cnt * 50 == len(raw):
            try:
                text_probe = raw[:512].decode("ascii")
                is_ascii = "facet" in text_probe and "vertex" in text_probe
            except UnicodeDecodeError:
                is_ascii = False
            if not is_ascii:
                min_x = min_y = min_z = float("inf")
                max_x = max_y = max_z = float("-inf")
                offset = 84
                for _ in range(tri_cnt):
                    vals = struct.unpack_from("<12f", raw, offset)
                    offset += 50
                    for vi in (3, 6, 9):
                        vx, vy, vz = vals[vi], vals[vi + 1], vals[vi + 2]
                        min_x = min(min_x, vx)
                        max_x = max(max_x, vx)
                        min_y = min(min_y, vy)
                        max_y = max(max_y, vy)
                        min_z = min(min_z, vz)
                        max_z = max(max_z, vz)
                return {
                    "format": "STL (binary)",
                    "triangle_count": tri_cnt,
                    "object_count": 1,
                    "plate_count": 1,
                    "bbox_min_mm": [round(min_x, 4), round(min_y, 4), round(min_z, 4)],
                    "bbox_max_mm": [round(max_x, 4), round(max_y, 4), round(max_z, 4)],
                    "dimensions_mm": {
                        "x": round(max_x - min_x, 4),
                        "y": round(max_y - min_y, 4),
                        "z": round(max_z - min_z, 4),
                    },
                }

    # ASCII STL fallback
    text = raw.decode("utf-8", errors="replace")
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    vert_count = 0
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("vertex "):
            parts = s.split()
            if len(parts) >= 4:
                vx, vy, vz = float(parts[1]), float(parts[2]), float(parts[3])
                vert_count += 1
                min_x = min(min_x, vx)
                max_x = max(max_x, vx)
                min_y = min(min_y, vy)
                max_y = max(max_y, vy)
                min_z = min(min_z, vz)
                max_z = max(max_z, vz)
    tri_cnt = vert_count // 3
    if tri_cnt == 0:
        min_x = min_y = min_z = max_x = max_y = max_z = 0.0
    return {
        "format": "STL (ASCII)",
        "triangle_count": tri_cnt,
        "object_count": 1,
        "plate_count": 1,
        "bbox_min_mm": [round(min_x, 4), round(min_y, 4), round(min_z, 4)],
        "bbox_max_mm": [round(max_x, 4), round(max_y, 4), round(max_z, 4)],
        "dimensions_mm": {
            "x": round(max_x - min_x, 4),
            "y": round(max_y - min_y, 4),
            "z": round(max_z - min_z, 4),
        },
    }


def _parse_3mf_stats(path: Path) -> dict[str, Any]:
    total_triangles = 0
    total_vertices = 0
    mesh_object_count = 0
    build_item_count = 0
    plate_count = 0
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")

    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()
        model_files = [n for n in names if n.endswith(".model")]
        for mf in model_files:
            root = ET.fromstring(zf.read(mf))
            for elem in root.iter():
                tag = elem.tag.split("}")[-1]
                if tag == "mesh":
                    mesh_object_count += 1
                elif tag == "vertex":
                    total_vertices += 1
                    vx = float(elem.attrib.get("x", "0"))
                    vy = float(elem.attrib.get("y", "0"))
                    vz = float(elem.attrib.get("z", "0"))
                    min_x = min(min_x, vx)
                    max_x = max(max_x, vx)
                    min_y = min(min_y, vy)
                    max_y = max(max_y, vy)
                    min_z = min(min_z, vz)
                    max_z = max(max_z, vz)
                elif tag == "triangle":
                    total_triangles += 1
                elif tag == "item":
                    build_item_count += 1

        if "Metadata/model_settings.config" in names:
            try:
                ms_root = ET.fromstring(zf.read("Metadata/model_settings.config"))
                plate_count = sum(1 for el in ms_root.iter() if el.tag.split("}")[-1] == "plate")
            except Exception:
                plate_count = 0

    if total_vertices == 0:
        min_x = min_y = min_z = max_x = max_y = max_z = 0.0
    if plate_count == 0:
        plate_count = 1

    return {
        "format": "3MF",
        "triangle_count": total_triangles,
        "vertex_count": total_vertices,
        "object_count": max(build_item_count, mesh_object_count, 1),
        "mesh_count": mesh_object_count,
        "plate_count": plate_count,
        "bbox_min_mm": [round(min_x, 4), round(min_y, 4), round(min_z, 4)],
        "bbox_max_mm": [round(max_x, 4), round(max_y, 4), round(max_z, 4)],
        "dimensions_mm": {
            "x": round(max_x - min_x, 4),
            "y": round(max_y - min_y, 4),
            "z": round(max_z - min_z, 4),
        },
    }


def _patch_slice_info_model_id(plate_3mf: Path, model_id: str) -> bool:
    """Populate empty printer_model_id in Metadata/slice_info.config without altering G-code or MD5."""
    if not model_id:
        return False
    with zipfile.ZipFile(plate_3mf, "r") as zin:
        if "Metadata/slice_info.config" not in zin.namelist():
            return False
        si_bytes = zin.read("Metadata/slice_info.config")
        si_text = si_bytes.decode("utf-8", errors="replace")
        target = '<metadata key="printer_model_id" value=""/>'
        if target not in si_text:
            return False
        updated_si = si_text.replace(target, f'<metadata key="printer_model_id" value="{model_id}"/>', 1).encode("utf-8")

        tmp_path = plate_3mf.with_suffix(".patching.3mf")
        with zipfile.ZipFile(tmp_path, "w") as zout:
            for item in zin.infolist():
                data = updated_si if item.filename == "Metadata/slice_info.config" else zin.read(item.filename)
                zout.writestr(item, data)
    os.replace(tmp_path, plate_3mf)
    return True


def _format_duration(seconds: int | float) -> str:
    sec = int(round(float(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m}m {s}s"
    if m > 0:
        return f"{m}m {s}s"
    return f"{s}s"


def _parse_gcode_summary_and_bounds(gcode_text: str) -> dict[str, Any]:
    header_block_present = False
    executable_block_present = False
    executable_block_end_present = False
    has_g28_homing = False
    has_bambu_m1002 = False
    has_end_finish = False

    total_layers_header: int | None = None
    layer_change_markers = 0
    max_z_header: float | None = None
    est_time_human_header = ""
    filament_mm_header: list[float] = []
    filament_g_header: list[float] = []

    nozzle_setpoints: list[float] = []
    bed_setpoints: list[float] = []

    in_executable = False
    in_object_layers = False
    after_end_start = False

    positive_e_moves = 0
    positive_e_total = 0.0

    # Object printing extrusion coordinate bounds
    obj_min_x = obj_min_y = obj_min_z = float("inf")
    obj_max_x = obj_max_y = obj_max_z = float("-inf")
    # Overall travel bounds (including purge/wipe)
    all_min_x = all_min_y = all_min_z = float("inf")
    all_max_x = all_max_y = all_max_z = float("-inf")

    cur_x: float | None = None
    cur_y: float | None = None
    cur_z: float | None = None
    relative_e = True

    coord_re = re.compile(r"([XYZE])([-+]?\d*\.?\d+)")
    temp_s_re = re.compile(r"\bS([-+]?\d*\.?\d+)")

    for raw_line in gcode_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith(";"):
            if line == "; HEADER_BLOCK_START":
                header_block_present = True
            elif line == "; EXECUTABLE_BLOCK_START":
                executable_block_present = True
                in_executable = True
            elif line == "; EXECUTABLE_BLOCK_END":
                executable_block_end_present = True
                in_executable = False
            elif in_executable and (line.startswith("; LAYER_CHANGE") or line.startswith("; CHANGE_LAYER")):
                layer_change_markers += 1
                in_object_layers = True
            elif in_executable and in_object_layers and (
                "MACHINE_END_GCODE_START" in line
                or line.lower().startswith("; filament end gcode")
                or "printer finish" in line.lower()
            ):
                after_end_start = True
            elif line.startswith("; total layer number"):
                m = re.search(r":\s*(\d+)", line)
                if m:
                    total_layers_header = int(m.group(1))
            elif line.startswith("; max_z_height"):
                m = re.search(r":\s*([-+]?\d*\.?\d+)", line)
                if m:
                    max_z_header = float(m.group(1))
            elif "total estimated time:" in line:
                est_time_human_header = line.split("total estimated time:", 1)[1].strip().rstrip(";")
            elif line.startswith("; total filament length [mm]"):
                rhs = line.split(":", 1)[1].strip()
                filament_mm_header = [float(x) for x in rhs.split(",") if x.strip()]
            elif line.startswith("; total filament weight [g]"):
                rhs = line.split(":", 1)[1].strip()
                filament_g_header = [float(x) for x in rhs.split(",") if x.strip()]
            continue

        # Strip inline comment
        code = line.split(";", 1)[0].strip()
        if not code:
            continue

        cmd = code.split(None, 1)[0]
        if cmd == "M82":
            relative_e = False
        elif cmd == "M83":
            relative_e = True
        elif cmd == "G28":
            has_g28_homing = True
        elif cmd == "M1002":
            has_bambu_m1002 = True
        elif cmd in ("M18", "M84") or (cmd == "M73" and "P100" in code):
            has_end_finish = True
        elif cmd in ("M104", "M109"):
            ms = temp_s_re.search(code)
            if ms:
                nozzle_setpoints.append(float(ms.group(1)))
        elif cmd in ("M140", "M190"):
            ms = temp_s_re.search(code)
            if ms:
                bed_setpoints.append(float(ms.group(1)))
        elif cmd in ("G0", "G1", "G2", "G3"):
            params = {k: float(v) for k, v in coord_re.findall(code)}
            if "X" in params:
                cur_x = params["X"]
                all_min_x = min(all_min_x, cur_x)
                all_max_x = max(all_max_x, cur_x)
            if "Y" in params:
                cur_y = params["Y"]
                all_min_y = min(all_min_y, cur_y)
                all_max_y = max(all_max_y, cur_y)
            if "Z" in params:
                cur_z = params["Z"]
                all_min_z = min(all_min_z, cur_z)
                all_max_z = max(all_max_z, cur_z)

            e_val = params.get("E")
            if e_val is not None and e_val > 0 and relative_e:
                positive_e_moves += 1
                positive_e_total += e_val
                if in_object_layers and not after_end_start:
                    if cur_x is not None:
                        obj_min_x = min(obj_min_x, cur_x)
                        obj_max_x = max(obj_max_x, cur_x)
                    if cur_y is not None:
                        obj_min_y = min(obj_min_y, cur_y)
                        obj_max_y = max(obj_max_y, cur_y)
                    if cur_z is not None:
                        obj_min_z = min(obj_min_z, cur_z)
                        obj_max_z = max(obj_max_z, cur_z)

    # Active printing nozzle temperatures exclude cooldown (0) and Bambu pre-probe wipe standby (<=165 C)
    printing_nozzle_temps = sorted({round(t, 1) for t in nozzle_setpoints if t >= 170.0})
    nonzero_nozzle_temps = sorted({round(t, 1) for t in nozzle_setpoints if t > 0.0})
    nonzero_bed_temps = sorted({round(t, 1) for t in bed_setpoints if t > 0.0})
    all_bed_temps = sorted({round(t, 1) for t in bed_setpoints})

    return {
        "header_block_present": header_block_present,
        "executable_block_present": executable_block_present,
        "executable_block_end_present": executable_block_end_present,
        "has_g28_homing": has_g28_homing,
        "has_bambu_m1002": has_bambu_m1002,
        "has_end_finish": has_end_finish,
        "layer_count": total_layers_header or layer_change_markers,
        "layer_change_markers": layer_change_markers,
        "max_z_height_mm": max_z_header if max_z_header is not None else (round(obj_max_z, 3) if obj_max_z != float("-inf") else 0.0),
        "estimated_time_human_header": est_time_human_header,
        "filament_length_mm_header": round(sum(filament_mm_header), 2),
        "filament_weight_g_header": round(sum(filament_g_header), 2),
        "printing_nozzle_temps_c": printing_nozzle_temps,
        "all_nonzero_nozzle_temps_c": nonzero_nozzle_temps,
        "nonzero_bed_temps_c": nonzero_bed_temps,
        "all_bed_temps_c": all_bed_temps,
        "positive_extrusion_moves": positive_e_moves,
        "positive_extrusion_e_sum_mm": round(positive_e_total, 2),
        "object_extrusion_bounds_mm": (
            {
                "min": [round(obj_min_x, 3), round(obj_min_y, 3), round(obj_min_z, 3)],
                "max": [round(obj_max_x, 3), round(obj_max_y, 3), round(obj_max_z, 3)],
            }
            if obj_min_x != float("inf")
            else None
        ),
        "all_travel_bounds_mm": (
            {
                "min": [round(all_min_x, 3), round(all_min_y, 3), round(all_min_z, 3)],
                "max": [round(all_max_x, 3), round(all_max_y, 3), round(all_max_z, 3)],
            }
            if all_min_x != float("inf")
            else None
        ),
    }


@mcp.tool()
def orcaslicer_info() -> dict[str, Any]:
    """Report OrcaSlicer binary path, version, profile directory, and discovered Bambu Lab printer models."""
    installed = ORCASLICER_BIN.is_file()
    if not installed:
        return {
            "installed": False,
            "binary_path": str(ORCASLICER_BIN),
            "error": "OrcaSlicer binary not found at /Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer",
        }

    version = _get_orcaslicer_version()
    bbl = STORE.bbl
    models = STORE.models()

    inst_machines = sum(1 for e in bbl["machine"].values() if e["instantiation"] == "true")
    inst_processes = sum(1 for e in bbl["process"].values() if e["instantiation"] == "true")
    inst_filaments = sum(1 for e in bbl["filament"].values() if e["instantiation"] == "true")

    model_summaries = [
        {
            "name": m["name"],
            "id": m["id"],
            "model_id": m["model_id"],
            "family": m["family"],
            "nozzle_variants": m["variants"],
            "default_materials_count": len(m["default_materials"]),
        }
        for m in models
    ]

    h2d_models = [m["name"] for m in models if "H2D" in m["name"]]

    return {
        "installed": True,
        "binary_path": str(ORCASLICER_BIN),
        "version": version,
        "profiles_root": str(PROFILES_DIR),
        "bbl_profile_dir": str(BBL_DIR),
        "bbl_opc_bundle": str(BBL_OPC),
        "bbl_bundle_version": bbl["version"],
        "bbl_bundle_crc32": bbl["crc32"],
        "native_h2d_bundled": len(h2d_models) > 0,
        "h2d_models": h2d_models,
        "profile_counts": {
            "machine_total": len(bbl["machine"]),
            "machine_instantiated": inst_machines,
            "process_total": len(bbl["process"]),
            "process_instantiated": inst_processes,
            "filament_total": len(bbl["filament"]),
            "filament_instantiated": inst_filaments,
        },
        "discovered_bambu_models": model_summaries,
    }


@mcp.tool()
def list_bambu_profiles(
    printer: str = "",
    profile_type: str = "all",
    query: str = "",
    instantiated_only: bool = True,
    limit: int = 100,
) -> dict[str, Any]:
    """Search OrcaSlicer's BBL machine, process, and filament profiles.

    Args:
        printer: Optional printer filter keyword (e.g. 'P1S', 'H2D', 'X1C', 'A1'). Matches both preset names and compatible_printers.
        profile_type: One of 'all', 'machine', 'process', or 'filament'.
        query: Optional additional substring filter (e.g. 'PLA', '0.20mm', '0.4 nozzle').
        instantiated_only: When True (default), omits internal non-instantiable base templates.
        limit: Maximum profiles to return (default 100).
    """
    matches = STORE.search_profiles(
        printer=printer,
        profile_type=profile_type,
        query=query,
        instantiated_only=instantiated_only,
        limit=limit,
    )
    return {
        "printer_filter": printer,
        "profile_type": profile_type,
        "query": query,
        "instantiated_only": instantiated_only,
        "returned_count": len(matches),
        "limit": limit,
        "profiles": matches,
    }


@mcp.tool()
def inspect_mesh(file_path: str) -> dict[str, Any]:
    """Inspect an STL or 3MF file (dimensions in mm, bounding box, triangle count, plate/object count)."""
    p = Path(file_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Mesh file not found: {p}")

    suffix = p.suffix.lower()
    if suffix == ".stl":
        stats = _parse_stl_stats(p)
    elif suffix == ".3mf":
        stats = _parse_3mf_stats(p)
    else:
        raise ValueError(f"Unsupported mesh extension '{p.suffix}' (expected .stl or .3mf)")

    # Supplement with OrcaSlicer --inspect-mesh headless query
    orca_inspect: dict[str, Any] | None = None
    if ORCASLICER_BIN.is_file():
        with tempfile.TemporaryDirectory(prefix="orca_inspect_") as td:
            td_path = Path(td)
            datadir = td_path / "datadir"
            datadir.mkdir()
            logfile = td_path / "orca.log"
            res = subprocess.run(
                [
                    str(ORCASLICER_BIN),
                    "--logfile",
                    str(logfile),
                    "--datadir",
                    str(datadir),
                    "--inspect-mesh",
                    str(p),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if res.returncode == 0 and res.stdout.strip():
                try:
                    parsed = json.loads(res.stdout)
                    objs = parsed.get("objects", [])
                    orca_inspect = {
                        "orca_object_count": len(objs),
                        "objects": [
                            {
                                "name": o.get("name"),
                                "bbox_object": o.get("bbox_object"),
                                "bbox_world": o.get("bbox_world"),
                                "groundable_face_count": len(o.get("faces", [])),
                            }
                            for o in objs
                        ],
                    }
                except Exception:
                    orca_inspect = None

    return {
        "file_path": str(p),
        "file_size_bytes": p.stat().st_size,
        **stats,
        "orcaslicer_inspect": orca_inspect,
    }


@mcp.tool()
def slice_plate(
    input_files: list[str] | str,
    output_path: str,
    printer_profile: str = "Bambu Lab P1S 0.4 nozzle",
    process_profile: str = "",
    filament_profiles: list[str] | str = "",
    layer_height: float | None = None,
    sparse_infill_density: str | float | None = None,
    enable_support: bool | None = None,
    brim_type: str | bool | None = None,
    brim_width: float | None = None,
    wall_loops: int | None = None,
    orient: bool = True,
    arrange: bool = True,
    extra_overrides: dict[str, Any] | None = None,
    filament_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Slice one or more STL/3MF files with OrcaSlicer headless into a Bambu .gcode.3mf plate.

    Uses an isolated temporary --datadir so user GUI configurations are untouched.
    """
    if not ORCASLICER_BIN.is_file():
        raise RuntimeError(f"OrcaSlicer binary not found at {ORCASLICER_BIN}")

    in_list = [input_files] if isinstance(input_files, str) else list(input_files)
    if not in_list:
        raise ValueError("input_files must contain at least one STL or 3MF path")
    resolved_inputs: list[Path] = []
    for item in in_list:
        ip = Path(item).expanduser().resolve()
        if not ip.is_file():
            raise FileNotFoundError(f"Input mesh not found: {ip}")
        resolved_inputs.append(ip)

    out_p = Path(output_path).expanduser().resolve()
    if not out_p.name.endswith(".3mf"):
        out_p = out_p.with_name(out_p.name + ".gcode.3mf")
    out_p.parent.mkdir(parents=True, exist_ok=True)

    machine_cfg = STORE.resolve_preset("machine", printer_profile)
    resolved_printer_name = machine_cfg["name"]
    printer_model = machine_cfg.get("printer_model", "")
    model_id = STORE.model_id_for_printer_model(printer_model)

    chosen_process = process_profile.strip() if process_profile else STORE.pick_default_process(machine_cfg)
    process_cfg = STORE.resolve_preset("process", chosen_process)

    if isinstance(filament_profiles, str):
        fil_names = [f.strip() for f in filament_profiles.split(";") if f.strip()] if filament_profiles.strip() else []
    else:
        fil_names = [f.strip() for f in filament_profiles if f.strip()]
    if not fil_names:
        fil_names = [STORE.pick_default_filament(machine_cfg)]
    filament_cfgs = [STORE.resolve_preset("filament", fn) for fn in fil_names]

    # Apply optional process overrides
    applied_overrides: dict[str, Any] = {}
    if layer_height is not None:
        lh_str = f"{float(layer_height):g}"
        process_cfg["layer_height"] = lh_str
        applied_overrides["layer_height"] = lh_str
    if sparse_infill_density is not None:
        sid_str = str(sparse_infill_density).strip()
        if not sid_str.endswith("%"):
            sid_str = f"{float(sid_str):g}%"
        process_cfg["sparse_infill_density"] = sid_str
        applied_overrides["sparse_infill_density"] = sid_str
    if enable_support is not None:
        es_str = "1" if enable_support else "0"
        process_cfg["enable_support"] = es_str
        applied_overrides["enable_support"] = es_str
    if brim_type is not None:
        if isinstance(brim_type, bool):
            bt_str = "outer_only" if brim_type else "no_brim"
        else:
            bt_raw = str(brim_type).strip().lower()
            if bt_raw in ("true", "1", "yes", "on"):
                bt_str = "outer_only"
            elif bt_raw in ("false", "0", "no", "off", "none"):
                bt_str = "no_brim"
            else:
                bt_str = bt_raw
        process_cfg["brim_type"] = bt_str
        applied_overrides["brim_type"] = bt_str
    if brim_width is not None:
        bw_str = f"{float(brim_width):g}"
        process_cfg["brim_width"] = bw_str
        applied_overrides["brim_width"] = bw_str
    if wall_loops is not None:
        wl_str = str(int(wall_loops))
        process_cfg["wall_loops"] = wl_str
        applied_overrides["wall_loops"] = wl_str
    if extra_overrides:
        for k, v in extra_overrides.items():
            process_cfg[k] = v
            applied_overrides[k] = v
    if filament_overrides:
        for fcfg in filament_cfgs:
            for k, v in filament_overrides.items():
                fcfg[k] = v
                applied_overrides[f"filament.{k}"] = v

    with tempfile.TemporaryDirectory(prefix="orca_slice_") as td:
        td_path = Path(td)
        datadir = td_path / "datadir"
        datadir.mkdir()
        logfile = td_path / "orca_slice.log"

        machine_json = td_path / "machine.json"
        process_json = td_path / "process.json"
        machine_json.write_text(json.dumps(machine_cfg, indent=2), encoding="utf-8")
        process_json.write_text(json.dumps(process_cfg, indent=2), encoding="utf-8")

        fil_paths: list[str] = []
        for idx, fcfg in enumerate(filament_cfgs):
            fp = td_path / f"filament_{idx + 1}.json"
            fp.write_text(json.dumps(fcfg, indent=2), encoding="utf-8")
            fil_paths.append(str(fp))

        tmp_out_3mf = td_path / out_p.name
        cmd = [
            str(ORCASLICER_BIN),
            "--logfile",
            str(logfile),
            "--datadir",
            str(datadir),
            "--load-settings",
            f"{machine_json};{process_json}",
            "--load-filaments",
            ";".join(fil_paths),
            "--ensure-on-bed",
            "--orient",
            "1" if orient else "0",
            "--arrange",
            "1" if arrange else "0",
            "--slice",
            "0",
            "--export-statistics",
            "--export-3mf",
            str(tmp_out_3mf),
            *[str(ip) for ip in resolved_inputs],
        ]

        res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        log_tail = logfile.read_text(encoding="utf-8", errors="replace")[-2000:] if logfile.is_file() else ""

        if res.returncode != 0 or not tmp_out_3mf.is_file():
            raise RuntimeError(
                f"OrcaSlicer failed (exit {res.returncode}).\n"
                f"stdout: {res.stdout[-1000:]}\n"
                f"stderr: {res.stderr[-1000:]}\n"
                f"log_tail: {log_tail}"
            )

        patched_model_id = _patch_slice_info_model_id(tmp_out_3mf, model_id)
        shutil.copy2(tmp_out_3mf, out_p)

    # Parse output .gcode.3mf metadata
    with zipfile.ZipFile(out_p, "r") as zf:
        gcode_bytes = zf.read("Metadata/plate_1.gcode")
        gcode_md5_stored = zf.read("Metadata/plate_1.gcode.md5").decode("utf-8").strip().lower()
        gcode_md5_actual = hashlib.md5(gcode_bytes).hexdigest().lower()
        si_root = ET.fromstring(zf.read("Metadata/slice_info.config"))

        plate_el = si_root.find("plate")
        meta_map: dict[str, str] = {}
        fil_items: list[dict[str, Any]] = []
        if plate_el is not None:
            for m in plate_el.findall("metadata"):
                k = m.attrib.get("key", "")
                if k:
                    meta_map[k] = m.attrib.get("value", "")
            for fel in plate_el.findall("filament"):
                fil_items.append(dict(fel.attrib))

        stats_summary: dict[str, Any] = {}
        if "Metadata/plate_1.statistics.json" in zf.namelist():
            try:
                stats_summary = json.loads(zf.read("Metadata/plate_1.statistics.json")).get("summary", {})
            except Exception:
                stats_summary = {}

    gcode_parsed = _parse_gcode_summary_and_bounds(gcode_bytes.decode("utf-8", errors="replace"))
    pred_sec = float(meta_map.get("prediction", "0") or 0)
    weight_g = float(meta_map.get("weight", "0") or 0) or gcode_parsed["filament_weight_g_header"]
    fil_m = sum(float(f.get("used_m", "0") or 0) for f in fil_items)
    fil_mm = gcode_parsed["filament_length_mm_header"] or round(fil_m * 1000.0, 2)

    return {
        "status": "ok",
        "output_path": str(out_p),
        "file_size_bytes": out_p.stat().st_size,
        "inputs": [str(ip) for ip in resolved_inputs],
        "profiles_used": {
            "printer_profile": resolved_printer_name,
            "printer_model": printer_model,
            "printer_model_id": meta_map.get("printer_model_id", model_id),
            "printer_model_id_patched_from_opc": patched_model_id,
            "process_profile": process_cfg["name"],
            "filament_profiles": [fc["name"] for fc in filament_cfgs],
            "overrides": applied_overrides,
        },
        "slice_metrics": {
            "estimated_print_time_seconds": int(round(pred_sec)),
            "estimated_print_time_human": gcode_parsed["estimated_time_human_header"] or _format_duration(pred_sec),
            "filament_length_mm": fil_mm,
            "filament_length_m": round(fil_mm / 1000.0, 3),
            "filament_weight_g": round(weight_g, 2),
            "layer_count": gcode_parsed["layer_count"],
            "max_z_height_mm": gcode_parsed["max_z_height_mm"],
            "nozzle_temperatures_c": gcode_parsed["printing_nozzle_temps_c"],
            "bed_temperatures_c": gcode_parsed["nonzero_bed_temps_c"],
            "gcode_size_bytes": len(gcode_bytes),
            "gcode_md5": gcode_md5_actual,
            "gcode_md5_matches_manifest": gcode_md5_actual == gcode_md5_stored,
            "statistics_summary": stats_summary,
        },
        "slicer_execution": {
            "return_code": res.returncode,
            "stdout_summary": res.stdout.strip()[-500:],
            "stderr_summary": res.stderr.strip()[-500:],
        },
    }


def _resolve_build_volume_from_archive(
    zf: zipfile.ZipFile,
    printer_model_id: str,
    expected_printer: str = "",
) -> tuple[str, tuple[float, float, float]]:
    printer_model = ""
    printable_area: list[str] = []
    printable_height = 0.0

    if "Metadata/project_settings.config" in zf.namelist():
        try:
            proj = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8", errors="replace"))
            printer_model = str(proj.get("printer_model", "") or proj.get("printer_settings_id", ""))
            pa = proj.get("printable_area", [])
            if isinstance(pa, list):
                printable_area = [str(x) for x in pa]
            ph = proj.get("printable_height")
            if ph is not None:
                printable_height = float(ph)
        except Exception:
            pass

    if printable_area and printable_height > 0:
        xs: list[float] = []
        ys: list[float] = []
        for pt in printable_area:
            if "x" in pt:
                px, py = pt.split("x", 1)
                xs.append(float(px))
                ys.append(float(py))
        if xs and ys:
            # Note: P1S printable_height is 250 in OrcaSlicer preset, hardware max 256
            max_z = max(printable_height, BAMBU_BUILD_VOLUMES.get(printer_model_id, (0, 0, 0))[2])
            return (printer_model or printer_model_id, (max(xs), max(ys), max_z))

    for key in (printer_model_id, printer_model, expected_printer):
        if key and key in BAMBU_BUILD_VOLUMES:
            return (key, BAMBU_BUILD_VOLUMES[key])

    return (printer_model or printer_model_id or "Bambu Generic", (256.0, 256.0, 256.0))


@mcp.tool()
def verify_bambu_plate(plate_path: str, expected_printer: str = "") -> dict[str, Any]:
    """Validate a .gcode.3mf archive for Bambu Lab printability across all structural and safety checks."""
    p = Path(plate_path).expanduser().resolve()
    checks: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    if not p.is_file() or p.stat().st_size == 0:
        return {
            "valid": False,
            "plate_path": str(p),
            "errors": [f"File missing or empty: {p}"],
            "checks": {},
        }

    # 1. Valid ZIP archive & CRC check
    is_zip = zipfile.is_zipfile(p)
    if not is_zip:
        return {
            "valid": False,
            "plate_path": str(p),
            "errors": ["Not a valid ZIP/.3mf archive"],
            "checks": {"valid_zip": {"passed": False}},
        }

    with zipfile.ZipFile(p, "r") as zf:
        bad_member = zf.testzip()
        namelist = zf.namelist()
        checks["valid_zip"] = {
            "passed": bad_member is None,
            "entry_count": len(namelist),
            "corrupt_member": bad_member,
        }
        if bad_member is not None:
            errors.append(f"Corrupt ZIP member: {bad_member}")

        # 2. Non-empty Metadata/plate_1.gcode
        gcode_name = "Metadata/plate_1.gcode"
        if gcode_name not in namelist:
            alt = [n for n in namelist if re.match(r"^Metadata/plate_\d+\.gcode$", n)]
            if alt:
                gcode_name = alt[0]
        has_gcode = gcode_name in namelist
        gcode_bytes = zf.read(gcode_name) if has_gcode else b""
        checks["non_empty_gcode"] = {
            "passed": has_gcode and len(gcode_bytes) > 0,
            "member": gcode_name,
            "size_bytes": len(gcode_bytes),
        }
        if not (has_gcode and len(gcode_bytes) > 0):
            errors.append(f"Missing or empty {gcode_name}")

        # 3. MD5 checksum match
        md5_name = gcode_name + ".md5"
        has_md5 = md5_name in namelist
        stored_md5 = zf.read(md5_name).decode("utf-8", errors="replace").strip().lower() if has_md5 else ""
        actual_md5 = hashlib.md5(gcode_bytes).hexdigest().lower() if gcode_bytes else ""
        md5_ok = has_md5 and bool(stored_md5) and (stored_md5 == actual_md5)
        checks["md5_checksum_match"] = {
            "passed": md5_ok,
            "md5_member": md5_name,
            "stored_md5": stored_md5,
            "actual_md5": actual_md5,
        }
        if not md5_ok:
            errors.append(f"MD5 mismatch for {gcode_name}: stored='{stored_md5}' vs actual='{actual_md5}'")

        # 4. Metadata/slice_info.config parses cleanly + 5. printer & nozzle metadata
        si_name = "Metadata/slice_info.config"
        meta_map: dict[str, str] = {}
        fil_entries: list[dict[str, str]] = []
        si_ok = False
        if si_name in namelist:
            try:
                si_root = ET.fromstring(zf.read(si_name))
                plate_el = si_root.find("plate")
                if plate_el is not None:
                    for m in plate_el.findall("metadata"):
                        k = m.attrib.get("key", "")
                        if k:
                            meta_map[k] = m.attrib.get("value", "")
                    for fel in plate_el.findall("filament"):
                        fil_entries.append(dict(fel.attrib))
                    si_ok = True
            except Exception as exc:
                errors.append(f"Failed to parse {si_name}: {exc}")
        else:
            errors.append(f"Missing {si_name}")

        checks["slice_info_valid_xml"] = {
            "passed": si_ok,
            "metadata": meta_map,
            "filament_count": len(fil_entries),
        }

        proj_printer_model = ""
        if "Metadata/project_settings.config" in namelist:
            try:
                proj = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8", errors="replace"))
                proj_printer_model = str(proj.get("printer_model", "") or proj.get("printer_settings_id", ""))
            except Exception:
                pass

        printer_model_id = meta_map.get("printer_model_id", "")
        nozzle_diameters = meta_map.get("nozzle_diameters", "")
        printer_ident = printer_model_id or proj_printer_model
        meta_present_ok = bool(printer_ident) and bool(nozzle_diameters)
        if expected_printer:
            exp_low = expected_printer.strip().lower()
            hay = f"{printer_model_id} {proj_printer_model}".lower()
            if exp_low == "p1s":
                meta_present_ok = meta_present_ok and ("p1s" in hay or "c12" in hay)
            elif exp_low == "h2d":
                meta_present_ok = meta_present_ok and ("h2d" in hay or "o1d" in hay)
            else:
                meta_present_ok = meta_present_ok and (exp_low in hay)

        checks["printer_and_nozzle_metadata"] = {
            "passed": meta_present_ok,
            "printer_model_id": printer_model_id,
            "printer_model": proj_printer_model,
            "nozzle_diameters": nozzle_diameters,
            "expected_printer": expected_printer,
        }
        if not meta_present_ok:
            errors.append(
                f"Printer/nozzle metadata check failed: model_id='{printer_model_id}', "
                f"model='{proj_printer_model}', nozzle='{nozzle_diameters}', expected='{expected_printer}'"
            )

        resolved_printer_label, build_vol = _resolve_build_volume_from_archive(zf, printer_model_id, expected_printer)

    # Parse G-code body for checks 6, 7, 8, 9
    g_info = _parse_gcode_summary_and_bounds(gcode_bytes.decode("utf-8", errors="replace")) if gcode_bytes else {}

    # 6. Valid Bambu start/end G-code sections
    start_end_ok = bool(
        g_info
        and g_info["header_block_present"]
        and g_info["executable_block_present"]
        and g_info["executable_block_end_present"]
        and g_info["has_g28_homing"]
        and g_info["has_bambu_m1002"]
        and g_info["has_end_finish"]
    )
    checks["bambu_start_end_gcode"] = {
        "passed": start_end_ok,
        "header_block": g_info.get("header_block_present", False),
        "executable_block_start": g_info.get("executable_block_present", False),
        "executable_block_end": g_info.get("executable_block_end_present", False),
        "g28_homing": g_info.get("has_g28_homing", False),
        "bambu_m1002_markers": g_info.get("has_bambu_m1002", False),
        "end_finish_commands": g_info.get("has_end_finish", False),
    }
    if not start_end_ok:
        errors.append("Missing required Bambu start/end G-code blocks or machine markers")

    # 7. Positive extrusion / filament usage
    si_weight = float(meta_map.get("weight", "0") or 0)
    si_used_m = sum(float(f.get("used_m", "0") or 0) for f in fil_entries)
    pos_ext_ok = bool(
        g_info
        and g_info["positive_extrusion_moves"] > 0
        and g_info["positive_extrusion_e_sum_mm"] > 0
        and (si_weight > 0 or si_used_m > 0 or g_info["filament_length_mm_header"] > 0)
    )
    checks["positive_extrusion"] = {
        "passed": pos_ext_ok,
        "positive_extrusion_moves": g_info.get("positive_extrusion_moves", 0),
        "positive_extrusion_e_sum_mm": g_info.get("positive_extrusion_e_sum_mm", 0.0),
        "slice_info_weight_g": si_weight,
        "slice_info_used_m": round(si_used_m, 4),
    }
    if not pos_ext_ok:
        errors.append("Plate does not contain positive extrusion moves and filament usage")

    # 8. Sane nozzle (170-320 C) and bed (0-120 C) temperatures
    printing_noz = g_info.get("printing_nozzle_temps_c", [])
    all_nonzero_noz = g_info.get("all_nonzero_nozzle_temps_c", [])
    all_beds = g_info.get("all_bed_temps_c", [])
    noz_ok = bool(printing_noz) and all(170.0 <= t <= 320.0 for t in printing_noz) and all(t <= 320.0 for t in all_nonzero_noz)
    bed_ok = bool(all_beds) and all(0.0 <= t <= 120.0 for t in all_beds)
    checks["sane_temperatures"] = {
        "passed": noz_ok and bed_ok,
        "printing_nozzle_temps_c": printing_noz,
        "all_nonzero_nozzle_temps_c": all_nonzero_noz,
        "bed_temps_c": all_beds,
        "allowed_nozzle_range_c": [170.0, 320.0],
        "allowed_bed_range_c": [0.0, 120.0],
    }
    if not (noz_ok and bed_ok):
        errors.append(f"Temperature out of range: nozzle={printing_noz} (all={all_nonzero_noz}), bed={all_beds}")

    # 9. Motion coordinates within target Bambu printer build volume
    bx, by, bz = build_vol
    obj_bounds = g_info.get("object_extrusion_bounds_mm")
    eps = 0.5  # float rounding tolerance in mm
    bounds_ok = False
    if obj_bounds is not None:
        omin = obj_bounds["min"]
        omax = obj_bounds["max"]
        bounds_ok = (
            omin[0] >= -eps
            and omin[1] >= -eps
            and omin[2] >= -eps
            and omax[0] <= bx + eps
            and omax[1] <= by + eps
            and omax[2] <= bz + eps
        )
    checks["within_build_volume"] = {
        "passed": bounds_ok,
        "target_printer": resolved_printer_label,
        "build_volume_mm": [bx, by, bz],
        "object_extrusion_bounds_mm": obj_bounds,
        "all_travel_bounds_mm": g_info.get("all_travel_bounds_mm"),
    }
    if not bounds_ok:
        errors.append(f"Object extrusion coordinates {obj_bounds} exceed build volume {[bx, by, bz]} for {resolved_printer_label}")

    all_passed = len(errors) == 0 and all(c["passed"] for c in checks.values())
    return {
        "valid": all_passed,
        "plate_path": str(p),
        "file_size_bytes": p.stat().st_size,
        "errors": errors,
        "checks": checks,
    }


@mcp.tool()
def slice_non_planar_conical(
    input_file: str,
    output_path: str,
    printer_profile: str = "Bambu Lab H2D 0.4 nozzle",
    process_profile: str = "",
    filament_profiles: list[str] | str = "",
    cone_angle_deg: float = 18.0,
    layer_height: float | None = 0.16,
    enable_support: bool | None = True,
    brim_type: str | bool | None = False,
    brim_width: float | None = 0.0,
    wall_loops: int | None = 3,
    extra_overrides: dict[str, Any] | None = None,
    filament_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Perform 3-axis non-planar conical slicing (pre-warp -> OrcaSlicer -> G-code un-warp).

    Warps the STL by z' = z + tan(cone_angle_deg)*r (capped <= 22 deg for H2D shroud safety),
    slices with OrcaSlicer 2.5.3, and inverse-transforms G1 X/Y/Z/E moves back to physical curved Z.
    """
    src = Path(input_file).expanduser().resolve()
    if not src.is_file() or src.suffix.lower() != ".stl":
        raise ValueError(f"slice_non_planar_conical expects an existing binary/ASCII .stl, got {src}")
    out_p = Path(output_path).expanduser().resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="orca_conical_") as td:
        warped_stl = Path(td) / f"{src.stem}_conical_{cone_angle_deg:g}deg.stl"
        warp_meta = warp_stl_conical(src, warped_stl, cone_angle_deg=cone_angle_deg)
        res = slice_plate(
            input_files=str(warped_stl),
            output_path=str(out_p),
            printer_profile=printer_profile,
            process_profile=process_profile,
            filament_profiles=filament_profiles,
            layer_height=layer_height,
            enable_support=enable_support,
            brim_type=brim_type,
            brim_width=brim_width,
            wall_loops=wall_loops,
            orient=False,
            arrange=True,
            extra_overrides=extra_overrides,
            filament_overrides=filament_overrides,
        )
        unwarp_meta = unwarp_gcode_conical(out_p, warp_meta)
    res["non_planar_conical"] = {"warp": warp_meta, "unwarp": unwarp_meta}
    return res


if __name__ == "__main__":
    mcp.run(transport="stdio")
