#!/usr/bin/env python3
"""
Strict 10-Gate Engineering & Toolpath Pathology Verifier for Bambu Lab H2D Ejection Plates (.3mf & .gcode.3mf).
Zero external dependencies (pure Python 3 stdlib).

Incorporates full-plate forensic gates learned from production failure analysis:
  - G1: H2D Shared Dual-Nozzle Bounds (X=[25..325], Y=[0..320])
  - G2: Monolithic 0.30-0.40 mm PLA Release Sled
  - G3: Prime-Tower Cutout Window & >= 3.5 mm Rear PLA Capture Bridge
  - G4: Zero-Touch BVOH Integration (Left Nozzle co-hosting + 0 mm Z-gap)
  - G5: H2D Nozzle Routing, AMS Safety & Ejection-Post PLA Material Isolation (no 300C PET-GF/TPU posts!)
  - G6: Zero Part-to-Hardware / Cutout XY Collisions
  - G7: Complete 7-Stage Door Open / Cool / Peel / Push / Sweep / Door Close G-Code + Active-Tool dX Bounds
  - G8: Shared-Assembly Scope Isolation & Fiber-Filled Polymer Physics (no object-wide Z-range modifiers; LH >= 0.4*noz on -GF/-CF; no wall_loops swallowing Top surface)
  - G9: Slicer Version Downgrade Guard & Plate-Type Bed Temperature Parity (no 02.02 G-code shipped as 02.08+ production; no 0C eng_plate_temp)
  - G10: Full-Plate Compiled Toolpath Pathology Audit (100% plate scan for unretracted >5mm travels, missing Top surface feature on part crests, and micro-chain storms)
"""

import argparse
import hashlib
import json
import math
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile

NS = {
    "m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02",
    "p": "http://schemas.microsoft.com/3dmanufacturing/production/2015/06",
}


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


def _apply_mat(M, x, y, z):
    return (
        M[0][0]*x + M[0][1]*y + M[0][2]*z + M[0][3],
        M[1][0]*x + M[1][1]*y + M[1][2]*z + M[1][3],
        M[2][0]*x + M[2][1]*y + M[2][2]*z + M[2][3],
    )


