# Ejection Regimes, Mechanical Failure Modes & Hardware Audit Guardrails

---

## 1. Choosing the Right Ejection Regime by Polymer Physics

| Regime | Target Materials | Release Mechanism | Hardware Stack | Thermal Sequence |
| :--- | :--- | :--- | :--- | :--- |
| **`pla_sled_full`** | `TPU 95A`, `PET-GF`, `PETG`, `PLA` (high-density short/medium parts) | Differential CTE shear (`PLA 68 ppm/K` vs `PEI 11 ppm/K`) + Mode-I corner & wedge peel | `0.40 mm` `PLA` sheet (`272.4 x 260 mm`), `SledWedge_Z20`, `4x` gussets, `4x Z40` levers, stiffeners, front tie-bar, PT negative cutout (`>=4.5 mm` rear strap) | `50-55 C` L1 -> `M140 S45` L6 -> `M140 S30` pre-cool -> 4-fan blast + `60x M190 S24` + `G4 S60` |
| **`pla_sled_half`** | Tall parts (`Z > 25 mm`) or lower-count heavy parts (`PET-GF`, `TPU`) | Differential CTE shear + rear Mode-I wedge lift | `0.40 mm` `PLA` half-sheet (`236 x 99 mm`), `SledWedge_Z20`, `4x` gussets, PT cutout | Same as `pla_sled_full` |
| **`pla_sled_bvoh_zerotouch`** | `TPU 95A/90A` or `PETG` with overhangs/internal slots | `0.40 mm` `PLA` sled + `0.20 mm` Layer-2 `BVOH` pad (`Z=0.40..0.60`) + `0 mm` `BVOH` supports | Same sled + `BVOH` separation pads under every part (`Z_min = 0.60 mm`) | Same as `pla_sled_full`; parts snap dry or dissolve cleanly |
| **`direct_pei_heated_tpu`** | Standalone `TPU 95A/90A` without `PLA` sled | Rubbery softening (`~95 C`, fans `OFF`) reduces `TPU`-PEI peel strength before stepped low-Z push | Bare Textured PEI, `no` `PLA` sled, unobstructed rear push lanes | Print at `35 C` bed -> `M106 S0` -> `M190 S95` + `G4 S120` -> stepped `-Y` push + `2x6` sweeps |
| **`direct_pei_thermal_shock_push`** | `PC-ABS`, `PC-FR`, `ASA`, `PA6-CF`, `PAHT-CF` (`bed >= 90 C`) | High-T chamber print -> VOC scrub -> cold-shock `M190 S21` PEI contraction release -> multi-lane push | Bare Textured PEI + `5 mm` outer brim (`PLA` sled strictly forbidden!) | `100-110 C` bed + `55-60 C` chamber -> `M145 P1` VOC scrub -> `M190 S21` cool -> push + sweeps |

---

## 2. Empirical Post-Mortem Failure Guardrails (Verified Against Hardware Failures)

1. **Never Assign Ejection Levers or Wedges to Flexible `TPU` or `300 C PET-GF`**:
   - *Elastomer Lever Buckling*: Reassigning ejection fixtures from `PLA` to `TPU 95A` to save nozzle changes causes mechanical failure: under a `12 N` Mode-I peel load, a `40 mm` `TPU 95A` cantilever lever (`E = 26 MPa`) deflects `~7.4 mm` and buckles instead of prying the sled off the bed (vs `0.06 mm` for `PLA` at `E = 3200 MPa`).
   - *High-Temp Post Ooze*: Printing `Z40` posts in `300 C PET-GF` creates 130+ layers of `140-300 mm` open-air corner travels, growing abrasive ooze whiskers across parts. Keep **100% of ejection posts on `T0` `PLA`**.
2. **Never Compile Production H2D Plates with `BambuStudio 02.02.x`**:
   - Silently strips `50+` modern H2D settings (`max_travel_detour_distance` drops `10 -> 0`, `H-1` nozzle flags stripped, `cooling_slowdown_logic` dropped). Always compile with OrcaSlicer `>= 2.5.3` (`BBL 2.8.0+`) or BambuStudio `>= 02.08.02.61`.
3. **Never Emit Object-Wide `Metadata/layer_config_ranges.xml` on Merged Sled Assemblies**:
   - Slices all `Z40` ejection levers at the modified layer height, creating horizontal step scars and `+70%` excess retractions. Apply per-part settings only via `<part id="...">` in `Metadata/model_settings.config`.
4. **Always Preserve `>= 3.5 mm` (`>= 4.5 mm` Target) Solid `PLA` Strap Behind Prime-Tower Cutout**:
   - The `negative_part` window prevents Layer-1 Prime-Tower collision, and the rear `PLA` strap plows the cooled Prime Tower out inside the sled pocket during `-Y` push-off.
5. **Always Qualify Geometrically & Thermally via Singular First Article + Physical Coupon**:
   - Always generate a `1x` non-ejecting First Article alongside the `Nx` high-density self-ejecting plate so dimensional tolerances, hole clearances, and surface finish can be validated independently before unmanned runs.
6. **Empirical Stepper-Limit Proof for Mode-I Peel & Rear Sled Sweep (`70 N` vs `74.2–84.4 N`)**:
   - Bench peel-force testing shows `TPU 95A` pull-off force from `PLA` at `27–28 C` reaches **`74.2–84.4 N`** (broad base) and `20.3–46.6 N` (purge tower), exceeding the H2D **`70 N` X/Y stepper holding limit** (`Z = 1200 N`), while bed temperature drops of `5 C` (`50 -> 40 C`) cut adhesion ~50% per `5 C`. Pure X/Y strikes therefore stall on flat parts (`(max_X + max_Y) / 2 > max_Z`), whereas `Z40` Mode-I pry levers + `SledWedge_Z20` + `0.20 mm` `BVOH` zero-touch separation pads release parts reliably.
7. **OrcaSlicer `2.5.3` / BambuStudio `02.09.x` Multi-Nozzle & Prime-Pocket Discipline**:
   - Set `<metadata name="Application">OrcaSlicer-2.5.3</metadata>` and explicit H2D `printable_area` / `printable_height` / `extruder_printable_area` in `Metadata/project_settings.config` (otherwise OrcaSlicer triggers `shrink_to_new_bed` `{75, 60}` and shifts parts off-bed).
   - Map `filament_maps` (`"1 2 1"`) to 1-based physical nozzles (`1` or `2`), never slot count (`3`), place the rear-left prime tower in the `(28.0, 274.0)` sled cutout with `support_filament="1"` (`PLA` trunk) + `support_interface_filament=bvoh_idx` (`flush_into_support="0"`) and dedicated `X=46.0+dx` push sweep, and set `<object extruder=2>` explicitly on single-part `[BVOH, Part]` First-Article assemblies so OrcaSlicer does not simplify the object onto `T0` `PLA` flow (`22.85 mm^3/s`).
