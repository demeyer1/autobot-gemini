"""Multi-regime H2D ejection CAD assembly & 7-stage G-code synthesizer.

Supports:
  1. pla_sled_full               : 0.40 mm PLA sheet + SledWedge_Z20 + 4 gussets + 4x Z40 levers + Prime-Tower cutout
  2. pla_sled_half               : 0.40 mm PLA half-sheet + SledWedge_Z20 + 4 gussets + Prime-Tower cutout
  3. pla_sled_bvoh_zerotouch     : Full/Half PLA sled + 0.20 mm Layer-2 BVOH separation pads (parts elevated to Z=0.60)
  4. direct_pei_heated_tpu       : Direct PEI TPU (35 C print -> 95 C soak with fans OFF) + stepped gantry push
  5. direct_pei_thermal_shock_push : High-temp PC-ABS/ASA/PA-CF (60 C chamber -> VOC scrub -> M190 S24 cool-shock -> push)

Also synthesizes the matching Stock Non-Ejecting First-Article (1x) H2D configuration.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import trimesh
from scipy.spatial.transform import Rotation

from .material_db import MaterialSpec
from .plate_nester import NestingPlan

PRIMITIVES_DIR = Path(__file__).resolve().parents[2] / "resources" / "primitives"


@dataclass
class EjectionPartSpec:
    name: str
    role: str  # "part", "sled", "wedge", "gusset", "lever_front", "lever_rear", "stiffener", "tie_bar", "bvoh_pad", "negative_cutout"
    extruder: int  # 1-based Bambu extruder index (1=T0 PLA, 2=T1 Part, 3=T0 BVOH)
    filament_name: str
    mesh: trimesh.Trimesh
    is_negative: bool = False


@dataclass
class EjectionSynthesisResult:
    regime: str
    active_last_tool: str  # "T0" or "T1"
    delta_x_mm: float
    z_pla_max_mm: float
    z_part_max_mm: float
    max_layer_z_mm: float
    volumes: List[EjectionPartSpec]
    layer_change_gcode: str
    machine_end_gcode: str
    metadata: Dict[str, Any]


def _box_mesh(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> trimesh.Trimesh:
    ext = [x1 - x0, y1 - y0, z1 - z0]
    ctr = [0.5 * (x0 + x1), 0.5 * (y0 + y1), 0.5 * (z0 + z1)]
    m = trimesh.creation.box(extents=ext)
    m.apply_translation(ctr)
    return m


def _load_primitive(filename: str) -> trimesh.Trimesh:
    p = PRIMITIVES_DIR / filename
    if not p.is_file():
        raise FileNotFoundError(f"Missing canonical ejection primitive: {p}")
    return trimesh.load(str(p), force="mesh")


def choose_ejection_regime(mat: MaterialSpec, use_bvoh: bool, override: Optional[str] = None) -> str:
    if override and override != "auto":
        if "pla_sled" in override and mat.bed_temp_pei_c > 65:
            raise ValueError(
                f"Thermal incompatibility: '{override}' PLA release sled cannot run on {mat.key} "
                f"({mat.bed_temp_pei_c} C steady bed > PLA Tg {58} C)."
            )
        return override
    if mat.bed_temp_pei_c > 65:
        return "direct_pei_thermal_shock_push"
    if use_bvoh and "pla_sled_bvoh_zerotouch" in mat.compatible_ejection_regimes:
        return "pla_sled_bvoh_zerotouch"
    return mat.recommended_ejection_regime


def synthesize_layer_change_gcode(mat: MaterialSpec, regime: str, total_layers_est: int = 120) -> str:
    if "pla_sled" in regime:
        pre_cool_layer = max(10, total_layers_est - 12)
        return (
            ";======== H2D DfAM layer_change (PLA release sled) ========\n"
            "M73 L{layer_num+1}\n"
            "M991 S0 P{layer_num} ;notify layer change\n"
            "{if layer_num == 5}\n"
            "    M140 S45 ; drop bed from 50-55C anchor to 45C steady-state\n"
            "{endif}\n"
            f"{{if layer_num == {pre_cool_layer}}}\n"
            "    M140 S30 ; pre-cool before final layers to shorten M190 wait\n"
            "{endif}\n"
        )
    if regime == "direct_pei_thermal_shock_push":
        return (
            ";======== H2D DfAM layer_change (High-Temp Enclosure) ========\n"
            "M73 L{layer_num+1}\n"
            "M991 S0 P{layer_num}\n"
            "{if layer_num == 2}\n"
            f"    M140 S{mat.bed_temp_pei_c}\n"
            f"    M191 S{mat.chamber_temp_c}\n"
            "{endif}\n"
        )
    return (
        ";======== H2D DfAM layer_change ========\n"
        "M73 L{layer_num+1}\n"
        "M991 S0 P{layer_num}\n"
    )


def synthesize_ejection_gcode(
    mat: MaterialSpec,
    regime: str,
    nesting: NestingPlan,
    delta_x_mm: float,
    door_open_z: float = 317.0,
    door_close_z: float = 320.0,
) -> str:
    """Generate complete 7-stage Bambu Lab H2D self-ejection machine_end_gcode."""
    if regime == "first_article_no_eject":
        return (
            ";========== H2D First Article Stock End (No Auto-Eject) ==========\n"
            "M400 ; wait for buffer\n"
            "G92 E0\n"
            "G1 E-2 F1800\n"
            "G90\n"
            "G1 Z{max_layer_z + 10.0} F900\n"
            "M104 S0 T0\n"
            "M104 S0 T1\n"
            "M140 S0\n"
            "M106 S0\n"
            "M106 P2 S0\n"
            "M106 P3 S0\n"
            "G28 X Y\n"
            "M84\n"
        )

    dx = delta_x_mm
    park_x = 175.0 + dx
    sweeps = [x + dx for x in (310.0, 275.0, 215.0, 155.0, 95.0, 40.0)]

    lines: List[str] = [
        f";========== H2D 7-Stage Auto-Ejection ({regime}, dX={dx:+.1f}mm) ==========",
        "M1003 S0",
        "M73 P100 R0",
        "G392 S0 ; turn off nozzle clog detect",
        "M400 ; wait for buffer",
        "G92 E0",
        ";--- Stage 1: Pressure Relief & Silicone Hot/Cold Wipe ---",
        "G1 E1 F300",
        "G1 E-2 F1800",
        "G90",
        "G1 Z60 F1200",
        "G150.1 ; hot wipe 1",
        "G150.1 ; hot wipe 2",
        "M104 S0 T0",
        "M104 S0 T1",
        "G150.1 ; cold wipe 1",
        "G150.1 ; cold wipe 2",
    ]

    # Stage 2: Conditional VOC Carbon Scrub
    if mat.requires_enclosure_scrub:
        lines.extend([
            ";--- Stage 2: Carbon VOC Scrub (High-Temp Polymer) ---",
            "M145 P1 ; internal circulation",
            "M106 P6 S255 ; carbon filtration fan 300s",
            "G4 S300",
            "M145 P0 ; exhaust mode",
            "M106 P2 S255",
            "M106 P3 S255",
            "G4 S120",
        ])

    # Stage 3: Mechanical Front Door Open
    lines.extend([
        ";--- Stage 3: Mechanical Front Door Open ---",
        ";== begin open ==",
        "G90",
        "G1 Z255 F600",
        "G1 Z245 F600 ; settle Z backlash / reset pawl",
        "G1 Z255 F600",
        f"G1 Z{door_open_z:.1f} F600 ; depress bottom door-open latch",
        "G1 Z255 F600 ; clear actuator",
        ";== end open ==",
    ])

    # Stage 4: Thermal Release Conditioning
    if regime == "direct_pei_heated_tpu":
        lines.extend([
            ";--- Stage 4: Heated TPU Softening Release (95 C, Fans OFF) ---",
            "M106 S0",
            "M106 P2 S0",
            "M106 P3 S0",
            "M190 S95 ; soften bottom TPU layer for PEI release",
            "G4 S120 ; 120 s thermal soak",
            "M140 S0",
        ])
    else:
        cool_target = 21 if mat.bed_temp_pei_c >= 90 else 24
        blocks = 6 if cool_target == 21 else 12
        lines.extend([
            f";--- Stage 4: 4-Fan Blast & Hysteresis-Defeating M190 S{cool_target} Cool-Down ---",
            "M106 S255",
            "M106 P2 S255",
            "M106 P3 S255",
            "M106 P9 S255",
        ])
        for _ in range(blocks):
            for _ in range(5):
                lines.append(f"M190 S{cool_target}")
            lines.append("M400")
        lines.extend([
            "G4 S60 ; thermal contraction soak",
            "M140 S0",
        ])

    # Stage 5 & 6: Peel, Crowbar Levers, Stepped -Y Push, & Sweeps
    if "pla_sled" in regime and nesting.sled_bounds_mm is not None:
        sx0, sy0, sx1, sy1 = nesting.sled_bounds_mm
        sled_cx = 0.5 * (sx0 + sx1) + dx
        if nesting.layout_mode == "full":
            lines.extend([
                ";--- Stage 5: 4-Corner Z40 Crowbar Lever Peel (Full Plate) ---",
                f"G1 X{73.5+dx:.1f} Y60.0 Z28.0 F3000",
                f"G1 X{73.5+dx:.1f} Y34.0 Z18.5 F300",
                f"G1 X{73.5+dx:.1f} Y15.0 Z36.0 F300 ; FL lever peel",
                "G28 X Y",
                f"G1 X{273.5+dx:.1f} Y60.0 Z28.0 F3000",
                f"G1 X{273.5+dx:.1f} Y34.0 Z18.5 F300",
                f"G1 X{273.5+dx:.1f} Y15.0 Z36.0 F300 ; FR lever peel",
                "G28 X Y",
                f"G1 X{269.5+dx:.1f} Y287.0 Z28.0 F3000",
                f"G1 X{269.5+dx:.1f} Y262.0 Z36.0 F300 ; BR lever peel",
                "G28 X Y",
                f"G1 X{57.5+dx:.1f} Y287.0 Z28.0 F3000",
                f"G1 X{57.5+dx:.1f} Y262.0 Z36.0 F300 ; BL lever peel",
                "G28 X Y",
            ])
        lines.extend([
            ";--- Stage 6: Rear SledWedge_Z20 Mode-I Wavefront Peel & -Y Push ---",
            f"G1 X{sled_cx:.1f} Y{sy1+24.0:.1f} Z60.0 F3000",
            f"G1 X{sled_cx:.1f} Y{sy1+24.0:.1f} Z1.0 F1200",
            f"G1 Y{sy1+15.0:.1f} Z15.0 F300 ; engage undercut lip",
            f"G1 Y{sy1:.1f} Z45.0 F300 ; vertical Mode-I lift peel",
            f"G1 Y253.0 Z1.0 F1200",
            f"G1 Y240.0 Z12.0 F300",
            f"G1 Y200.0 Z1.0 F1200",
            f"G1 Y180.0 Z12.0 F300",
            ";--- Stepped -Y Sheet Push-Off ---",
            f"G1 X{sled_cx:.1f} Y290.0 Z1.0 F3000",
        ])
        for y_step in range(270, -1, -20):
            z_step = 1.0 + (290 - y_step) * (3.0 / 290.0)
            lines.append(f"G1 Y{y_step:.1f} Z{z_step:.2f} F1500")
        lines.extend([
            ";--- Rear-Left Prime-Tower Push Sweep ---",
            f"G1 X{46.0+dx:.1f} Y316.0 Z25.0 F4500",
            f"G1 X{46.0+dx:.1f} Y316.0 Z1.5 F1200",
            f"G1 X{46.0+dx:.1f} Y0.0 Z1.5 F2000 ; push rear-left prime tower out door",
            f"G1 X{46.0+dx:.1f} Y0.0 Z25.0 F3000",
        ])
    else:
        # Direct PEI push (Thermal Shock PC-ABS/ASA/PA-CF or Heated 95C TPU)
        lines.extend([
            ";--- Stage 5/6: Direct PEI Multi-Lane Part Push-Off ---",
            f"G1 Z10.0 F1200",
        ])
        # Push each column occupied by parts from rear to Y=0 at Z=1.5 mm
        col_xs = sorted({round(p.cx + dx, 1) for p in nesting.placements})
        if not col_xs:
            col_xs = [park_x]
        for cx in col_xs:
            lines.extend([
                f"G1 X{cx:.1f} Y305.0 Z15.0 F4500",
                f"G1 X{cx:.1f} Y305.0 Z1.5 F1200",
                f"G1 X{cx:.1f} Y0.0 Z1.5 F1500 ; push column out front door",
                f"G1 X{cx:.1f} Y0.0 Z25.0 F3000 ; lift for safe return",
            ])

    # Two banks of 6 clearing/fan sweeps
    lines.append(";--- 2x6 Clearing Sweeps ---")
    for bank in (1, 2):
        for sx in sweeps:
            lines.extend([
                f"G1 X{sx:.1f} Y300.0 Z25.0 F6000",
                f"G1 X{sx:.1f} Y300.0 Z2.0 F1800",
                f"G1 X{sx:.1f} Y0.0 Z2.0 F3000 ; bank {bank} lane sweep",
                f"G1 X{sx:.1f} Y0.0 Z25.0 F3000",
            ])

    # Stage 7: Mechanical Front Door Close & External Spool Retention
    lines.extend([
        ";--- Stage 7: Mechanical Front Door Close & External Spool Retention ---",
        ";==close==",
        "G1 Z255 F600",
        "G1 Z245 F600",
        "G1 Z255 F600",
        f"G1 Z{door_close_z-1.0:.1f} F600 ; stroke 1",
        "G1 Z305 F600",
        f"G1 Z{door_close_z-1.0:.1f} F600 ; stroke 2",
        "G1 Z305 F600",
        f"G1 Z{door_close_z-1.0:.1f} F600 ; stroke 3",
        "G1 Z305 F600",
        f"G1 Z{door_close_z:.1f} F600 ; magnetic latch over-stroke",
        "G1 Z45 F1800",
        "G28 X Y",
        ";=== Close Finished ===",
        "M106 S0",
        "M106 P2 S0",
        "M106 P3 S0",
        "M106 P6 S0",
        "M106 P9 S0",
        f"G1 X{park_x:.1f} Y280.0 Z45.0 F3000",
        "; Keep External Spool loaded across unmanned loop:",
        ";M620 S65535",
        ";T65535",
        ";G150.2",
        ";M621 S65535",
        "M84",
    ])
    return "\n".join(lines) + "\n"


def build_ejection_assembly(
    part_mesh: trimesh.Trimesh,
    mat: MaterialSpec,
    nesting: NestingPlan,
    regime: str,
    use_bvoh: bool = False,
    orient_euler_deg: Optional[List[float]] = None,
) -> EjectionSynthesisResult:
    """Assemble oriented parts + PLA sled/levers/wedges + BVOH pads into H2D bed coordinates."""
    # Orient part mesh and ground Z_min to 0
    base_mesh = part_mesh.copy()
    if orient_euler_deg and any(abs(a) > 1e-6 for a in orient_euler_deg):
        rot = Rotation.from_euler("xyz", orient_euler_deg, degrees=True)
        base_mesh.vertices = rot.apply(base_mesh.vertices)
    # Center XY at (0, 0) and ground Z=0
    bmin, bmax = base_mesh.bounds
    base_mesh.apply_translation([
        -0.5 * (bmin[0] + bmax[0]),
        -0.5 * (bmin[1] + bmax[1]),
        -bmin[2],
    ])
    part_dims = base_mesh.bounds[1] - base_mesh.bounds[0]
    part_h = float(part_dims[2])

    volumes: List[EjectionPartSpec] = []
    # Extruder indices:
    # - Single-material first article OR direct-PEI without PLA sled/BVOH: Extruder 1 (T0) cleanly avoids unused filament slots
    uses_pla_carrier = ("pla_sled" in regime and nesting.sled_bounds_mm is not None)
    part_extruder = 1 if (not uses_pla_carrier and not use_bvoh) else 2

    z_offset = 0.0
    z_pla_max = 0.0

    if "pla_sled" in regime and nesting.sled_bounds_mm is not None:
        sx0, sy0, sx1, sy1 = nesting.sled_bounds_mm
        sled_cx = 0.5 * (sx0 + sx1)
        sled_mesh = _box_mesh(sx0, sy0, 0.0, sx1, sy1, 0.40)
        volumes.append(EjectionPartSpec("PLA_Release_Sled_040", "sled", 1, "PLA", sled_mesh))
        z_pla_max = max(z_pla_max, 0.40)

        # Prime tower negative cutout preserving >= 4.5 mm rear PLA strap
        if nesting.prime_tower_cutout_mm is not None:
            cx0, cy0, cx1, cy1 = nesting.prime_tower_cutout_mm
            cut_mesh = _box_mesh(cx0, cy0, -0.05, cx1, cy1, 0.55)
            volumes.append(EjectionPartSpec("PrimeTower_Negative_Window", "negative_cutout", 1, "PLA", cut_mesh, is_negative=True))

        # Rear SledWedge_Z20 + 4x AntennaWedgeTriangle gussets (ALWAYS PLA on T0!)
        wedge = _load_primitive("SledWedge_Z20.stl")
        wedge.apply_translation([sled_cx, sy1 - 3.08, 0.0])
        volumes.append(EjectionPartSpec("SledWedge_Z20_PLA", "wedge", 1, "PLA", wedge))
        z_pla_max = max(z_pla_max, 20.0)

        gusset_proto = _load_primitive("AntennaWedgeTriangle.stl")
        for gx in (sled_cx - 48.0, sled_cx - 16.0, sled_cx + 16.0, sled_cx + 48.0):
            gm = gusset_proto.copy()
            gm.apply_translation([gx, sy1 - 15.88, 0.0])
            volumes.append(EjectionPartSpec(f"AntennaWedgeTriangle_{gx:.0f}", "gusset", 1, "PLA", gm))

        if nesting.layout_mode == "full":
            fl_proto = _load_primitive("AntennaLever_Front_Z40.stl")
            rl_proto = _load_primitive("SledLever_Rear_Z40.stl")
            for lx in (73.5, 273.5):
                fl = fl_proto.copy()
                fl.apply_translation([lx, 0.24, 0.0])
                volumes.append(EjectionPartSpec(f"AntennaLever_Front_Z40_{lx:.0f}", "lever_front", 1, "PLA", fl))
                stiff = _box_mesh(lx - 8.0, 10.5, 0.40, lx + 8.0, 55.5, 1.40)
                volumes.append(EjectionPartSpec(f"FrontStiffener_{lx:.0f}", "stiffener", 1, "PLA", stiff))
            tie = _box_mesh(55.0, 8.3, 0.40, 292.0, 10.3, 1.00)
            volumes.append(EjectionPartSpec("FrontTieBar_PLA", "tie_bar", 1, "PLA", tie))
            for rx in (57.5, 269.5):
                rl = rl_proto.copy()
                rl.apply_translation([rx, sy1 - 41.72, 0.0])
                volumes.append(EjectionPartSpec(f"SledLever_Rear_Z40_{rx:.0f}", "lever_rear", 1, "PLA", rl))
            z_pla_max = max(z_pla_max, 40.0)

        if regime == "pla_sled_bvoh_zerotouch" or use_bvoh:
            z_offset = 0.60
        else:
            z_offset = 0.40

    # Place parts + optional Layer-2 BVOH separation pads
    for pl in nesting.placements:
        pm = base_mesh.copy()
        if abs(pl.rotation_z_deg) > 1e-6:
            pm.vertices = Rotation.from_euler("z", pl.rotation_z_deg, degrees=True).apply(pm.vertices)
        pm.apply_translation([pl.cx, pl.cy, z_offset])
        volumes.append(EjectionPartSpec(f"Part_{pl.index:03d}_{mat.key}", "part", part_extruder, mat.key, pm))

        if regime == "pla_sled_bvoh_zerotouch" and "pla_sled" in regime:
            pw = (pl.bbox_max_x - pl.bbox_min_x) + 2.0
            pd = (pl.bbox_max_y - pl.bbox_min_y) + 2.0
            pad = _box_mesh(pl.cx - 0.5 * pw, pl.cy - 0.5 * pd, 0.40, pl.cx + 0.5 * pw, pl.cy + 0.5 * pd, 0.60)
            volumes.append(EjectionPartSpec(f"BVOH_Pad_{pl.index:03d}", "bvoh_pad", 3, "BVOH", pad))

    z_part_max = round(z_offset + part_h, 3)
    max_layer_z = max(z_pla_max, z_part_max)

    # Mandatory Active-Nozzle Kinematic Law: dX = +25.0 mm when T1 finishes strictly higher than T0 PLA
    if part_extruder == 2 and z_part_max > z_pla_max + 0.05:
        active_last_tool = "T1"
        delta_x = 25.0
    else:
        active_last_tool = "T0"
        delta_x = 0.0

    layer_gcode = synthesize_layer_change_gcode(mat, regime, total_layers_est=max(20, int(round(max_layer_z / 0.20))))
    end_gcode = synthesize_ejection_gcode(mat, regime, nesting, delta_x)

    return EjectionSynthesisResult(
        regime=regime,
        active_last_tool=active_last_tool,
        delta_x_mm=delta_x,
        z_pla_max_mm=round(z_pla_max, 3),
        z_part_max_mm=round(z_part_max, 3),
        max_layer_z_mm=round(max_layer_z, 3),
        volumes=volumes,
        layer_change_gcode=layer_gcode,
        machine_end_gcode=end_gcode,
        metadata={
            "part_count": len(nesting.placements),
            "z_offset_mm": z_offset,
            "use_bvoh": use_bvoh,
            "part_extruder": part_extruder,
        },
    )
