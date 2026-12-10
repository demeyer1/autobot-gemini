# Bambu Lab H2D Ejection Archetypes, PLA + BVOH Support Matrix, G-Code Reference & Failure Post-Mortems

This reference documents the generalized unmanned continuous-production architecture for Bambu Lab H2D dual-nozzle CoreXY printers, derived from multi-part `.3mf` CAD assemblies, compiled `.gcode.3mf` toolpaths, and physical print failure forensics.

---

## 1. Generalized Geometry Archetype Matrix

| Geometry Archetype | Typical Parts / Plate | Sled Layout | Sled Footprint (`X × Y × Z` mm) | Nozzle Routing (`Left [0]` vs `Right [1]`) | `PLA` + `BVOH` Support Strategy | Final Active Tool & $\Delta X$ |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- |
| **Archetype A: Small Elastomer Grommets / Mounts** | `50–132×` | **Full-Plate** (`4` levers + rear wedge) | `272.4 × 260 × 0.40` | `L[0]` AMS: `PLA` (+ optional `BVOH`)<br>`R[1]` Ext: `TPU 95A` | `0.40 mm` `PLA` sled + `0 mm` Z-gap snug `BVOH` or tree `PLA` supports | `T0` ($\Delta X = 0$) |
| **Archetype B: Enclosed-Slot Elastomer Brackets** | `15–24×` | **Full-Plate** (`4` levers + rear wedge) | `272.4 × 260 × 0.40` | `L[0]` AMS: `PLA` + `BVOH`<br>`R[1]` Ext: `TPU 95A` | **`0.20 mm` `BVOH` base interface (`Z=[0.40..0.60]`)** + `0 mm` Z-gap `BVOH` internal slot supports | `T0` ($\Delta X = 0$) |
| **Archetype C: Thin-Wall Curved Composite Rings** | `1–4×` | **Full / Contour Sled** | `~272–298 × 260–310 × 0.40` | `L[0]` AMS: `PLA`<br>`R[1]` High-Temp: `PET-GF` (`300 °C`) | `PLA` release sled decoupling `300 °C` `PET-GF` from `55→45 °C` bed; **all `Z20/Z40` posts strictly on `T0` `PLA`** | `T0` ($\Delta X = 0$) |
| **Archetype D: Tall Elastomer Adapters (`Z > 20 mm`)** | `20–35×` | **Half-Plate** (Rear wedge + `4` gussets) | `236.0 × 99.0 × 0.40` | `L[0]` AMS: `PLA` + `BVOH`<br>`R[1]` Ext: `TPU 95A` (`Z_max > 20`) | Grounded `BVOH` support posts + snug `0 mm` `BVOH` top interface (`rectilinear_interlaced`) | **`T1` ($\Delta X = +25.0$ mm)** |
| **Archetype E: Soft-Shore Elastomer Dampers (`TPU 90A`)** | `20–32×` | **Half-Plate** or **Full-Plate** | `236.0 × 99.0 × 0.40` | `L[0]` AMS: `PLA` + `BVOH`<br>`R[1]` Ext: `TPU 90A` (`2.8 mm³/s`) | **`0.20 mm` `BVOH` separation pads (`Z=[0.40..0.60]`)** under every `TPU 90A` part (`Z ≥ 0.60`) | **`T1` ($\Delta X = +25.0$ mm)** when `Z_part > 20` |

---

## 2. Canonical Ejection Hardware Primitives (`resources/primitives/`)

All four canonical UTF-8 ASCII STL meshes in `../resources/primitives/` are normalized to `1:1` millimeter world scale with `X` centered at `0.0`, `Y_min = 0.0`, `Z_min = 0.0`, `0` non-manifold edges, and **strictly assigned to `PLA` (`Slot 1`, `Left Nozzle T0`)**:

1. **`SledWedge_Z20.stl` (`123.24 × 9.34 × 20.00 mm`)**:
   - **Base (`Z = 0..10 mm`)**: `3.00 mm`-thick vertical wall (`Y_local = [0.00..3.00 mm]`) fused onto the rear `3.08 mm` of the `0.40 mm` `PLA` sled (`Y_world_min = Y_sled_max - 3.08 mm`).
   - **Rear Undercut Overhang (`Z = 10..20 mm`)**: Ramps backward `+6.34 mm` (`Y_local = [0.00..9.34 mm]`, ~`32°` self-supporting overhang) behind the sled (`up to Y_sled_max + 6.26 mm`).
   - **Why It Overhangs Backward**: The front lip of the H2D toolhead shroud (`~24 mm` forward `-Y` of the nozzle tip) slides **underneath** this rear overhang at `Z = 1.0 mm` (`Y_nozzle = 292 mm`) and executes coordinated `+Z / -Y` diagonal lifts (`G1 Y283 Z15 F300 -> G1 Y268 Z45 F300`). Because `+Z` lowers the H2D bed away from the stationary toolhead, the shroud hooks the overhanging lip upward relative to the PEI sheet, **peeling the sled vertically** before pushing it horizontally.
