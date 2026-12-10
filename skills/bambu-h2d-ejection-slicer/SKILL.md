---
name: bambu-h2d-ejection-slicer
description: Generalized Bambu Lab H2D unmanned production plate engineering, PLA + BVOH zero-touch support integration, automated bed-cooled sled ejection, mechanical door open/close G-code synthesis, 10-gate full-plate toolpath pathology auditing, and single-part-to-production-.3mf/.gcode.3mf compilation. Use when designing, qualifying (via Stage-0 coupons), scaling density, applying PLA/BVOH supports, or slicing unmanned continuous-ejection production plates for Bambu Lab H2D printers.
---

# Bambu Lab H2D Unmanned Ejection & Zero-Touch BVOH Production Skill (`v2`)

This skill provides a generalized unmanned continuous-production architecture on the **Bambu Lab H2D** (`350 × 320 × 325 mm` dual-nozzle CoreXY) paired with physical failure guardrails from empirical hardware validation. It ships an executable, zero-dependency Python stdlib toolchain (`scripts/build_and_slice_h2d_plate.py` + `scripts/verify_ejection_plate.py` + watertight canonical STL primitives in `resources/primitives/`) to convert **any single part (`.stl` or `.3mf`)** into a qualified, zero-post-processing, self-ejecting H2D production plate matched to a specific material and dual-nozzle configuration.

For generalized geometry archetypes, full reference G-code blocks, and the hardware failure post-mortem matrix, read [ejection_archetypes_and_gcode_reference.md](references/ejection_archetypes_and_gcode_reference.md).

---

## 1. First-Principles Ejection Physics

### 1.1 Monolithic `0.40 mm` `PLA` Release Sled (`Z = 0.00 .. 0.40 mm`)
Direct toolhead push-off fails on production parts for three reasons:
1. **Elastomer Adhesion & Buckling (`TPU 90A / 95A`)**: `TPU` bonds chemically and mechanically to Textured PEI even at room temperature and buckles/tears instead of sliding when pushed.
2. **High-Temp Polymer Warp/Lock (`PET-GF`, `ASA`, `PA-CF`)**: Engineering filaments require `80–100 °C` beds when printed directly on PEI, taking too long to cool and risking PEI coating wear during cold scraping.
3. **Multi-Part Jamming (`18×` to `132×` parts/plate)**: Pushing dozens of small parts individually causes parts to wedge sideways against gantry rails or front-door walls.

**The Solution**: Print a **single `0.40 mm`-thick (`initial_layer_print_height = 0.40 mm`, `100%` infill) monolithic `PLA Basic` sled** directly on the **Textured PEI Plate**:
- **During Print**: Bed starts at `50–55 °C` on Layer 1 (`preserving G29.1 Z{-0.02} Textured PEI squish`) for crisp edge anchoring, drops via `layer_change_gcode` (`M140 S45`) at Layer 6 (`Z = 1.40 mm`) to prevent `PLA` heat-creep softening over `15–30 hr` jobs, and optionally pre-cools (`M140 S30`) ~15 min before completion.
- **During Cool-Down (`21–24 °C`)**: Differential thermal contraction between rigid glassy `PLA` ($\alpha \approx 68 \times 10^{-6}\text{ K}^{-1}$) and spring-steel Textured PEI ($\alpha \approx 11 \times 10^{-6}\text{ K}^{-1}$) shears the micro-textured interface across the entire sheet. Once peeled at the corners, **all `1–132` parts ride out the front door together on one cohesive `PLA` carpet**.

### 1.2 Mandatory Prime-Tower `negative_part` Window + Rear Capture Bridge
BambuStudio refuses to slice (`Prime tower collides with objects`) if the `0.40 mm` `PLA` sled overlaps the Prime Tower's Layer-1 footprint, yet placing the Prime Tower outside the sled wastes `40 × 35 mm` of build area and leaves a stuck tower on the bed.
- **Rule**: Place `(wipe_tower_x, wipe_tower_y)` inside the rear-left sled quadrant and cut a `negative_part` box (`Z = [-0.05 .. +0.55 mm]`, `+2.5–3.0 mm` XY margin around the tower) **while preserving a solid `≥ 4.2 mm` `PLA` strap behind the cutout (`Y_sled_max - Y_cutout_max ≥ 4.2 mm`)**.
- **Why**: The Prime Tower prints directly onto bare PEI inside the cutout window (zero slicer collision), and when the sled pushes `-Y` off the front, **that rear `4.2 mm` `PLA` bar plows the cooled Prime Tower off the plate inside the sled pocket**.

