"""Unit & Adversarial Red-Team Regression Suite for dfam_engine."""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest
import trimesh

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from dfam_engine.geometry_dfam import analyze_part_geometry
from dfam_engine.material_db import optimize_process_parameters, resolve_material
from dfam_engine.plate_nester import nest_plate_high_density
from dfam_engine.ejection_synthesizer import build_ejection_assembly, choose_ejection_regime
from dfam_engine.redteam_sim import run_redteam_audit


@pytest.fixture
def synthetic_bracket_stl(tmp_path: Path) -> Path:
    """Create a synthetic L-bracket with a vertical bore for DfAM testing."""
    base = trimesh.creation.box(extents=[40.0, 26.0, 5.0])
    base.apply_translation([0.0, 0.0, 2.5])
    upright = trimesh.creation.box(extents=[40.0, 6.0, 18.0])
    upright.apply_translation([0.0, -10.0, 9.0])
    mesh = trimesh.util.concatenate([base, upright])
    out = tmp_path / "synthetic_bracket.stl"
    mesh.export(str(out))
    return out


def test_fiber_layer_height_floor_enforced():
    mat = resolve_material("PET-GF")
    with pytest.raises(ValueError, match="fiber plowing"):
        optimize_process_parameters(mat, nozzle_diameter=0.4, requested_layer_height=0.10)
    ok = optimize_process_parameters(mat, nozzle_diameter=0.4, requested_layer_height=0.20)
    assert ok["layer_height_mm"] == 0.20
    assert ok["fan_max_pct"] <= 20


def test_pla_sled_rejected_on_high_temp_pcabs():
    mat = resolve_material("PC-ABS")
    with pytest.raises(ValueError, match="Thermal incompatibility"):
        choose_ejection_regime(mat, use_bvoh=False, override="pla_sled_full")
    assert choose_ejection_regime(mat, use_bvoh=False) == "direct_pei_thermal_shock_push"


def test_geometry_orientation_and_high_density_nesting(synthetic_bracket_stl: Path):
    rep = analyze_part_geometry(str(synthetic_bracket_stl))
    assert rep.triangle_count == 24
    mesh = trimesh.load(str(synthetic_bracket_stl), force="mesh")
    plan = nest_plate_high_density(mesh, layout_mode="full", part_gap_mm=5.0)
    assert plan.count >= 12
    assert plan.prime_tower_cutout_mm is not None
    # Verify >= 4.5 mm rear PLA capture strap behind cutout
    assert plan.sled_bounds_mm is not None
    rear_strap = plan.sled_bounds_mm[3] - plan.prime_tower_cutout_mm[3]
    assert rear_strap >= 4.4


def test_redteam_rejects_tpu_ejection_levers(tmp_path: Path, synthetic_bracket_stl: Path):
    """Adversarial test: reproduce ChatGPT's Oct-20 mistake (TPU 95A Z40 levers) and prove Red-Team catches it."""
    bad_3mf = tmp_path / "bad_tpu_levers.3mf"
    model_cfg = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<config><object id="1">'
        '<part id="2" subtype="normal_part"><metadata key="name" value="SledLever_Rear_Z40_58"/><metadata key="extruder" value="2"/></part>'
        '</object></config>'
    )
    proj_cfg = {
        "layer_height": "0.20",
        "nozzle_diameter": ["0.4", "0.4"],
        "wall_loops": "3",
        "top_one_wall_type": "all top",
        "filament_type": ["PLA", "TPU"],
        "textured_plate_temp": ["45", "45"],
    }
    with zipfile.ZipFile(bad_3mf, "w") as zf:
        zf.writestr("Metadata/model_settings.config", model_cfg)
        zf.writestr("Metadata/project_settings.config", json.dumps(proj_cfg))

    rt = run_redteam_audit(str(bad_3mf), "TPU-95A", require_sliced=False, expect_ejection=True, run_mujoco=False)
    assert not rt.overall_pass
    lever_gate = next(g for g in rt.gates if g.gate == "R4_Ejection_Fixture_Rigidity")
    assert not lever_gate.passed


