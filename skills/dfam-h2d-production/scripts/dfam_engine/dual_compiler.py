"""Parallel Dual-Deliverable Compiler for Bambu Lab H2D (.3mf + headless OrcaSlicer .gcode.3mf).

Builds in parallel:
  1. Singular Non-Ejecting First Article: <Part>_H2D_FirstArticle_1x_NoEject.3mf & .gcode.3mf
  2. High-Density Self-Ejecting Plate:  <Part>_H2D_HighDensity_AutoEject_<Nx>.3mf & .gcode.3mf
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import trimesh
from scipy.spatial.transform import Rotation

# Import OrcaSlicer STORE cleanly
ORCA_MCP_DIR = Path(os.environ.get("ORCASLICER_MCP_DIR") or (Path.home() / ".gemini" / "config" / "mcp_servers" / "orcaslicer-mcp"))
if str(ORCA_MCP_DIR) not in sys.path:
    sys.path.insert(0, str(ORCA_MCP_DIR))

from opc_profiles import ORCASLICER_BIN, STORE  # noqa: E402

from .ejection_synthesizer import (
    EjectionSynthesisResult,
    build_ejection_assembly,
    choose_ejection_regime,
)
from .geometry_dfam import MeshDfamReport, analyze_part_geometry, load_mesh_mm
from .material_db import MATERIAL_DB, MaterialSpec, optimize_process_parameters, resolve_material
from .plate_nester import NestingPlan, nest_plate_high_density
from .redteam_sim import RedTeamReport, run_redteam_audit


@dataclass
class CompiledDeliverable:
    kind: str  # "first_article_1x" or "high_density_autoeject"
    source_3mf: str
    sliced_gcode_3mf: str
    part_count: int
    regime: str
    estimated_print_time: str
    filament_weight_g: float
    redteam_report: Dict[str, Any]
    md5_verified: bool


def _mesh_to_3mf_xml_object(obj_id: int, mesh: trimesh.Trimesh, obj_uuid: Optional[str] = None) -> str:
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    uid = obj_uuid or str(uuid.uuid4())
    v_lines = "\n".join(f'          <vertex x="{v[0]:.6f}" y="{v[1]:.6f}" z="{v[2]:.6f}"/>' for v in verts)
    t_lines = "\n".join(f'          <triangle v1="{t[0]}" v2="{t[1]}" v3="{t[2]}"/>' for t in faces)
    return (
        f'    <object id="{obj_id}" p:UUID="{uid}" type="model">\n'
        f'      <mesh>\n'
        f'        <vertices>\n{v_lines}\n        </vertices>\n'
        f'        <triangles>\n{t_lines}\n        </triangles>\n'
        f'      </mesh>\n'
        f'    </object>'
    )


def _write_3mf_assembly(
    out_3mf: Path,
    synth: EjectionSynthesisResult,
    mat: MaterialSpec,
    proc_params: Dict[str, Any],
    nesting: NestingPlan,
    nozzle_diam: float = 0.4,
) -> Tuple[List[str], Dict[str, Any], Dict[str, Any]]:
    """Write a native BambuStudio 02.08+ / OrcaSlicer compatible multi-part .3mf assembly."""
    out_3mf.parent.mkdir(parents=True, exist_ok=True)

    # Determine filament slots & extruder list
    uses_pla = any(v.extruder == 1 and v.filament_name == "PLA" for v in synth.volumes)
    uses_bvoh = any(v.extruder == 3 for v in synth.volumes) or bool(proc_params.get("use_bvoh_support"))
    part_ext = synth.metadata["part_extruder"]

    # Map extruders cleanly across single-material, First-Article+BVOH ([BVOH, Part]), and Sled+BVOH ([PLA, Part, BVOH])
    filament_presets: List[str] = []
    filament_types: List[str] = []
    filament_colors: List[str] = []
    filament_ids: List[str] = []
    filament_keys: List[str] = []
    if part_ext == 1 and not uses_bvoh:
        filament_presets = [mat.orca_preset_name]
        filament_types = [mat.bambu_filament_type]
        filament_colors = ["#1E88E5"]
        filament_ids = [mat.setting_id]
        filament_keys = [mat.key]
        obj_extruder = 1
        bvoh_slot_1idx = 1
    elif not uses_pla and uses_bvoh:
        bvoh_spec = MATERIAL_DB["BVOH"]
        filament_presets = [bvoh_spec.orca_preset_name, mat.orca_preset_name]
        filament_types = [bvoh_spec.bambu_filament_type, mat.bambu_filament_type]
        filament_colors = ["#FFFFFF", "#1E88E5"]
        filament_ids = [bvoh_spec.setting_id, mat.setting_id]
        filament_keys = ["BVOH", mat.key]
        obj_extruder = 2
        bvoh_slot_1idx = 1
    else:
        pla_spec = MATERIAL_DB["PLA"]
        bvoh_spec = MATERIAL_DB["BVOH"]
        filament_presets = [pla_spec.orca_preset_name, mat.orca_preset_name]
        filament_types = [pla_spec.bambu_filament_type, mat.bambu_filament_type]
        filament_colors = ["#C12E1F", "#1E88E5"]
        filament_ids = [pla_spec.setting_id, mat.setting_id]
        filament_keys = ["PLA", mat.key]
        obj_extruder = 1
        bvoh_slot_1idx = 3
        if uses_bvoh:
            filament_presets.append(bvoh_spec.orca_preset_name)
            filament_types.append(bvoh_spec.bambu_filament_type)
            filament_colors.append("#FFFFFF")
            filament_ids.append(bvoh_spec.setting_id)
            filament_keys.append("BVOH")

    # Compute world bounding box across all normal_part volumes for BambuStudio assembly centering
    normal_meshes = [v.mesh for v in synth.volumes if not v.is_negative]
    if normal_meshes:
        w_xmin = float(min(m.bounds[0][0] for m in normal_meshes))
        w_ymin = float(min(m.bounds[0][1] for m in normal_meshes))
        w_zmin = float(min(m.bounds[0][2] for m in normal_meshes))
        w_xmax = float(max(m.bounds[1][0] for m in normal_meshes))
        w_ymax = float(max(m.bounds[1][1] for m in normal_meshes))
        w_zmax = float(max(m.bounds[1][2] for m in normal_meshes))
    else:
        w_xmin, w_ymin, w_zmin, w_xmax, w_ymax, w_zmax = 0.0, 0.0, 0.0, 100.0, 100.0, 10.0

    item_cx = 0.5 * (w_xmin + w_xmax)
    item_cy = 0.5 * (w_ymin + w_ymax)
    item_cz = 0.5 * (max(w_zmin, 0.0) + w_zmax)
    total_faces = sum(len(v.mesh.faces) for v in synth.volumes)

    # Build separate sub-object models inside 3D/Objects/object_1.model referenced by components in 3D/3dmodel.model
    # Center meshes around (item_cx, item_cy, item_cz) and translate build item to (item_cx, item_cy, item_cz)
    # so Z_world_min stays flush at 0.0 and parts/levers preserve exact coordinates in both OrcaSlicer & BambuStudio 02.08+.
    sub_objects_xml: List[str] = []
    components_xml: List[str] = []
    parts_meta_xml: List[str] = []
    assemble_lines: List[str] = [
        f'    <assemble_item object_id="1" instance_id="0" transform="1 0 0 0 1 0 0 0 1 0 0 {item_cz:.6f}" offset="0 0 0"/>'
    ]
    center_vec = np.array([-item_cx, -item_cy, -item_cz], dtype=np.float64)

    for vol_idx, (idx, vol) in enumerate(zip(range(2, len(synth.volumes) + 2), synth.volumes)):
        centered_mesh = vol.mesh.copy()
        centered_mesh.apply_translation(center_vec)
        uid_mesh = str(uuid.uuid4())
        uid_comp = str(uuid.uuid4())
        uid_part = str(uuid.uuid4())

        sub_objects_xml.append(_mesh_to_3mf_xml_object(idx, centered_mesh, obj_uuid=uid_mesh))
        components_xml.append(
            f'        <component p:path="/3D/Objects/object_1.model" objectid="{idx}" p:UUID="{uid_comp}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>'
        )
        subtype = "negative_part" if vol.is_negative else "normal_part"
        ext_val = min(vol.extruder, len(filament_presets))
        extra_part_kv = ""
        if vol.role in ("sled", "bvoh_pad"):
            extra_part_kv += '      <metadata key="sparse_infill_density" value="100%"/>\n'
        parts_meta_xml.append(
            f'    <part id="{idx}" subtype="{subtype}" uuid="{uid_part}">\n'
            f'      <metadata key="name" value="{vol.name}"/>\n'
            f'      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>\n'
            f'      <metadata key="extruder" value="{ext_val}"/>\n'
            f'{extra_part_kv}'
            f'    </part>'
        )
        assemble_lines.append(
            f'    <assemble_item object_id="1" volume_id="{vol_idx}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>'
        )

    sub_model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">\n'
        '  <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
        '  <resources>\n'
        + "\n".join(sub_objects_xml)
        + "\n  </resources>\n  <build/>\n</model>\n"
    )

    asm_obj_uuid = str(uuid.uuid4())
    build_uuid = str(uuid.uuid4())
    item_uuid = str(uuid.uuid4())
    root_model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" '
        'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" requiredextensions="p">\n'
        '  <metadata name="Application">OrcaSlicer-2.5.3</metadata>\n'
        '  <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
        '  <resources>\n'
        f'    <object id="1" p:UUID="{asm_obj_uuid}" type="model">\n'
        '      <components>\n'
        + "\n".join(components_xml)
        + '\n      </components>\n'
        '    </object>\n'
        '  </resources>\n'
        f'  <build p:UUID="{build_uuid}">\n'
        f'    <item objectid="1" p:UUID="{item_uuid}" transform="1 0 0 0 1 0 0 0 1 {item_cx:.6f} {item_cy:.6f} {item_cz:.6f}" printable="1"/>\n'
        '  </build>\n'
        '</model>\n'
    )

    n_slots = len(filament_presets)
    filament_maps_1idx = [1] if n_slots == 1 else ([1, 2] if n_slots == 2 else [1, 2, 1][:n_slots])
    filament_nozzle_map = [str(x) for x in filament_maps_1idx]
    fmaps_str = " ".join(str(x) for x in filament_maps_1idx)
    fvmaps_str = " ".join("0" for _ in filament_maps_1idx)
    model_settings_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<config>\n'
        '  <object id="1">\n'
        '    <metadata key="name" value="H2D_DfAM_Plate_Assembly"/>\n'
        f'    <metadata key="extruder" value="{obj_extruder}"/>\n'
        f'    <metadata face_count="{total_faces}"/>\n'
        + "\n".join(parts_meta_xml)
        + '\n  </object>\n'
        '  <plate>\n'
        '    <metadata key="plater_id" value="1"/>\n'
        '    <metadata key="plater_name" value="H2D_Production"/>\n'
        '    <metadata key="locked" value="false"/>\n'
        '    <metadata key="filament_map_mode" value="Manual"/>\n'
        f'    <metadata key="filament_maps" value="{fmaps_str}"/>\n'
        f'    <metadata key="filament_volume_maps" value="{fvmaps_str}"/>\n'
        '    <model_instance>\n'
        '      <metadata key="object_id" value="1"/>\n'
        '      <metadata key="instance_id" value="0"/>\n'
        '      <metadata key="identify_id" value="1001"/>\n'
        '    </model_instance>\n'
        '  </plate>\n'
        '  <assemble>\n'
        + "\n".join(assemble_lines)
        + '\n  </assemble>\n'
        '</config>\n'
    )

    # Resolve base OrcaSlicer H2D presets and apply exact DfAM overrides
    machine_cfg = STORE.resolve_preset("machine", f"Bambu Lab H2D {nozzle_diam:g} nozzle")
    machine_cfg["layer_change_gcode"] = synth.layer_change_gcode
    machine_cfg["machine_end_gcode"] = synth.machine_end_gcode

    # Pick closest standard process profile
    lh = float(proc_params["layer_height_mm"])
    proc_name = f"{lh:.2f}mm Standard @BBL H2D"
    try:
        process_cfg = STORE.resolve_preset("process", proc_name)
    except Exception:
        process_cfg = STORE.resolve_preset("process", "0.20mm Standard @BBL H2D")

    process_cfg["layer_height"] = f"{lh:g}"
    process_cfg["initial_layer_print_height"] = f"{proc_params['initial_layer_print_height_mm']:g}"
    process_cfg["wall_loops"] = str(proc_params["wall_loops"])
    process_cfg["top_shell_layers"] = str(proc_params["top_shell_layers"])
    process_cfg["bottom_shell_layers"] = str(proc_params["bottom_shell_layers"])
    process_cfg["sparse_infill_density"] = str(proc_params["sparse_infill_density"])
    process_cfg["sparse_infill_pattern"] = str(proc_params["sparse_infill_pattern"])
    process_cfg["top_one_wall_type"] = str(proc_params["top_one_wall_type"])
    process_cfg["top_surface_pattern"] = str(proc_params["top_surface_pattern"])
    process_cfg["max_travel_detour_distance"] = str(proc_params["max_travel_detour_distance"])
    process_cfg["reduce_crossing_wall"] = str(proc_params["reduce_crossing_wall"])
    process_cfg["outer_wall_speed"] = str(proc_params["outer_wall_speed_mm_s"])
    process_cfg["inner_wall_speed"] = str(proc_params["inner_wall_speed_mm_s"])
    process_cfg["top_surface_speed"] = str(proc_params["top_surface_speed_mm_s"])
    process_cfg["outer_wall_acceleration"] = str(proc_params["outer_wall_accel_mm_s2"])
    process_cfg["curr_bed_type"] = "Textured PEI Plate"
    process_cfg["enable_prime_tower"] = "1" if len(filament_presets) > 1 else "0"
    if len(filament_presets) > 1:
        process_cfg["prime_tower_width"] = "30"
        process_cfg["prime_tower_brim_width"] = "0"
        process_cfg["prime_volume"] = "20"
        process_cfg["wipe_tower_x"] = ["28.0"]
        process_cfg["wipe_tower_y"] = ["274.0"]

    # Supports
    if proc_params.get("use_bvoh_support") and uses_bvoh:
        bvoh_idx = str(bvoh_slot_1idx)
        process_cfg["enable_support"] = "1"
        process_cfg["support_type"] = "normal(auto)"
        process_cfg["support_style"] = "snug"
        process_cfg["support_on_build_plate_only"] = "0"
        process_cfg["support_filament"] = "1"
        process_cfg["support_interface_filament"] = bvoh_idx
        process_cfg["support_top_z_distance"] = "0"
        process_cfg["support_bottom_z_distance"] = "0"
        process_cfg["support_interface_top_layers"] = "2"
        process_cfg["support_interface_bottom_layers"] = "1"
        process_cfg["support_interface_spacing"] = "0"
        process_cfg["support_interface_pattern"] = "rectilinear_interlaced"
        process_cfg["flush_into_support"] = "0"
    elif synth.regime == "direct_pei_thermal_shock_push" and mat.bed_temp_pei_c >= 90:
        process_cfg["enable_support"] = "1"
        process_cfg["support_type"] = "tree(auto)"
        process_cfg["support_on_build_plate_only"] = "1"
        process_cfg["brim_type"] = "outer_only"
        process_cfg["brim_width"] = "5"
    else:
        process_cfg["enable_support"] = "0"
        process_cfg["brim_type"] = "no_brim"

    # Build combined BambuStudio project_settings.config (for native 02.08+ cloud/Red-Team audit)
    proj_cfg = dict(process_cfg)
    proj_cfg.update({
        "printer_model": "Bambu Lab H2D",
        "printer_settings_id": machine_cfg["name"],
        "printable_area": machine_cfg.get("printable_area", ["0x0", "350x0", "350x320", "0x320"]),
        "printable_height": str(machine_cfg.get("printable_height", "325")),
        "extruder_printable_area": machine_cfg.get("extruder_printable_area", ["0x0,325x0,325x320,0x320", "25x0,350x0,350x320,25x320"]),
        "nozzle_diameter": [f"{nozzle_diam:g}", f"{nozzle_diam:g}"],
        "filament_type": filament_types,
        "filament_colour": filament_colors,
        "filament_settings_id": filament_presets,
        "filament_ids": filament_ids,
        "filament_nozzle_map": filament_nozzle_map,
        "wall_filament": "0",
        "solid_infill_filament": "0",
        "sparse_infill_filament": "0",
        "nozzle_temperature": [str(MATERIAL_DB[k].nozzle_temp_c if k in MATERIAL_DB else mat.nozzle_temp_c) for k in filament_keys],
        "textured_plate_temp": [str(mat.bed_temp_pei_c)] * n_slots,
        "textured_plate_temp_initial_layer": [str(mat.bed_temp_pei_initial_c)] * n_slots,
        "eng_plate_temp": [str(mat.bed_temp_pei_c)] * n_slots,
        "eng_plate_temp_initial_layer": [str(mat.bed_temp_pei_initial_c)] * n_slots,
        "chamber_temperature": [str(mat.chamber_temp_c)] * n_slots,
        "filament_max_volumetric_speed": [str(MATERIAL_DB[k].max_volumetric_speed_mm3s if k in MATERIAL_DB else mat.max_volumetric_speed_mm3s) for k in filament_keys],
        "layer_change_gcode": synth.layer_change_gcode,
        "machine_end_gcode": synth.machine_end_gcode,
    })

    bbox_objs = [
        {
            "area": round((w_xmax - w_xmin) * (w_ymax - w_ymin), 2),
            "bbox": [round(w_xmin, 4), round(w_ymin, 4), round(w_xmax, 4), round(w_ymax, 4)],
            "id": 1001,
            "layer_height": float(proc_params["initial_layer_print_height_mm"]),
            "name": "H2D_DfAM_Plate_Assembly",
        }
    ]
    if n_slots > 1 and nesting.prime_tower_xy_mm:
        wtx, wty = nesting.prime_tower_xy_mm
        bbox_objs.append({
            "area": 1000.0,
            "bbox": [round(wtx, 4), round(wty, 4), round(wtx + 40.0, 4), round(wty + 25.0, 4)],
            "id": 1000,
            "layer_height": float(proc_params["initial_layer_print_height_mm"]),
            "name": "wipe_tower",
        })
    plate_1_json = json.dumps({
        "bbox_all": [round(w_xmin, 4), round(w_ymin, 4), round(w_xmax, 4), round(w_ymax, 4)],
        "bbox_objects": bbox_objs,
        "bed_type": "textured_plate",
        "filament_colors": filament_colors,
        "filament_ids": filament_ids,
        "first_extruder": 0,
        "first_layer_time": 0.0,
        "is_seq_print": False,
        "nozzle_diameter": float(nozzle_diam),
        "version": 2,
    }, indent=2)

    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        '  <Default Extension="config" ContentType="text/plain"/>\n'
        '  <Default Extension="json" ContentType="application/json"/>\n'
        '</Types>\n'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        '</Relationships>\n'
    )
    model_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Target="/3D/Objects/object_1.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        '</Relationships>\n'
    )

    with zipfile.ZipFile(out_3mf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("3D/_rels/3dmodel.model.rels", model_rels)
        zf.writestr("3D/3dmodel.model", root_model_xml)
        zf.writestr("3D/Objects/object_1.model", sub_model_xml)
        zf.writestr("Metadata/model_settings.config", model_settings_xml)
        zf.writestr("Metadata/project_settings.config", json.dumps(proj_cfg, indent=2))
        zf.writestr("Metadata/plate_1.json", plate_1_json)

    return filament_presets, machine_cfg, process_cfg


def _slice_with_orcaslicer(
    source_3mf: Path,
    out_gcode_3mf: Path,
    machine_cfg: Dict[str, Any],
    process_cfg: Dict[str, Any],
    filament_presets: List[str],
    mat: MaterialSpec,
) -> Dict[str, Any]:
    out_gcode_3mf.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dfam_orca_") as td:
        td_path = Path(td)
        datadir = td_path / "datadir"
        datadir.mkdir()
        logfile = td_path / "orca.log"

        mjson = td_path / "machine.json"
        pjson = td_path / "process.json"
        mjson.write_text(json.dumps(machine_cfg, indent=2), encoding="utf-8")
        pjson.write_text(json.dumps(process_cfg, indent=2), encoding="utf-8")

        fil_paths = []
        for idx, fn in enumerate(filament_presets):
            fcfg = STORE.resolve_preset("filament", fn)
            # Apply calibrated DfAM filament overrides
            if fn == mat.orca_preset_name:
                fcfg["nozzle_temperature"] = [str(mat.nozzle_temp_c)]
                fcfg["nozzle_temperature_initial_layer"] = [str(mat.nozzle_temp_initial_c)]
                fcfg["textured_plate_temp"] = [str(mat.bed_temp_pei_c)]
                fcfg["textured_plate_temp_initial_layer"] = [str(mat.bed_temp_pei_initial_c)]
                fcfg["chamber_temperature"] = [str(mat.chamber_temp_c)]
                fcfg["filament_max_volumetric_speed"] = [str(mat.max_volumetric_speed_mm3s)]
                fcfg["fan_min_speed"] = [str(mat.fan_min_pct)]
                fcfg["fan_max_speed"] = [str(mat.fan_max_pct)]
                fcfg["overhang_fan_speed"] = [str(mat.overhang_fan_pct)]
                fcfg["additional_cooling_fan_speed"] = [str(mat.aux_fan_pct)]
                fcfg["slow_down_layer_time"] = [str(mat.cooling_slowdown_time_s)]
                fcfg["reduce_fan_stop_start_freq"] = [str(mat.reduce_fan_stop_start_freq)]
                fcfg["filament_retraction_length"] = [str(mat.retraction_length_mm)]
                fcfg["filament_retraction_speed"] = [str(mat.retraction_speed_mm_s)]
                fcfg["filament_z_hop"] = [str(mat.z_hop_mm)]
            else:
                # Sync bed temperature for PLA/BVOH co-hosted on same plate
                fcfg["textured_plate_temp"] = [str(mat.bed_temp_pei_c)]
                fcfg["textured_plate_temp_initial_layer"] = [str(mat.bed_temp_pei_initial_c)]
            fp = td_path / f"fil_{idx+1}.json"
            fp.write_text(json.dumps(fcfg, indent=2), encoding="utf-8")
            fil_paths.append(str(fp))

        tmp_out = td_path / out_gcode_3mf.name
        cmd = [
            str(ORCASLICER_BIN),
            "--logfile", str(logfile),
            "--datadir", str(datadir),
            "--load-settings", f"{mjson};{pjson}",
            "--load-filaments", ";".join(fil_paths),
            "--orient", "0",
            "--arrange", "0",
            "--slice", "0",
            "--export-statistics",
            "--export-3mf", str(tmp_out),
            str(source_3mf),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if res.returncode != 0 or not tmp_out.is_file():
            log_tail = logfile.read_text(encoding="utf-8", errors="replace")[-1500:] if logfile.is_file() else ""
            raise RuntimeError(f"OrcaSlicer failed ({res.returncode}): {res.stderr[-600:]}\n{log_tail}")

        # Populate printer_model_id=O1D in Metadata/slice_info.config & verify MD5
        with zipfile.ZipFile(tmp_out, "r") as zin:
            si_txt = zin.read("Metadata/slice_info.config").decode("utf-8", errors="replace")
            si_txt = si_txt.replace('<metadata key="printer_model_id" value=""/>', '<metadata key="printer_model_id" value="O1D"/>', 1)
            with zipfile.ZipFile(out_gcode_3mf, "w") as zout:
                for item in zin.infolist():
                    data = si_txt.encode("utf-8") if item.filename == "Metadata/slice_info.config" else zin.read(item.filename)
                    zout.writestr(item, data)

    with zipfile.ZipFile(out_gcode_3mf, "r") as zf:
        gbytes = zf.read("Metadata/plate_1.gcode")
        stored_md5 = zf.read("Metadata/plate_1.gcode.md5").decode("utf-8").strip().lower()
        actual_md5 = hashlib.md5(gbytes).hexdigest().lower()
        si_root = ET.fromstring(zf.read("Metadata/slice_info.config"))
        plate_el = si_root.find("plate")
        meta = {m.attrib.get("key", ""): m.attrib.get("value", "") for m in plate_el.findall("metadata")} if plate_el is not None else {}
        gtxt = gbytes.decode("utf-8", errors="replace")
        est_m = ""
        for ln in gtxt.splitlines()[:60]:
            if "total estimated time:" in ln:
                est_m = ln.split("total estimated time:", 1)[1].strip().rstrip(";")
                break
        return {
            "md5_verified": (stored_md5 == actual_md5),
            "prediction_s": float(meta.get("prediction", "0") or 0),
            "estimated_print_time": est_m or f"{float(meta.get('prediction', 0) or 0):.0f}s",
            "weight_g": float(meta.get("weight", "0") or 0),
        }


def run_full_dfam_pipeline(
    input_mesh_path: str,
    material_name: str,
    output_dir: str,
    part_name: Optional[str] = None,
    layout_mode: str = "auto",
    nozzle_diameter: float = 0.4,
    layer_height: Optional[float] = None,
    preserve_pose: bool = False,
    ejection_regime_override: Optional[str] = None,
) -> Dict[str, Any]:
    """End-to-end DfAM analysis, optimization, parallel First-Article + High-Density Self-Ejecting compile, & Red-Team audit."""
    out_dir = Path(output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = part_name or Path(input_mesh_path).stem

    # 1. 3D Geometry DfAM audit & orientation
    dfam: MeshDfamReport = analyze_part_geometry(input_mesh_path, preserve_supplied_pose=preserve_pose)
    mat: MaterialSpec = resolve_material(material_name)
    pose_euler = dfam.recommended_orientation.euler_deg
    part_mesh = load_mesh_mm(input_mesh_path)

    # 2. Optimal material & process parameters
    proc_params = optimize_process_parameters(
        mat,
        nozzle_diameter=nozzle_diameter,
        requested_layer_height=layer_height,
        has_narrow_curved_crests=dfam.has_narrow_curved_crests,
        has_critical_overhangs=dfam.has_critical_overhangs,
        has_internal_cavities=dfam.has_internal_cavities,
        part_max_z_mm=dfam.recommended_orientation.bounds_mm[2],
    )

    # 3. Oriented mesh for footprint nesting
    oriented_mesh = part_mesh.copy()
    if any(abs(a) > 1e-6 for a in pose_euler):
        oriented_mesh.vertices = Rotation.from_euler("xyz", pose_euler, degrees=True).apply(oriented_mesh.vertices)

    # 4. Nesting for (A) 1x First Article and (B) High-Density Self-Ejecting Plate
    use_bvoh = bool(proc_params["use_bvoh_support"])
    regime_hd = choose_ejection_regime(mat, use_bvoh=use_bvoh, override=ejection_regime_override)
    nest_mode = "direct_pei" if regime_hd.startswith("direct_pei") else layout_mode

    nest_fa = nest_plate_high_density(oriented_mesh, layout_mode="first_article_1x")
    nest_hd = nest_plate_high_density(
        oriented_mesh,
        layout_mode=nest_mode,
        part_gap_mm=6.0 if mat.key.startswith("TPU") else 5.0,
        dual_nozzle=True,
    )
    if nest_hd.layout_mode == "direct_pei" and "pla_sled" in regime_hd:
        regime_hd = "direct_pei_thermal_shock_push"

    synth_fa = build_ejection_assembly(part_mesh, mat, nest_fa, "first_article_1x" if False else "first_article_no_eject", use_bvoh=use_bvoh, orient_euler_deg=pose_euler)
    synth_hd = build_ejection_assembly(part_mesh, mat, nest_hd, regime_hd, use_bvoh=use_bvoh, orient_euler_deg=pose_euler)

    fa_3mf = out_dir / f"{stem}_H2D_FirstArticle_1x_NoEject.3mf"
    fa_gcode = out_dir / f"{stem}_H2D_FirstArticle_1x_NoEject.gcode.3mf"
    hd_3mf = out_dir / f"{stem}_H2D_HighDensity_AutoEject_{nest_hd.count}x.3mf"
    hd_gcode = out_dir / f"{stem}_H2D_HighDensity_AutoEject_{nest_hd.count}x.gcode.3mf"

    fa_fils, fa_mach, fa_proc = _write_3mf_assembly(fa_3mf, synth_fa, mat, proc_params, nest_fa, nozzle_diameter)
    hd_fils, hd_mach, hd_proc = _write_3mf_assembly(hd_3mf, synth_hd, mat, proc_params, nest_hd, nozzle_diameter)

    # 5. Parallel Headless OrcaSlicer Slicing + Red-Team Audits
    def _build_and_audit(kind: str, src: Path, dst: Path, mach: Dict, proc: Dict, fils: List[str], cnt: int, reg: str, eject_flag: bool) -> CompiledDeliverable:
        sinfo = _slice_with_orcaslicer(src, dst, mach, proc, fils, mat)
        rt: RedTeamReport = run_redteam_audit(
            str(dst),
            mat.key,
            require_sliced=True,
            expect_ejection=eject_flag,
            bores=dfam.detected_bores,
            run_mujoco=eject_flag,
        )
        return CompiledDeliverable(
            kind=kind,
            source_3mf=str(src),
            sliced_gcode_3mf=str(dst),
            part_count=cnt,
            regime=reg,
            estimated_print_time=sinfo["estimated_print_time"],
            filament_weight_g=sinfo["weight_g"],
            redteam_report=rt.to_dict(),
            md5_verified=sinfo["md5_verified"],
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        fut_fa = pool.submit(_build_and_audit, "first_article_1x", fa_3mf, fa_gcode, fa_mach, fa_proc, fa_fils, 1, "first_article_no_eject", False)
        fut_hd = pool.submit(_build_and_audit, "high_density_autoeject", hd_3mf, hd_gcode, hd_mach, hd_proc, hd_fils, nest_hd.count, regime_hd, True)
        deliv_fa = fut_fa.result()
        deliv_hd = fut_hd.result()

    summary = {
        "input_mesh": str(input_mesh_path),
        "material": mat.key,
        "dfam_geometry": dfam.to_dict(),
        "optimized_parameters": proc_params,
        "high_density_nesting": nest_hd.to_dict(),
        "first_article": asdict(deliv_fa),
        "high_density_production": asdict(deliv_hd),
        "all_redteam_passed": bool(deliv_fa.redteam_report["overall_pass"] and deliv_hd.redteam_report["overall_pass"]),
    }
    report_path = out_dir / f"{stem}_dfam_redteam_report.json"
    report_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    summary["report_json"] = str(report_path)
    return summary