### 1.3 Undercut Peel Mechanics & Sled Layout Escalation (`coupon -> half -> full`)
Pushing a `270 × 260 mm` sheet horizontally in shear requires `> 100 N` if any patch remains adhered (stalling CoreXY steppers), whereas **Mode-I vertical peeling** requires `< 8 N`.
- **`SledWedge_Z20.stl` (`20 mm` tall, rear `+Y` `32°` overhang from `Z = 10..20 mm`)**: Reinforced on its `-Y` face by `AntennaWedgeTriangle.stl` gussets. The H2D toolhead's front shroud (`~24 mm` forward `-Y` of the nozzle tip) tucks **underneath** the rear overhang at `Z = 1.0 mm` (`Y_nozzle = 292 mm`) and executes diagonal `+Z / -Y` lifts (`G1 Y283 Z15 F300 -> G1 Y268 Z45 F300`). Because `+Z` lowers the H2D bed away from the toolhead, the shroud **lifts the rear of the sled upward off the PEI** in `5` progressive wavefront passes (`Y = 268 -> 253 -> 250 -> 200 -> 180 -> 140`) before horizontal push-off.
- **Three Sled Layouts (Always Qualify via `coupon` First!)**:
  1. **`coupon` (`Stage-0 Qualification Mini-Sled`, `1–2` parts, `128–256 × 84–220 mm`)**: Compact `PLA` mini-sled + scaled `SledWedge_Z20` + Prime-Tower window. Mandatory for **empirical physical qualification** (`surface finish, dimensional fit, support release, and live bed-cool peel`) in `< 90 min` before committing `15–30 hr` full-plate runs.
  2. **`half` (`236 × 99 mm`, `X=[57..293], Y=[169..268]`)**: Uses `SledWedge_Z20` + `4×` gussets (`no Z40 levers`). Ideal for `1–35` medium or tall parts (`Z > 20 mm`).
  3. **`full` (`272.4 × 260 mm`, `X=[38.8..311.2], Y=[8..268]`)**: Adds **`2× AntennaLever_Front_Z40.stl`** (`Y = 0.24 mm` bonded to `1.0 mm` stiffener runners + `0.6 mm` front tie-bar) and **`2× SledLever_Rear_Z40.stl`** (`Y = 226..268 mm`). Pops all `4` corners loose (`with G28 X Y` re-homing after each lever) before center wedge peeling. Ideal for qualified high-density runs (`18–132+` parts).

---

## 2. Integrating `PLA` + `BVOH` & H2D Dual-Nozzle Isolation

### 2.1 Layer-2 `0.20 mm` `BVOH` Separation Pad (`Z = 0.40 .. 0.60 mm`)
When `TPU 90A/95A` or `PETG` prints directly onto `PLA` at `Z = 0.40 mm`, operators must peel each part off the sled by hand.
- **Zero-Touch Upgrade**: Elevate every production part to **`Z_min = 0.60 mm`** and place a **`0.20 mm` (`1` layer) `BVOH` pad (`part_X + 2 mm × part_Y + 2 mm`, `Z = [0.40 .. 0.60 mm]`, `100%` infill)** between the `0.40 mm` `PLA` sled and the part bottom.
- **Result**: `BVOH` fuses reliably enough to `PLA` below and `TPU` above to survive `20+ hr` printing and full ejection without shifting, then **snaps apart dry with zero stringing/scarring** or dissolves in warm water in minutes — zero blades, zero hand-trimming.

### 2.2 Zero-Gap `BVOH` Overhang & Internal Cavity Supports
For parts with overhangs (`> 45°`) or internal enclosed slots:
- `support_type = "normal(auto)"`, `support_style = "snug"`, `support_on_build_plate_only = "0"`
- `support_filament = BVOH`, `support_interface_filament = BVOH`
- `support_top_z_distance = "0"`, `support_bottom_z_distance = "0"` (`zero air-gap` prevents drooping underside perimeters)
- `support_interface_top_layers = "2"`, `support_interface_bottom_layers = "1"`, `support_interface_spacing = "0"`, `support_interface_pattern = "rectilinear_interlaced"`
- `flush_into_support = "1"`, `ooze_prevention = "0"`
- **Generic `BVOH` Guardrails**: `215 °C`, `filament_max_volumetric_speed = 4.0 mm³/s`, fan `50%`. Never put `PLA` supports inside enclosed `TPU` slots.