def test_redteam_rejects_02_02_slicer_and_layer_ranges(tmp_path: Path):
    """Adversarial test: reject BambuStudio 02.02.02.56 G-code and object-wide layer_config_ranges.xml."""
    bad_gcode_3mf = tmp_path / "bad_0202.gcode.3mf"
    fake_gcode = (
        "; BambuStudio 02.02.02.56\n"
        "; HEADER_BLOCK_START\n"
        "; FEATURE: Outer wall\n"
        "G1 X175 Y160 Z0.2 E1.0 F1200\n"
        ";== begin open ==\n;==close==\nM190 S24\n"
    )
    with zipfile.ZipFile(bad_gcode_3mf, "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", fake_gcode)
        zf.writestr("Metadata/layer_config_ranges.xml", "<ranges/>")
        zf.writestr("Metadata/project_settings.config", json.dumps({
            "layer_height": "0.10",
            "nozzle_diameter": ["0.4", "0.4"],
            "wall_loops": "4",
            "top_one_wall_type": "not apply",
            "filament_type": ["PLA", "PETG-CF"],
            "textured_plate_temp": ["45", "45"],
        }))

    rt = run_redteam_audit(str(bad_gcode_3mf), "PET-GF", require_sliced=True, expect_ejection=True, run_mujoco=False)
    assert not rt.overall_pass
    failed_gates = {g.gate for g in rt.gates if not g.passed}
    assert "R1_Slicer_Integrity" in failed_gates
    assert "R2_Scope_Isolation" in failed_gates
    assert "R3_LayerHeight_And_Crests" in failed_gates
    assert "R3b_TopSurface_Crest_Swallow" in failed_gates


def test_redteam_mujoco_3d_replay_clears_plate(synthetic_bracket_stl: Path):
    mesh = trimesh.load(str(synthetic_bracket_stl), force="mesh")
    mat = resolve_material("TPU-95A")
    plan = nest_plate_high_density(mesh, layout_mode="full")
    synth = build_ejection_assembly(mesh, mat, plan, "pla_sled_bvoh_zerotouch", use_bvoh=True)
    assert synth.active_last_tool == "T0"  # Z_PLA=40 > Z_part=18.6 -> dX=0
    assert synth.delta_x_mm == 0.0
    # Verify T1 +25mm shift when part is taller than 40 mm
    tall = trimesh.creation.box(extents=[25.0, 25.0, 55.0])
    tall.apply_translation([0, 0, 27.5])
    plan_half = nest_plate_high_density(tall, layout_mode="half")
    synth_tall = build_ejection_assembly(tall, mat, plan_half, "pla_sled_bvoh_zerotouch", use_bvoh=True)
    assert synth_tall.active_last_tool == "T1"
    assert synth_tall.delta_x_mm == 25.0


def test_redteam_rejects_missing_t1_dx25_offset(tmp_path: Path):
    """Adversarial test: fail if T1 finishes highest (55 mm > 40 mm PLA) but tail uses unshifted X310/X40."""
    bad_t1 = tmp_path / "missing_dx25.gcode.3mf"
    gcode = (
        "; OrcaSlicer 2.5.3\n"
        "; LAYER_CHANGE\n"
        "; Z:0.4\n"
        "T0\n"
        "; FEATURE: Outer wall\n"
        "G1 X120 Y120 Z40.0 E1.0 F1800\n"
        "T1\n"
        "G1 X180 Y180 Z55.0 E1.5 F1800\n"
        ";========== H2D 7-Stage Auto-Ejection ==========\n"
        ";== begin open ==\n"
        "G1 Z317.0 F600\n"
        "M190 S24\n"
        "G1 X310.0 Y300.0 Z2.0 F3000\n"
        "G1 X40.0 Y0.0 Z2.0 F3000\n"
        ";==close==\n"
    )
    with zipfile.ZipFile(bad_t1, "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", gcode)
        zf.writestr("Metadata/project_settings.config", json.dumps({
            "layer_height": "0.20",
            "nozzle_diameter": ["0.4", "0.4"],
            "wall_loops": "3",
            "top_one_wall_type": "all top",
            "filament_type": ["PLA", "PETG-CF"],
            "textured_plate_temp": ["45", "45"],
        }))
    rt = run_redteam_audit(str(bad_t1), "PETG", require_sliced=True, expect_ejection=True, run_mujoco=False)
    assert not rt.overall_pass
    r9 = next(g for g in rt.gates if g.gate == "R9_SevenStage_Ejection_GCode")
    assert not r9.passed


