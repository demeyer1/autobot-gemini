# Polymer Physics, Rheology & Bambu Lab H2D Process Parameters

This reference grounds the `dfam-h2d-production` skill in polymer physics, Bambu Lab H2D dual-nozzle hardware geometry, and OrcaSlicer `BBL 2.8.0+` / BambuStudio `02.08+` process defaults.

---

## 1. Bambu Lab H2D Hardware Kinematics

- **Physical Bed Size**: `350 x 320 mm` (`Z_max = 325 mm` right nozzle, `320 mm` left nozzle).
- **Dual-Nozzle X Offset**: `25.0 mm` center-to-center spacing between Left (`T0`) and Right (`T1`).
  - Left Nozzle (`T0`) Reach: `X in [0, 325] mm`, `Y in [0, 320] mm`
  - Right Nozzle (`T1`) Reach: `X in [25, 350] mm`, `Y in [0, 320] mm`
  - **Shared Dual-Nozzle Printable Zone**: `X in [25, 325] mm`, `Y in [0, 320] mm` (`300 x 320 mm`, centered at `X = 175.0 mm`).
- **Toolhead Shroud Collision Envelope**: Approximately `[-26..+26] mm` in X and `[-24..+18] mm` in Y around the active nozzle tip. The front shroud lip (`~24 mm` forward `-Y` of nozzle) is what tucks underneath `SledWedge_Z20`'s rear overhang during Mode-I peel lifts.
- **Active-Nozzle Kinematic Rule ($\Delta X = +25.0\text{ mm}$)**:
  - `machine_end_gcode` runs in the coordinate frame of whichever nozzle printed `max_layer_z`.
  - If `T0` (`PLA`) finishes at or above `Z_part_max`, $\Delta X = 0.0\text{ mm}$ (`Park = 175.0`, `Sweeps = [310, 275, 215, 155, 95, 40]`).
  - If `T1` (`TPU` / `PET-GF` / `PC-ABS`) finishes strictly above `Z_PLA_max`, add **`+25.0 mm` to every X coordinate** (`Park = 200.0`, `Sweeps = [335, 300, 240, 180, 120, 65]`).

---

## 2. Polymer Thermal, Mechanical & Rheological Reference Matrix

| Material | $T_g$ (C) | HDT @ 0.45 MPa (C) | CTE ($10^{-6}\text{ K}^{-1}$) | $E_{25^\circ\text{C}}$ (MPa) | Nozzle (C) | PEI Bed (C) | Chamber (C) | Max MVS ($\text{mm}^3/\text{s}$) | Min LH Ratio | AMS Safe? | Drying |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **PLA Basic** | 58 | 56 | 68 | 3200 | 220 | 55 -> 45 | 0 | 21.0 | 0.20x | Yes | 50 C / 4h |
| **PETG / PETG-HF** | 80 | 72 | 65 | 2100 | 245 | 70 | 0 | 14.0 | 0.20x | Yes | 65 C / 8h |
| **PET-GF** | 82 | 130 | 28 | 5200 | 300 | 55 -> 45 (on PLA) | 0 (VOC scrub) | 9.5 | **0.40x** | Yes (hardened) | 80 C / 10h |
| **TPU 95A** | -35 | 55 | 145 | 26 | 220 | 50 -> 45 (on PLA) or 35 (direct) | 0 | **3.5** | 0.30x | **NO (External)** | 70 C / 8h |
| **TPU 90A** | -40 | 48 | 160 | 14 | 220 | 50 -> 45 (on PLA) | 0 | **2.8** | 0.35x | **NO (External)** | 70 C / 8h |
| **TPU 95A HF** | -30 | 58 | 140 | 28 | 230 | 50 -> 45 (on PLA) | 0 | 9.0 | 0.30x | **NO (External)** | 70 C / 8h |
| **ASA** | 100 | 94 | 85 | 2150 | 260 | 100 | 55 | 16.0 | 0.25x | Yes | 80 C / 8h |
| **PC-ABS** | 110 | 112 | 74 | 2300 | 275 | 110 -> 105 | 60 | 11.0 | 0.25x | Yes | 80 C / 8h |
| **PC-FR** | 125 | 118 | 68 | 2400 | 280 | 110 | 60 | 10.0 | 0.25x | Yes | 85 C / 10h |
| **PA6-CF** | 55 | 175 | 32 | 6200 | 275 | 100 | 60 | 8.0 | **0.40x** | **NO (Drybox Ext)** | 80 C / 12h |
| **PAHT-CF** | 72 | 194 | 28 | 5800 | 290 | 100 | 60 | 8.0 | **0.40x** | Yes (hardened) | 85 C / 12h |
| **BVOH** | 68 | 60 | 75 | 1800 | 215 | 55 -> 45 | 0 | 4.0 | 0.25x | Yes (dry AMS) | 45 C / 4h |

---

## 3. Non-Negotiable Material & Slicer Laws

1. **Chopped-Fiber (`-GF` / `-CF`) Minimum Layer Height (`>= 0.40 x nozzle_diameter`)**:
   - Glass/carbon fibers (`150-300 um` length) cannot bend cleanly inside `< 0.16 mm` layers on a `0.4 mm` nozzle (`0.24 mm` on `0.6 mm` nozzle). Sub-floor layers plow and abrade the melt skin.
   - Keep `PET-GF` fan cooling low (`5% min / 20% max`, `30 s` threshold, `reduce_fan_stop_start_freq = 0`) so `300 C` beads self-level before freezing.
2. **Elastomer (`TPU`) Column-Buckling & AMS Rules**:
   - Never route `TPU 90A / 95A` through an AMS hub; always assign to External Spool (`T1` Right Nozzle) and keep commented-out `;M620 S65535` unload guards in `machine_end_gcode`.
   - Cap instantaneous volumetric flow `<= 3.5 mm^3/s` (`TPU 95A`) or `<= 2.8 mm^3/s` (`TPU 90A`), retraction `<= 1.2 mm @ <= 22 mm/s`, and `z_hop = 0` to eliminate stringing and drive-gear buckling.
3. **High-Temp Enclosure (`PC-ABS`, `PC-FR`, `ASA`, `PA6-CF`, `PAHT-CF`)**:
   - Bed temperature `100-110 C` exceeds `PLA` $T_g$ (`58 C`): **NEVER** pair these materials with a `PLA` release sled.
   - Enforce active chamber heating (`M191 S55..60`), `0%` part & aux fan on structural layers (`PC-ABS`/`PC-FR`), `5 mm` outer brim, and post-print carbon VOC scrub (`M145 P1` + `M106 P6 S255` 300 s) before opening the front door.
4. **Curved & Branching Crest Integrity**:
   - Always set `top_one_wall_type = "all top"` and `top_surface_pattern = "monotonicline"` (with `wall_loops <= 3` on thin ribs) so narrow `2-4 mm` crests receive uniform `Top surface` passes instead of inner-wall swallowing or concentric cusp pimples.
5. **Dual-Nozzle `T0` vs `T1` Isolation (`PLA` + `BVOH` Co-Hosting)**:
   - Co-host `PLA` (`220 C`) and `BVOH` (`215 C`) on Left Nozzle `T0` (AMS), isolating `TPU` or `300 C` `PET-GF` cleanly on Right Nozzle `T1`.
   - Set `BVOH` overhang supports to `support_top_z_distance = 0`, `support_bottom_z_distance = 0`, `support_style = "snug"`, `support_interface_pattern = "rectilinear_interlaced"`, and `flush_into_support = 1`.