2. **`AntennaWedgeTriangle.stl` (`2.00 × 14.00 × 20.00 mm`)**:
   - Right-triangle front buttress gussets placed along the `-Y` face of `SledWedge_Z20` (`overlapping 1.2 mm into the wedge wall`). Prevents the `20 mm`-tall `PLA` wedge from bending forward during upward pry lifts.
3. **`AntennaLever_Front_Z40.stl` (`16.00 × 14.07 × 40.00 mm`)**:
   - Front-left and front-right first-class crowbar towers (`Y_world_min = 0.24 mm`, paired with `16 × 45 × 1.0 mm` `PLA` stiffener runners extending into the sled `Y = [10.5..55.5 mm]` and a `2.0 × 0.60 mm` front edge tie-bar `Y = [8.3..10.3 mm]`).
4. **`SledLever_Rear_Z40.stl` (`16.00 × 41.72 × 40.00 mm`)**:
   - Rear-left and rear-right `40 mm`-tall C-cantilever pry levers (`Y_world_max = Y_sled_max`).

---

## 3. H2D Dual-Nozzle Coordinate Kinematics ($\Delta X = +25.0\text{ mm}$ Rule)

- **Left Nozzle (`T0`, `group_id="0"`)** reaches `X ∈ [0, 325] mm` (`centerline offset = -12.5 mm` from toolhead shroud center).
- **Right Nozzle (`T1`, `group_id="1"`)** reaches `X ∈ [25, 350] mm` (`centerline offset = +12.5 mm` from toolhead shroud center).
- **Shared Dual-Nozzle Printable Area**: `X ∈ [25, 325] mm`, `Y ∈ [0, 320] mm` (`300 × 320 mm`, centered at `X = 175.0 mm`).
- **Case 1 (`T0` Left Nozzle Active at `max_layer_z`)**: $\Delta X = 0.0\text{ mm}$ (`Park = 175.0`, `Sweeps = [310, 275, 215, 155, 95, 40]`).
- **Case 2 (`T1` Right Nozzle Active at `max_layer_z`, when `Z_part_max > Z_PLA_ejection`)**: $\Delta X = +25.0\text{ mm}$ (`Park = 200.0`, `Sweeps = [335, 300, 240, 180, 120, 65]`).

---

## 4. Reference G-Code Blocks (Door Open, Cool-Down, Peel, Push, Door Close)

### A. Staged Mid-Print Bed Pre-Cooling (`layer_change_gcode`)
```gcode
;======== H2D layer_change ========
M73 L{layer_num+1}
M991 S0 P{layer_num} ;notify layer change
{if layer_num == 5}
    ; Drop bed from 50-55C initial anchor down to 45C steady-state
    M140 S45
{endif}
{if layer_num == pre_cool_layer}
    ; Optional pre-cool to 30C ~15 min before print completion to cut M190 wait
    M140 S30
{endif}
```

### B. Mechanical Front Door Open (`;== begin open ==`)
```gcode
;== begin open ==
G90
G1 Z255 F600   ; approach bottom actuator zone
G1 Z245 F600   ; 10 mm up-stroke to settle Z backlash / reset pawl
G1 Z255 F600   ; return to staging height
G1 Z317 F600   ; depress bottom door-open actuator (Z317..Z321 depending on rig calibration)
G1 Z255 F600   ; retract bed clear of actuator
;== end open ==
```

### C. Hysteresis-Defeating Bed Cool-Down (`M190` Loop)
```gcode
M106 S255        ; part cooling fan 100%
M106 P2 S255     ; aux part cooling fan 100%
M106 P3 S255     ; chamber exhaust fan 100%
M106 P9 S255     ; external toolhead fan 100%
; Repeat 12 blocks of 5x M190 S24 (or 6 blocks of M190 S21 for high-temp runs)
M190 S24
M190 S24
M190 S24
M190 S24
M190 S24
M400
M971 S11 C10 O0
...
M140 S0
```