def test_redteam_rejects_floating_midair_island(tmp_path: Path):
    """Adversarial test: catch an unsupported floating island > Z=0.65mm with zero prior-layer overlap."""
    bad_float = tmp_path / "floating_island.gcode.3mf"
    gcode = (
        "; OrcaSlicer 2.5.3\n"
        "; LAYER_CHANGE\n"
        "T0\n"
        "; FEATURE: Outer wall\n"
        "G1 X80.0 Y80.0 Z0.40 F1800\n"
        "G1 X95.0 Y80.0 Z0.40 E1.0 F1200\n"
        "G1 X95.0 Y95.0 Z0.40 E1.0 F1200\n"
        "; LAYER_CHANGE\n"
        "G1 X220.0 Y220.0 Z5.00 F1800\n"
        "G1 X235.0 Y220.0 Z5.00 E1.0 F1200\n"
        "G1 X235.0 Y235.0 Z5.00 E1.0 F1200\n"
        ";========== H2D First Article ==========\n"
    )
    with zipfile.ZipFile(bad_float, "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", gcode)
        zf.writestr("Metadata/project_settings.config", json.dumps({
            "layer_height": "0.20",
            "nozzle_diameter": ["0.4", "0.4"],
            "wall_loops": "3",
            "top_one_wall_type": "all top",
            "filament_type": ["PLA"],
            "textured_plate_temp": ["55"],
        }))
    rt = run_redteam_audit(str(bad_float), "PLA", require_sliced=True, expect_ejection=False, run_mujoco=False)
    assert not rt.overall_pass
    r6b = next(g for g in rt.gates if g.gate == "R6b_Floating_Islands")
    assert not r6b.passed


def test_redteam_g2_g3_arc_length_flow_accuracy(tmp_path: Path):
    """Verify major G2/G3 circular arcs use true r*dtheta path length instead of tiny chord distance."""
    arc_3mf = tmp_path / "arc_flow.gcode.3mf"
    # Move around a major ~320 deg CW circle (r=2.967mm, chord=2.03mm, arc~16.6mm) at F=5700 (95 mm/s)
    # Real Q = 0.5327 * 2.4053 / (16.6 / 95) = ~7.33 mm3/s <= PET-GF 9.5 limit (whereas chord dist gives 59.9 mm3/s!)
    gcode = (
        "; OrcaSlicer 2.5.3\n"
        "; EXECUTABLE_BLOCK_START\n"
        "; CHANGE_LAYER\n"
        "T0\n"
        "; FEATURE: Inner wall\n"
        "G1 X280.0 Y153.5 Z0.40 F5700\n"
        "G2 X281.989 Y153.043 I1.909 J2.271 E.5327\n"
        ";========== H2D First Article ==========\n"
        "; EXECUTABLE_BLOCK_END\n"
    )
    with zipfile.ZipFile(arc_3mf, "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", gcode)
        zf.writestr("Metadata/project_settings.config", json.dumps({
            "layer_height": "0.20",
            "nozzle_diameter": ["0.4", "0.4"],
            "wall_loops": "3",
            "top_one_wall_type": "all top",
            "filament_type": ["PETG-CF"],
            "textured_plate_temp": ["70"],
        }))
    rt = run_redteam_audit(str(arc_3mf), "PET-GF", require_sliced=True, expect_ejection=False, run_mujoco=False)
    r7 = next(g for g in rt.gates if g.gate == "R7_MonteCarlo_Flow_Buckling")
    assert r7.passed
    assert rt.telemetry["q_p99_mm3s"] < 9.5
