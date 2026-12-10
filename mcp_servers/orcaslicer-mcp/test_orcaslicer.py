"""Hermetic offline unit tests for orcaslicer-mcp (no GUI or OrcaSlicer.app required)."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from conical_slicer import (
    read_stl_triangles,
    subdivide_triangles_watertight,
    unwarp_gcode_conical,
    warp_stl_conical,
    write_binary_stl,
)
from server import _parse_3mf_stats, _parse_stl_stats, verify_bambu_plate


def _make_unit_cube_tris(size: float = 10.0):
    s = size
    v = [
        (0.0, 0.0, 0.0),
        (s, 0.0, 0.0),
        (s, s, 0.0),
        (0.0, s, 0.0),
        (0.0, 0.0, s),
        (s, 0.0, s),
        (s, s, s),
        (0.0, s, s),
    ]
    idx = [
        (0, 2, 1), (0, 3, 2),
        (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4),
        (2, 3, 7), (2, 7, 6),
        (0, 4, 7), (0, 7, 3),
        (1, 2, 6), (1, 6, 5),
    ]
    return [(v[a], v[b], v[c]) for a, b, c in idx]


def test_binary_and_ascii_stl_stats(tmp_path: Path):
    tris = _make_unit_cube_tris(20.0)
    bin_stl = tmp_path / "cube_bin.stl"
    write_binary_stl(tris, bin_stl)
    stats_bin = _parse_stl_stats(bin_stl)
    assert stats_bin["format"] == "STL (binary)"
    assert stats_bin["triangle_count"] == 12
    assert stats_bin["dimensions_mm"] == {"x": 20.0, "y": 20.0, "z": 20.0}

    ascii_lines = ["solid cube"]
    for v0, v1, v2 in tris:
        ascii_lines.append("  facet normal 0 0 1")
        ascii_lines.append("    outer loop")
        for vx, vy, vz in (v0, v1, v2):
            ascii_lines.append(f"      vertex {vx} {vy} {vz}")
        ascii_lines.append("    endloop")
        ascii_lines.append("  endfacet")
    ascii_lines.append("endsolid cube")
    asc_stl = tmp_path / "cube_ascii.stl"
    asc_stl.write_text("\n".join(ascii_lines) + "\n", encoding="utf-8")
    stats_asc = _parse_stl_stats(asc_stl)
    assert stats_asc["format"] == "STL (ASCII)"
    assert stats_asc["triangle_count"] == 12
    assert stats_asc["dimensions_mm"] == {"x": 20.0, "y": 20.0, "z": 20.0}


def test_conical_warp_and_volumetric_unwarp(tmp_path: Path):
    src_stl = tmp_path / "src.stl"
    warped_stl = tmp_path / "warped.stl"
    write_binary_stl(_make_unit_cube_tris(16.0), src_stl)

    with pytest.raises(ValueError):
        warp_stl_conical(src_stl, warped_stl, cone_angle_deg=28.0)

    meta = warp_stl_conical(src_stl, warped_stl, cone_angle_deg=18.0)
    assert meta["src_triangles"] == 12
    assert meta["subdivided_triangles"] == 48
    warped_tris = read_stl_triangles(warped_stl)
    assert len(warped_tris) == 48
    sub2 = subdivide_triangles_watertight(warped_tris, passes=1)
    assert len(sub2) == 192

    # Build a synthetic .gcode.3mf and verify unwarp preserves MD5 and scales E cleanly
    gcode = (
        "; HEADER_BLOCK_START\n"
        "; total layer number: 2\n"
        "; HEADER_BLOCK_END\n"
        "; EXECUTABLE_BLOCK_START\n"
        "M83\n"
        "G28\n"
        "M1002 gcode_claim_action : 0\n"
        "M104 S220\n"
        "M140 S55\n"
        "; CHANGE_LAYER\n"
        "G1 X167.0 Y152.0 Z2.50 F3000\n"
        "G1 X183.0 Y152.0 Z2.50 E0.80000 F1800\n"
        "G1 X183.0 Y168.0 Z2.50 E0.80000 F1800\n"
        "; EXECUTABLE_BLOCK_END\n"
        "M84\n"
    ).encode("utf-8")
    md5_hex = hashlib.md5(gcode).hexdigest()
    plate_3mf = tmp_path / "test.gcode.3mf"
    slice_info = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<config><plate>'
        '<metadata key="index" value="1"/>'
        '<metadata key="printer_model_id" value="O1D"/>'
        '<metadata key="nozzle_diameters" value="0.4,0.4"/>'
        '<metadata key="weight" value="2.5"/>'
        '<filament id="1" type="PLA" used_m="0.82" used_g="2.5"/>'
        '</plate></config>'
    )
    proj_cfg = json.dumps({
        "printer_model": "Bambu Lab H2D",
        "printable_area": ["0x0", "350x0", "350x320", "0x320"],
        "printable_height": "325",
    })
    with zipfile.ZipFile(plate_3mf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Metadata/plate_1.gcode", gcode)
        zf.writestr("Metadata/plate_1.gcode.md5", md5_hex)
        zf.writestr("Metadata/slice_info.config", slice_info)
        zf.writestr("Metadata/project_settings.config", proj_cfg)

    unwarp_res = unwarp_gcode_conical(plate_3mf, meta, step_mm=1.0)
    assert unwarp_res["shroud_collisions_count"] == 0
    assert unwarp_res["max_local_slope_deg"] <= 22.5
    assert unwarp_res["e_phys_sum_mm"] > 0

    ver = verify_bambu_plate(str(plate_3mf), expected_printer="H2D")
    assert ver["valid"] is True, ver["errors"]


def test_verify_bambu_plate_detects_out_of_bounds_and_bad_md5(tmp_path: Path):
    bad_3mf = tmp_path / "bad.gcode.3mf"
    gcode = (
        "; HEADER_BLOCK_START\n; EXECUTABLE_BLOCK_START\n"
        "M83\nG28\nM1002\nM104 S220\nM140 S55\n"
        "; LAYER_CHANGE\n"
        "G1 X420.0 Y160.0 Z0.2 E1.2 F1200\n"
        "; EXECUTABLE_BLOCK_END\nM84\n"
    ).encode("utf-8")
    slice_info = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<config><plate>'
        '<metadata key="printer_model_id" value="C12"/>'
        '<metadata key="nozzle_diameters" value="0.4"/>'
        '<metadata key="weight" value="1.0"/>'
        '</plate></config>'
    )
    with zipfile.ZipFile(bad_3mf, "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", gcode)
        zf.writestr("Metadata/plate_1.gcode.md5", "0000badmd5")
        zf.writestr("Metadata/slice_info.config", slice_info)

    res = verify_bambu_plate(str(bad_3mf), expected_printer="P1S")
    assert res["valid"] is False
    assert res["checks"]["md5_checksum_match"]["passed"] is False
    assert res["checks"]["within_build_volume"]["passed"] is False


def test_parse_3mf_stats(tmp_path: Path):
    sample_3mf = tmp_path / "sample.3mf"
    model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        '<resources><object id="1" type="model"><mesh>'
        '<vertices>'
        '<vertex x="0" y="0" z="0"/><vertex x="12" y="0" z="0"/>'
        '<vertex x="12" y="8" z="0"/><vertex x="0" y="0" z="5"/>'
        '</vertices>'
        '<triangles><triangle v1="0" v2="1" v3="2"/><triangle v1="0" v2="1" v3="3"/></triangles>'
        '</mesh></object></resources>'
        '<build><item objectid="1"/></build>'
        '</model>'
    )
    with zipfile.ZipFile(sample_3mf, "w") as zf:
        zf.writestr("3D/3dmodel.model", model_xml)
    st = _parse_3mf_stats(sample_3mf)
    assert st["format"] == "3MF"
    assert st["triangle_count"] == 2
    assert st["dimensions_mm"] == {"x": 12.0, "y": 8.0, "z": 5.0}