### 2.3 Bambu Lab H2D Dual-Nozzle Routing & Ejection-Post `PLA` Isolation Law
Always confine multi-nozzle layouts to the **H2D Shared Dual-Nozzle Printable Zone (`X ∈ [25, 325] mm`, `Y ∈ [0, 320] mm`, centered at `X = 175.0 mm`)**.

| Setup Scenario | Left Nozzle (`T0`, `group_id=0`, AMS) | Right Nozzle (`T1`, `group_id=1`, External / High-T) | Why This Exact Split Is Mandatory |
| :--- | :--- | :--- | :--- |
| **`TPU 95A / 90A` + `PLA` + `BVOH`** *(Standard Zero-Touch Elastomer)* | **Slot 1: `PLA`** (`220 °C`)<br>**Slot 3: `BVOH`** (`215 °C`) | **Slot 2: `TPU 95A`** (`8 mm³/s`) or **`TPU 90A`** (`2.8 mm³/s`) | `TPU` cannot feed through an AMS hub. `PLA` and `BVOH` are both rigid AMS-safe `1.75 mm` filaments within `5 °C` melt temp — co-hosting them on `T0` keeps `T1` 100% dedicated to clean `TPU` extrusion. |
| **`TPU 95A` + `PLA` Only** *(Fast Peel-Off Carpet)* | **Slot 1: `PLA`** (`220 °C`) | **Slot 2: `TPU 95A`** (`220 °C`) | Zero AMS swaps during print (`only T0 <-> T1` `5.6 s` nozzle toggle per layer). |
| **`PET-GF` / `PA-CF` / `ASA` + `PLA` (+ `BVOH`)** | **Slot 1: `PLA`** (`220 °C` — **Sled + ALL Wedges & Levers!**) | **Slot 2: `PET-GF` / `PA-CF`** (`290–300 °C` — **Parts ONLY!**) | Isolates `300 °C` abrasive polymer strictly to the parts (`Z ≤ part_max_z`) while `T0` prints the `PLA` sled **and all `Z20/Z40` ejection wedges/levers** cleanly at `220 °C` with zero high-temp open-air post stringing. |

> **Mandatory Ejection-Post `PLA` Isolation Law**:
> **NEVER** assign tall ejection wedges or `Z40` pry levers (`extending above part_max_z`) to `300 °C` `PET-GF`/`PA-CF` or `TPU`. Printing tall corner posts in `300 °C` `PET-GF` creates `130+` layers of `140–300 mm` open-air travels between corners, growing branching ooze trees on post edges and dropping abrasive strings across finished parts. Once `Z > part_max_z`, `T1` (`PET-GF`) must turn **off** so `T0` (`220 °C` `PLA`) finishes the upper lever towers cleanly with zero dual-nozzle swaps.

> **Critical H2D Active-Nozzle Kinematic Law ($\Delta X = +25.0\text{ mm}$)**:
> `machine_end_gcode` coordinates are relative to whichever nozzle printed `max_layer_z`:
> - **`T0` finishes highest (`Z_PLA_ejection ≥ Z_part_max`)**: $\Delta X = 0.0\text{ mm}$ (`Park = 175`, `Sweeps = [310, 275, 215, 155, 95, 40]`).
> - **`T1` finishes highest (`Z_part_max > Z_PLA_ejection`, e.g. tall Half-Plate parts)**: Add **`+25.0 mm` to every `X` coordinate** (`Park = 200`, `Sweeps = [335, 300, 240, 180, 120, 65]`).

---

## 3. Complete 7-Stage Final Ejection & Door Sequence