### D. Mechanical Front Door Close (`;==close==`)
```gcode
;==close==
G1 Z255 F600
G1 Z245 F600
G1 Z255 F600
G1 Z319 F600   ; stroke 1 (use Z324 if rig calibrated to Z325 latch)
G1 Z305 F600
G1 Z319 F600   ; stroke 2
G1 Z305 F600
G1 Z319 F600   ; stroke 3
G1 Z305 F600
G1 Z320 F600   ; final 1 mm over-stroke to click magnetic door latch shut
G1 Z45 F1800   ; raise bed to ready height for next job
G28 X Y        ; re-home XY in case any sweep lost steps
;=== Close Finished ==
```

### E. Continuous Unmanned Loop Guard (External Spool Retention)
```gcode
; Commented out pulling back filament to avoid unloading External Spool filament
;M620 S65535
;T65535
;G150.2
;M621 S65535
;M620 S65279
;T65279
;G150.2
;M621 S65279
```

---

## 5. Hardware Failure Post-Mortem Matrix & 10-Gate Specification

| Failure Mode Observed on Hardware | Root Cause | `v2` Skill Engineering Fix & Verification Gate |
| :--- | :--- | :--- |
| **143 Unretracted `300 °C` Open-Air Travels & Missing `H-1` Nozzle Flags** | Slicing a `02.08+` H2D project inside an older `BambuStudio 02.02.x` binary silently drops `max_travel_detour_distance` from `10 -> 0`, strips `H-1` from `M620 S0A H-1`, and drops `monotonic_travel_into_wall` & `cooling_slowdown_logic`. | `build_and_slice_h2d_plate.py` defaults to `--target-slicer bambu-studio-2.8` (`02.08.02.61` schema, `max_travel_detour_distance=10`, `reduce_crossing_wall=1`). **`G9` & `G10`** reject `02.02.x` binaries and scan `100%` of layers for unretracted `> 8 mm` shell travels (`0` allowed). |
| **Chalky Abraded `PET-GF` Skin & Frozen Surface Burrs** | `0.10 mm` height-range layers (`25%` of `0.4 mm` nozzle) force `150–300 µm` chopped glass fibers to plow through thin melt skins, while elevated fan speeds freeze burrs before `300 °C` self-leveling. | Sets `MATERIAL_CATALOG["PET-GF"]` to `5–20% / 30 s`, raises hard `ValueError` if `layer_height < 0.40 * nozzle_diameter` on `-GF`/`-CF`, and enforces in **`G8`**. |
| **Missing `Top surface` on Curved Rings & Y-Junction Cusp Pimples** | `wall_loops = 4` + `top_one_wall_type = "not apply"` swallows `2.4 mm` curved crests into `85 mm/s` `Inner wall` loops (`0` `Top surface` beads), while `concentric` collides inward offsets along Y-branch medial axes. | Enforces `top_one_wall_type = "all top"` + `top_surface_pattern = "monotonicline"`. **`G8`** blocks `wall_loops >= 4` + `"not apply"`, and **`G10`** verifies `; FEATURE: Top surface` presence in compiled G-code. |
| **Horizontal Step Band Scar on `Z40` Ejection Levers** | Applying `Metadata/layer_config_ranges.xml` to the merged `<object>` assembly slices all 4 ejection levers at the modified layer height too (`+70%` excess retractions on levers). | **`G8`** strictly forbids `layer_config_ranges.xml` on merged sled `<object>` assemblies (`overrides must use <part>-scope only`). |
| **Branching Ooze Trees on Tall Corner Posts** | Printing `40 mm`-tall pry levers in `300 °C` `PET-GF` instead of `220 °C` `PLA` causes `135` layers of `137–299 mm` open-air `300 °C` corner-to-corner travels. | `build_and_slice_h2d_plate.py` assigns `100%` of sled/wedges/levers to `PLA` (`Slot 1`, `T0`). **`G5`** fails if any tall ejection wedge/lever (`Z ≥ 18 mm`) uses a non-`PLA` filament. |
| **Cropped-Viewport Confirmation Bias (`No Physical Coupon`)** | Inspecting only a cropped quadrant misses Y-junction cusps and lever banding; shipping a multi-variable unprinted plate directly to full density risks wasted machine hours. | Added `--layout coupon` (`Stage-0` `1–2` part fast physical qualification mini-sled), single-variable change discipline, and `100%`-plate uncropped G-code scanning in **`G10`**. |