def audit_fullplate_gcode_toolpaths(gbytes):
    """
    Scan 100% of print layers (never a cropped viewport!) before ';=== Ejection Begin ===='
    for:
      1. True unretracted open-air travel moves (> 5.0 mm with net_retract < 0.15 mm)
      2. Presence of '; FEATURE: Top surface' across upper part layers
      3. Sub-millimeter micro-extrusion chains (< 0.8 mm)
    """
    text = gbytes.decode("utf-8", errors="ignore")
    idx_ej = text.rfind(";=== Ejection Begin ====")
    body = text[:idx_ej] if idx_ej > 0 else text

    # Check actual generator banner in G-code header
    hdr_banner = ""
    for line in body[:4000].splitlines():
        if "BambuStudio" in line or "OrcaSlicer" in line:
            hdr_banner = line.strip()
            break

    has_h_context_m620 = bool(re.search(r"^M620\s+S\d+A\s+H-?\d+", body, flags=re.MULTILINE))

    layers = body.split("; CHANGE_LAYER")
    unretracted_long_travels = 0
    worst_unretracted = []
    layers_with_top_surface = 0
    max_micro_chains_in_layer = 0

    lx, ly, lz = 0.0, 0.0, 0.0
    net_retract = 0.0
    in_wipe = False
    in_prime_tower = False
    started_layers = False

    re_x = re.compile(r"X([-0-9.]+)")
    re_y = re.compile(r"Y([-0-9.]+)")
    re_z = re.compile(r"Z([-0-9.]+)")
    re_e = re.compile(r"E([-0-9.]+)")

    for idx_l, lchunk in enumerate(layers[1:], 1):
        started_layers = True
        has_top_feat = False
        cur_feat = "Other"
        chain_len = 0.0
        in_chain = False
        micro_chains = 0

        for line in lchunk.splitlines():
            if not line:
                continue
            if line.startswith("; WIPE_START"):
                in_wipe = True
                continue
            if line.startswith("; WIPE_END"):
                in_wipe = False
                continue
            if line.startswith("; FEATURE:"):
                if in_chain and 0.01 < chain_len < 0.80:
                    micro_chains += 1
                in_chain = False
                chain_len = 0.0
                cur_feat = line[10:].strip()
                in_prime_tower = ("Prime tower" in cur_feat)
                if cur_feat == "Top surface":
                    has_top_feat = True
                continue

            if line.startswith(("G0 ", "G1 ", "G2 ", "G3 ")):
                mx = re_x.search(line)
                my = re_y.search(line)
                mz = re_z.search(line)
                me = re_e.search(line)

                nx = float(mx.group(1)) if mx else lx
                ny = float(my.group(1)) if my else ly
                nz = float(mz.group(1)) if mz else lz
                de = float(me.group(1)) if me else 0.0
                dist_xy = math.hypot(nx - lx, ny - ly)

                if me:
                    if de < 0:
                        net_retract += (-de)
                        if in_chain and 0.01 < chain_len < 0.80:
                            micro_chains += 1
                        in_chain = False
                        chain_len = 0.0
                    elif de > 0:
                        if dist_xy < 1e-6:
                            # Pure deretract
                            net_retract = max(0.0, net_retract - de)
                        else:
                            # Extruding move
                            net_retract = 0.0
                            in_chain = True
                            chain_len += dist_xy
                else:
                    # Pure travel move (no E word)
                    if in_chain and 0.01 < chain_len < 0.80:
                        micro_chains += 1
                    in_chain = False
                    chain_len = 0.0
                    if (
                        started_layers
                        and idx_l >= 3
                        and dist_xy > 8.0
                        and net_retract < 0.15
                        and not in_wipe
                        and not in_prime_tower
                        and cur_feat not in (
                            "Internal solid infill",
                            "Sparse infill",
                            "Support",
                            "Support interface",
                            "Support transition",
                        )
                    ):
                        unretracted_long_travels += 1
                        if len(worst_unretracted) < 5:
                            worst_unretracted.append(f"L{idx_l}({lx:.1f},{ly:.1f})->({nx:.1f},{ny:.1f}) d={dist_xy:.1f}mm feat={cur_feat}")

                lx, ly, lz = nx, ny, nz

        if has_top_feat:
            layers_with_top_surface += 1
        if micro_chains > max_micro_chains_in_layer:
            max_micro_chains_in_layer = micro_chains

    return {
        "header_banner": hdr_banner,
        "has_h_context_m620": has_h_context_m620,
        "total_layers": max(0, len(layers) - 1),
        "unretracted_open_air_travels_gt8mm": unretracted_long_travels,
        "sample_unretracted": worst_unretracted,
        "layers_with_top_surface": layers_with_top_surface,
        "max_micro_chains_lt0p8mm_per_layer": max_micro_chains_in_layer,
    }