1. **Stage 1 — Pressure Relief & Hot/Cold Silicone Wipe**: `G1 E1 F300 -> G1 E-2 F1800`, `Z60`, `250 °C` hot wipe (`2× G150.1`), heaters off, cold wipe (`2× G150.1`).
2. **Stage 2 — Conditional Carbon VOC Scrub (`PET-GF`, `ASA`, `PA-CF`)**: `M145 P1` + `M106 P6 S255` (`300 s`), then `M145 P0` + `P2/P3 S255` (`120 s`) before opening the front door.
3. **Stage 3 — Mechanical Front Door Open (`;== begin open ==`)**: `G1 Z255 -> Z245 -> Z255 -> Z317 F600` (`or Z321 on z325 rigs`) `-> Z255 F600` depresses the bottom Z door-latch release.
4. **Stage 4 — 4-Fan Blast & Hysteresis-Defeating `M190` Loop**: `60× M190 S24` (`or 30× M190 S21`) + `10× M400 S60` contraction soak defeats Bambu firmware's `target + 4 °C` early-exit hysteresis.
5. **Stage 5 — 4-Corner Crowbar Lever Peel (`Full-Plate` Mode)**: Lifts `FL -> FR -> BR -> BL` `Z40` levers with `G28 X Y` re-homing after every lever.
6. **Stage 6 — Rear `SledWedge_Z20` Corner Crack, 5-Wavefront Peel, `-Y` Push & 6-Lane Sweeps**: Progressive peel (`Y268 -> Y140`), `20 mm` stepped push (`Y290 -> Y0`, ramping `Z1 -> Z4`), and `2 × 6` clearing/fan sweeps.
7. **Stage 7 — Mechanical Front Door Close (`;==close==`) & External Spool Retention**: `3× [Z319 <-> Z305]` pump strokes + `Z320` latch (`or Z324/Z325`), `Z45`, `G28 X Y`, and commented-out `M620 S65535 / S65279` when using External Spool (`TPU` / `PET-GF`).

---

## 4. Production Failure Guardrails & Empirical Qualification Protocol

1. **NEVER Ship `BambuStudio 02.02.x`-Compiled G-Code to `02.08+` H2D Printers**:
   - Slicing a `02.08 / 02.09` H2D project in an older `BambuStudio 02.02.02.56` binary silently strips `50+` modern H2D settings: `max_travel_detour_distance` drops `10 -> 0` (introducing **`143+` unretracted `> 8 mm` open-air `300 °C` travels** where `02.08+` had **`0`**), strips `H-1` nozzle-context flags from `M620 S0A H-1` / `T0 H-1`, and drops `monotonic_travel_into_wall = 45%` & `cooling_slowdown_logic = uniform_cooling`.
   - **Rule**: Always generate production `.3mf` assemblies with `--target-slicer bambu-studio-2.8` (the default) and slice final `.gcode.3mf` on **`BambuStudio >= 02.08`** or **`OrcaSlicer >= 2.5.3` (`BBL 2.8.0+`)**. Use `--target-slicer local-preview-2.2` strictly for legacy `02.02.x` geometry preview — `verify_ejection_plate.py --production` automatically blocks any `02.02.x` G-code from production release.
2. **Chopped-Fiber (`-GF` / `-CF`) Minimum Layer-Height Floor (`≥ 0.40 × nozzle_diameter`) & Low-Fan Relaxation**:
   - Chopped glass/carbon fibers (`150–300 µm` long) cannot turn cleanly inside `0.10 mm` (`25%` of `0.4 mm` nozzle) layers — protruding fibers plow and tear the thin melt skin into a chalky, rough surface. Simultaneously, raising `PET-GF` part cooling freezes plowed burrs before `300 °C` melt self-leveling.
   - **Rule**: Keep `-GF` / `-CF` layer height **`≥ 0.40 × nozzle_diameter`** (`≥ 0.16 mm` on `0.4 mm` nozzle; `≥ 0.24 mm` on `0.6 mm` nozzle) and preserve low `PET-GF` fan cooling (`5% min / 20% max`, `30 s` threshold, `reduce_fan_stop_start_freq = 0`) + `max_travel_detour_distance = 10 mm` + `reduce_crossing_wall = 1`.
3. **Curved & Branching Crest Integrity (`top_one_wall_type = "all top"` + `monotonicline`)**:
   - Keep `top_one_wall_type = "all top"` and `top_surface_pattern = "monotonicline"` so narrow curved crests (`2–4 mm` wide) receive a slow, uniform-width `Top surface` skin rather than being swallowed into fast `Inner wall` loops or concentric Y-junction cusps.
4. **Shared-`<object>` Assembly Scope Isolation (Forbid Object-Wide Height-Range Modifiers)**:
   - Never emit `Metadata/layer_config_ranges.xml` on merged sled assemblies (`enforced by Gate G8`). Apply overrides strictly inside `<part id="...">` elements in `Metadata/model_settings.config`.