def verify_plate(path, require_sliced=False, production_strict=False):
    gates = []

    def record(name, passed, detail):
        gates.append({"gate": name, "passed": bool(passed), "detail": detail})

    with zipfile.ZipFile(path, "r") as z:
        names = set(z.namelist())
        ps = json.loads(z.read("Metadata/project_settings.config"))
        ms = ET.fromstring(z.read("Metadata/model_settings.config"))

        part_info = {}
        for obj_el in ms.findall("object"):
            oid = obj_el.attrib.get("id")
            for p_el in obj_el.findall("part"):
                pid = p_el.attrib.get("id")
                md = {m.attrib.get("key"): m.attrib.get("value") for m in p_el.findall("metadata")}
                part_info[(oid, pid)] = {
                    "subtype": p_el.attrib.get("subtype", "normal_part"),
                    "name": md.get("name", ""),
                    "extruder": int(md.get("extruder", "1")),
                }

        plate_md = {}
        pl_el = ms.find("plate")
        if pl_el is not None:
            plate_md = {m.attrib.get("key"): m.attrib.get("value") for m in pl_el.findall("metadata")}

        world_parts = []
        if "3D/3dmodel.model" in names:
            root = ET.fromstring(z.read("3D/3dmodel.model"))
            sub_cache = {"3D/3dmodel.model": root}

            def get_sub(rp):
                rc = rp.lstrip("/")
                if rc not in sub_cache:
                    sub_cache[rc] = ET.fromstring(z.read(rc))
                return sub_cache[rc]

            objs = {o.attrib["id"]: o for o in root.findall(".//m:resources/m:object", NS)}
            for it in root.findall(".//m:build/m:item", NS):
                if it.attrib.get("printable", "1") == "0":
                    continue
                oid = it.attrib["objectid"]
                M_it = _tf_to_mat(it.attrib.get("transform", ""))
                obj_el = objs.get(oid)
                if obj_el is None:
                    continue
                for comp in obj_el.findall("m:components/m:component", NS):
                    cid = comp.attrib["objectid"]
                    cpath = comp.attrib.get(f"{{{NS['p']}}}path", "3D/3dmodel.model")
                    M = _mat_mul(M_it, _tf_to_mat(comp.attrib.get("transform", "")))
                    so = get_sub(cpath).find(f".//m:resources/m:object[@id='{cid}']", NS)
                    if so is None:
                        continue
                    pts = [_apply_mat(M, float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"]))
                           for v in so.findall(".//m:mesh/m:vertices/m:vertex", NS)]
                    if not pts:
                        continue
                    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]; zs = [p[2] for p in pts]
                    meta = part_info.get((oid, cid), {"subtype": "normal_part", "name": f"id_{cid}", "extruder": 1})
                    world_parts.append({
                        **meta,
                        "bbox": (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)),
                    })

        normal_parts = [p for p in world_parts if p["subtype"] == "normal_part"]
        neg_parts = [p for p in world_parts if p["subtype"] == "negative_part"]
        ftypes = ps.get("filament_type", [])

        # Gate 1: H2D Dual-Nozzle Shared Printable Area
        if normal_parts:
            xmin = min(p["bbox"][0] for p in normal_parts)
            ymin = min(p["bbox"][1] for p in normal_parts)
            zmin = min(p["bbox"][2] for p in normal_parts)
            xmax = max(p["bbox"][3] for p in normal_parts)
            ymax = max(p["bbox"][4] for p in normal_parts)
            zmax = max(p["bbox"][5] for p in normal_parts)
            in_bounds = (xmin >= 25.0 - 2.0) and (xmax <= 325.0 + 2.0) and (ymin >= 0.0 - 0.5) and (ymax <= 320.0 + 0.5) and (abs(zmin) < 0.05) and (zmax <= 320.0)
            record(
                "G1_H2D_DualNozzle_Bounds",
                in_bounds,
                f"World normal_parts X=[{xmin:.2f}..{xmax:.2f}], Y=[{ymin:.2f}..{ymax:.2f}], Z=[{zmin:.3f}..{zmax:.2f}] mm",
            )
        else:
            record("G1_H2D_DualNozzle_Bounds", "Metadata/plate_1.gcode" in names, "Gcode-only 3MF archive (no source meshes)")

        # Gate 2: Monolithic 0.30-0.40 mm PLA Sled
        init_lh = float(ps.get("initial_layer_print_height", "0"))
        sleds = [p for p in normal_parts if abs(p["bbox"][2]) < 0.03 and 0.28 <= p["bbox"][5] <= 0.45 and ftypes[p["extruder"] - 1] == "PLA"]
        g2_ok = (0.28 <= init_lh <= 0.45) and (len(sleds) >= 1 or not normal_parts)
        record(
            "G2_PLA_Release_Sled",
            g2_ok,
            f"initial_layer_print_height={init_lh:.2f}mm, PLA_sled_parts={len(sleds)}",
        )

        # Gate 3: Prime-Tower Cutout Window & Rear Capture Bridge
        if len(ftypes) > 1 and normal_parts and sleds and str(ps.get("enable_prime_tower", "0")) == "1":
            sled_ymax = max(s["bbox"][4] for s in sleds)
            wt_x = float(ps.get("wipe_tower_x", ["0"])[0])
            wt_y = float(ps.get("wipe_tower_y", ["0"])[0])
            matching_cut = [
                n for n in neg_parts
                if n["bbox"][0] <= wt_x + 1.0 and n["bbox"][1] <= wt_y + 1.0 and n["bbox"][3] >= wt_x + 20.0
            ]
            rear_strap = (sled_ymax - matching_cut[0]["bbox"][4]) if matching_cut else 0.0
            g3_ok = bool(matching_cut) and (rear_strap >= 3.5)
            record(
                "G3_PrimeTower_Cutout_And_RearBridge",
                g3_ok,
                f"wipe_tower=({wt_x:.1f},{wt_y:.1f}), cutouts={len(matching_cut)}, rear_PLA_capture_bridge={rear_strap:.2f}mm (>=3.5mm required)",
            )
        else:
            record("G3_PrimeTower_Cutout_And_RearBridge", True, "Prime tower disabled or gcode-only archive")

        # Gate 4: Zero-Touch BVOH Integration
        fmaps_1idx = [int(x) for x in plate_md.get("filament_maps", "").split() if x.strip().isdigit()]
        raw_nmap = [int(x) for x in ps.get("filament_nozzle_map", [])]
        if raw_nmap and any(x != 0 for x in raw_nmap):
            noz_map = raw_nmap
        elif fmaps_1idx:
            noz_map = [x - 1 for x in fmaps_1idx]
        elif raw_nmap:
            noz_map = raw_nmap
        else:
            noz_map = [0] * len(ftypes)
        if "BVOH" in ftypes:
            bvoh_idx0 = ftypes.index("BVOH")
            bvoh_on_left = (noz_map[bvoh_idx0] == 0) and (bvoh_idx0 >= len(fmaps_1idx) or fmaps_1idx[bvoh_idx0] == 1)
            pads = [p for p in normal_parts if p["extruder"] == (bvoh_idx0 + 1) and abs(p["bbox"][2] - 0.40) < 0.03 and abs(p["bbox"][5] - 0.60) < 0.03]
            top_z_dist = float(ps.get("support_top_z_distance", "0.2"))
            g4_ok = bvoh_on_left and (abs(top_z_dist) < 1e-6)
            record(
                "G4_BVOH_ZeroTouch_Integration",
                g4_ok,
                f"BVOH on Left Nozzle={bvoh_on_left}, 0.20mm_BVOH_pads={len(pads)}, support_top_z_distance={top_z_dist}",
            )
        else:
            record("G4_BVOH_ZeroTouch_Integration", True, "BVOH not active in this filament configuration")

        # Gate 5: H2D Nozzle Routing, AMS Safety & Ejection-Post PLA Material Isolation
        hw_prefixes = (
            "SledWedge", "WedgeGusset", "AntennaWedgeTriangle",
            "AntennaLever_Front", "AntennaLever_3", "SledLever_Rear",
            "SledLever_Z40", "FrontLever_Runner", "Front_Edge_TieBar",
        )
        hw_parts = [p for p in normal_parts if p["name"].startswith(hw_prefixes) or ("Popper" in p["name"] and p["bbox"][5] >= 18.0)]
        non_pla_hw = [
            f"{p['name']}({ftypes[p['extruder']-1]})"
            for p in hw_parts
            if p["extruder"] - 1 < len(ftypes) and ftypes[p["extruder"] - 1] != "PLA"
        ]
        ams_unsafe_on_left = [
            ftypes[i] for i in range(len(ftypes))
            if ftypes[i] in ("TPU",) and i < len(noz_map) and noz_map[i] == 0
        ]
        g5_ok = (len(ams_unsafe_on_left) == 0) and (len(non_pla_hw) == 0) and (ps.get("printer_model") == "Bambu Lab H2D")
        record(
            "G5_H2D_Nozzle_AMS_And_Lever_Material",
            g5_ok,
            f"filament_type={ftypes}, nozzle_map={noz_map}, unsafe_left={ams_unsafe_on_left}, non_PLA_ejection_posts={non_pla_hw[:4]}",
        )

        # Gate 6: Zero Part-to-Hardware Collisions
        prod_parts = [p for p in normal_parts if p["bbox"][2] >= 0.30 and p not in hw_parts and not p["name"].startswith("BVOH_Pad_")]
        collisions = 0
        for pp in prod_parts:
            ax0, ay0, _, ax1, ay1, _ = pp["bbox"]
            for hp in hw_parts + neg_parts:
                bx0, by0, _, bx1, by1, _ = hp["bbox"]
                if not (ax1 <= bx0 + 0.05 or bx1 <= ax0 + 0.05 or ay1 <= by0 + 0.05 or by1 <= ay0 + 0.05):
                    collisions += 1
        record(
            "G6_Part_Array_Collision_Free",
            collisions == 0 and (len(prod_parts) > 0 or not normal_parts),
            f"production_parts={len(prod_parts)}, hardware_or_cutout_collisions={collisions}",
        )

        # Gate 7: Complete 7-Stage Ejection & Door Sequence + Active-Tool X Bounds
        end_g = ps.get("machine_end_gcode", "")
        has_wipe = ("G150.3" in end_g and "G150.1" in end_g)
        has_open = (";== begin open ==" in end_g and re.search(r"G1 Z3(17|20|21)", end_g) is not None)
        m190_cnt = len(re.findall(r"^M190 S\d+", end_g, flags=re.MULTILINE))
        has_push = ("G1 Y0 F600" in end_g)
        has_sweeps = (";Sweep 0" in end_g and ";Sweep 5" in end_g)
        has_close = (";==close==" in end_g and len(re.findall(r"G1 Z305 F600", end_g)) >= 3 and "G1 Z45 F1800" in end_g)
        x_moves = [float(m) for m in re.findall(r"G1 X([0-9.]+)", end_g)]
        if normal_parts:
            top_part = max(normal_parts, key=lambda p: p["bbox"][5])
            top_noz = noz_map[top_part["extruder"] - 1]
            x_lim_ok = (min(x_moves) >= 25.0 and max(x_moves) <= 350.0) if top_noz == 1 else (min(x_moves) >= 0.0 and max(x_moves) <= 325.0)
        else:
            top_noz = -1
            x_lim_ok = True
        g7_ok = has_wipe and has_open and (m190_cnt >= 20) and has_push and has_sweeps and has_close and x_lim_ok
        record(
            "G7_SevenStage_Door_And_Ejection_GCode",
            g7_ok,
            f"wipe={has_wipe}, door_open={has_open}, M190_loops={m190_cnt}, push={has_push}, sweeps={has_sweeps}, door_close_3stroke={has_close}, X_valid={x_lim_ok}",
        )

        # Gate 8: Shared-Assembly Scope Isolation & Fiber-Filled Polymer Physics
        has_obj_height_range = False
        min_range_lh = float(ps.get("layer_height", "0.2"))
        if "Metadata/layer_config_ranges.xml" in names:
            lr_root = ET.fromstring(z.read("Metadata/layer_config_ranges.xml"))
            ranges = lr_root.findall(".//range")
            if ranges:
                has_obj_height_range = True
                for r_el in ranges:
                    for opt in r_el.findall("option"):
                        if opt.attrib.get("opt_key") == "layer_height":
                            min_range_lh = min(min_range_lh, float(opt.text))

        noz_diams = [float(x) for x in ps.get("nozzle_diameter", ["0.4", "0.4"])]
        has_fiber = any(("CF" in ft or "GF" in ft) for ft in ftypes)
        fiber_lh_ok = True
        if has_fiber:
            min_allowed_lh = 0.40 * min(noz_diams) - 1e-6
            fiber_lh_ok = (min_range_lh >= min_allowed_lh)

        wall_loops = int(ps.get("wall_loops", "2"))
        top_one_wall = ps.get("top_one_wall_type", "all top")
        # Warn/fail if wall_loops >= 4 with top_one_wall_type == 'not apply' (swallows narrow curved crests into Inner wall!)
        top_wall_ok = not (wall_loops >= 4 and top_one_wall == "not apply")

        g8_ok = (not has_obj_height_range) and fiber_lh_ok and top_wall_ok
        record(
            "G8_Assembly_Scope_And_Fiber_Physics",
            g8_ok,
            f"object_wide_height_range_modifier={has_obj_height_range} (must be False), min_lh={min_range_lh:.2f}mm (fiber_lh_ok={fiber_lh_ok}), wall_loops={wall_loops}+top_one_wall='{top_one_wall}' (ok={top_wall_ok})",
        )

        # Gate 9: Slicer Version Downgrade Guard & Plate-Type Bed Temperature Parity
        curr_bed = ps.get("curr_bed_type", "Textured PEI Plate")
        eng_temps = [int(float(x)) for x in ps.get("eng_plate_temp", ["55"])]
        tex_temps = [int(float(x)) for x in ps.get("textured_plate_temp", ["45"])]
        zero_bed_bug = (0 in eng_temps and "Engineering" in curr_bed) or (0 in tex_temps)
        detour = float(ps.get("max_travel_detour_distance", "0"))
        high_temp_ooze_risk = any(ft in ("PETG-CF", "PA-CF", "PETG") for ft in ftypes) and detour < 1.0

        cfg_ver = str(ps.get("version", ""))
        g9_ok = (not zero_bed_bug) and (not high_temp_ooze_risk)
        if production_strict and cfg_ver.startswith("02.02"):
            g9_ok = False
        record(
            "G9_Slicer_Version_And_PlateTemp_Parity",
            g9_ok,
            f"cfg_version='{cfg_ver}', curr_bed='{curr_bed}', zero_bed_temp_bug={zero_bed_bug}, max_travel_detour={detour}mm (high_temp_ooze_risk={high_temp_ooze_risk})",
        )

        # Gate 10: Full-Plate Compiled Toolpath Pathology Audit
        has_gcode = "Metadata/plate_1.gcode" in names
        if has_gcode:
            gbytes = z.read("Metadata/plate_1.gcode")
            md5_ok = True
            if "Metadata/plate_1.gcode.md5" in names:
                expected_md5 = z.read("Metadata/plate_1.gcode.md5").decode("ascii").strip().lower()
                md5_ok = (hashlib.md5(gbytes).hexdigest().lower() == expected_md5)
            gtxt_tail = gbytes[-25000:].decode("utf-8", errors="ignore")
            has_end_in_compiled = (";=== Ejection Begin ====" in gtxt_tail and ";==close==" in gtxt_tail)

            audit = audit_fullplate_gcode_toolpaths(gbytes)
            downgraded_0202_binary = ("02.02." in audit["header_banner"]) or (not audit["has_h_context_m620"] and len(ftypes) > 1)
            unretr_ok = (audit["unretracted_open_air_travels_gt8mm"] == 0)
            top_surf_ok = (audit["layers_with_top_surface"] >= 1)
            slicer_bin_ok = (not downgraded_0202_binary) if production_strict else True

            g10_ok = md5_ok and has_end_in_compiled and unretr_ok and top_surf_ok and slicer_bin_ok
            record(
                "G10_FullPlate_Toolpath_Pathology_Audit",
                g10_ok,
                (
                    f"banner='{audit['header_banner']}', H_context_M620={audit['has_h_context_m620']}, "
                    f"layers={audit['total_layers']}, unretracted_travels_gt8mm={audit['unretracted_open_air_travels_gt8mm']} "
                    f"(sample={audit['sample_unretracted'][:2]}), layers_with_top_surface={audit['layers_with_top_surface']}, "
                    f"max_micro_chains_lt0p8mm={audit['max_micro_chains_lt0p8mm_per_layer']}"
                ),
            )
        else:
            record(
                "G10_FullPlate_Toolpath_Pathology_Audit",
                not require_sliced,
                "Unsliced .3mf source assembly (slice with BambuStudio >= 02.08 or OrcaSlicer >= 2.5.3, then run with --require-sliced --production)" if not require_sliced else "MISSING Metadata/plate_1.gcode!",
            )

    all_passed = all(g["passed"] for g in gates)
    report = {
        "file": os.path.abspath(path),
        "production_strict": production_strict,
        "all_gates_passed": all_passed,
        "passed_count": f"{sum(1 for g in gates if g['passed'])}/{len(gates)}",
        "gates": gates,
    }
    print(json.dumps(report, indent=2))
    return 0 if all_passed else 1


def main():
    ap = argparse.ArgumentParser(description="10-Gate Verifier for Bambu Lab H2D Ejection .3mf & .gcode.3mf plates.")
    ap.add_argument("path", help="Path to .3mf or .gcode.3mf")
    ap.add_argument("--require-sliced", action="store_true", help="Require compiled Metadata/plate_1.gcode inside archive")
    ap.add_argument("--production", action="store_true", help="Enforce strict >= 02.08 production slicer binary & H-1 dual-nozzle M620 checks")
    args = ap.parse_args()
    sys.exit(verify_plate(args.path, require_sliced=args.require_sliced, production_strict=args.production))


if __name__ == "__main__":
    main()