5. **Plate-Type Temperature Parity (`Textured PEI` vs `Engineering Plate`)**:
   - Synchronize `textured_plate_temp` and `eng_plate_temp` (`50–55 °C -> 45 °C`) and default to `Textured PEI Plate` (`enforced by Gate G9`).
6. **Mandatory Stage-0 Coupon Qualification, Single-Variable Iteration & Full-Plate Uncropped Auditing**:
   - Change **at most `1–2` process variables** per revision against a known baseline.
   - Build & run a **Stage-0 Qualification Coupon (`--layout coupon`, `1–2` parts)** first to physically verify top-surface finish, dimensional accuracy, `BVOH` breakaway, and `M190` cold peel on hardware before scaling to `half` or `full` density.

---

## 5. Generalized Single-Part -> Qualified Production Plate Workflow

### Step 1: Build Stage-0 Physical Qualification Coupon (`--layout coupon`)
```bash
python3 ~/.gemini/config/skills/bambu-h2d-ejection-slicer/scripts/build_and_slice_h2d_plate.py \
  --input /path/to/single_part.stl \
  --output-3mf /path/to/Part_H2D_Coupon.3mf \
  --part-material PET-GF \
  --use-bvoh auto \
  --left-nozzle-diameter 0.4 \
  --right-nozzle-diameter 0.4 \
  --layout coupon \
  --layer-height 0.20 \
  --target-slicer bambu-studio-2.8
```

### Step 2: Scale Up Qualified Recipe to `half` or `full` Production Plate
```bash
python3 ~/.gemini/config/skills/bambu-h2d-ejection-slicer/scripts/build_and_slice_h2d_plate.py \
  --input /path/to/single_part.stl \
  --output-3mf /path/to/Part_H2D_Prod.3mf \
  --part-material TPU-95A \
  --use-bvoh auto \
  --bvoh-pad auto \
  --support-mode auto \
  --left-nozzle-diameter 0.4 \
  --right-nozzle-diameter 0.4 \
  --left-source ams \
  --right-source external \
  --layout auto \
  --count max \
  --target-slicer bambu-studio-2.8
```

### Step 3: Run 10-Gate Hardened Engineering & Toolpath Pathology Verifier
```bash
# 1. Verify .3mf assembly before slicing (Gates G1-G9 + pre-slice G10):
python3 ~/.gemini/config/skills/bambu-h2d-ejection-slicer/scripts/verify_ejection_plate.py \
  --production /path/to/Part_H2D_Prod.3mf

# 2. Verify compiled .gcode.3mf before release (All 10/10 Gates including 100%-plate G-code scan):
python3 ~/.gemini/config/skills/bambu-h2d-ejection-slicer/scripts/verify_ejection_plate.py \
  --require-sliced --production /path/to/Part_H2D_Prod.gcode.3mf
```

All **`10/10` gates** must pass:
- `G1_H2D_DualNozzle_Bounds` (`X ∈ [25..325], Y ∈ [0..320]`)
- `G2_PLA_Release_Sled` (`0.30–0.40 mm` monolithic `PLA` sheet)
- `G3_PrimeTower_Cutout_And_RearBridge` (`negative_part` window + `≥ 3.5 mm` rear `PLA` capture bar)
- `G4_BVOH_ZeroTouch_Integration` (`BVOH` co-hosted with `PLA` on `T0` + `0 mm` Z-gap)
- `G5_H2D_Nozzle_AMS_And_Lever_Material` (`no TPU on AMS T0` + **zero non-`PLA` tall ejection posts**)
- `G6_Part_Array_Collision_Free` (`0` part-to-wedge/lever/cutout overlaps)
- `G7_SevenStage_Door_And_Ejection_GCode` (`wipe + door open + M190 loop + push + sweeps + 3-stroke door close + dX bounds`)
- `G8_Assembly_Scope_And_Fiber_Physics` (`no object-wide height-range modifier` + `LH ≥ 0.40×nozzle on -GF/-CF` + `no wall_loops ≥ 4 swallowing Top surface`)
- `G9_Slicer_Version_And_PlateTemp_Parity` (`blocks 02.02 downgrade configs, 0 °C bed bugs, and 0 mm travel detour on high-temp polymers`)
- `G10_FullPlate_Toolpath_Pathology_Audit` (`100%-plate uncropped G-code scan verifying >= 02.08 binary, H-1 M620 context, 0 unretracted > 8 mm visible-shell travels, and active Top surface feature passes`)
