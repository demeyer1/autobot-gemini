---
name: dfam-h2d-production
description: Dedicated on-demand Design for Additive Manufacturing (DfAM) and Bambu Lab H2D self-ejecting production expert. Optimizes material/process parameters, analyzes 3D geometry (orientations, bores, overhangs, narrow crests), packs quality-first high-density H2D plates, runs a coupled Monte Carlo toolpath + MuJoCo 3D ejection Red-Team simulator, and compiles in parallel both a singular (1x non-ejecting) First Article and an Nx high-density self-ejecting H2D plate (.3mf + .gcode.3mf). Use whenever designing, optimizing, red-teaming, or scaling parts for Bambu Lab H2D production.
---

# Dedicated On-Demand DfAM & Bambu Lab H2D Self-Ejection Expert

This skill turns any single 3D part (`.stl` or `.3mf`) and target polymer into two verified, production-ready Bambu Lab H2D deliverables compiled **in parallel**:
1. **Singular Non-Ejecting First Article** (`<Part>_H2D_FirstArticle_1x_NoEject.3mf` + `.gcode.3mf`) for immediate dimensional, surface-finish, and fit qualification.
2. **High-Density Self-Ejecting H2D Production Plate** (`<Part>_H2D_HighDensity_AutoEject_<Nx>.3mf` + `.gcode.3mf`) packed for quality and thermal balance, outfitted with a physics-matched ejection system, and cleared by our coupled **Red-Team Simulator**.

All execution runs through the self-contained CLI at `~/.gemini/config/skills/dfam-h2d-production/scripts/dfam` (backed by an optional `.venv` installed from `requirements.txt` with `numpy`, `scipy`, `trimesh`, `shapely`, `mujoco`, `networkx`, `pytest` and headless OrcaSlicer `2.5.3+`).

For polymer physics matrices and H2D kinematics, read [polymer_physics_and_h2d_parameters.md](references/polymer_physics_and_h2d_parameters.md). For ejection regime selection and empirical post-mortem guardrails, read [ejection_regimes_and_failure_modes.md](references/ejection_regimes_and_failure_modes.md).

---

## End-to-End Expert Workflow

### 1. Run the Complete Pipeline (`full-pipeline`)
```bash
~/.gemini/config/skills/dfam-h2d-production/scripts/dfam full-pipeline \
  /path/to/part.stl \
  --material TPU-95A \
  --output-dir /path/to/out_dir
```
*(If running for the first time, `~/.gemini/config/skills/dfam-h2d-production/scripts/dfam --bootstrap-venv` automatically creates `.venv` and installs `requirements.txt` via `uv` or `pip`.)*

Useful flags:
- `--material`: `PLA`, `PETG`, `PET-GF`, `LW-PET-FLEX`, `TPU-95A`, `TPU-90A`, `TPU-95A-HF`, `ASA`, `PC-ABS`, `PC-FR`, `PA6-CF`, `PAHT-CF`
- `--layout`: `auto` (default), `full`, `half`, `coupon`, `direct_pei`
- `--nozzle`: `0.4` (default), `0.6`, `0.2`
- `--layer-height`: optional override (enforces `>= 0.40 * nozzle` on `-GF`/`-CF`)
- `--preserve-pose`: lock the input mesh orientation instead of auto-scoring 6 canonical poses
- `--regime`: optional override (`pla_sled_full`, `pla_sled_half`, `pla_sled_bvoh_zerotouch`, `direct_pei_heated_tpu`, `direct_pei_thermal_shock_push`)

### 2. Modular Subcommands (When Inspecting or Red-Teaming Individually)
```bash
# Geometry DfAM audit (orientations, bores, overhangs, narrow crests, wall thickness)
dfam analyze-part /path/to/part.stl

# Material & H2D process parameter optimization
dfam optimize-material --material PET-GF --nozzle 0.4 --narrow-crests

# High-density 2D polygon nesting + keepouts + serpentine travel tour
dfam nest-plate /path/to/part.stl --layout auto --gap 5.0

# Standalone Adversarial Red-Team Simulation (G-code MC + Beam/Thermal + MuJoCo 3D)
dfam redteam-sim /path/to/plate.gcode.3mf --material TPU-95A
```

---

## What the Red-Team Simulator Must Pass (13 Checks Across Gates `R1..R10`)

1. **`R1_Slicer_Integrity`**: Verifies `OrcaSlicer >= 2.5` or `BambuStudio >= 02.08` (blocks `02.02.x` binaries that strip travel detours and `H-1` nozzle flags).
2. **`R2_Scope_Isolation`**: Blocks object-wide `Metadata/layer_config_ranges.xml` on merged sled assemblies.
3. **`R3_LayerHeight_And_Crests` & `R3b_TopSurface_Crest_Swallow`**: Enforces `-GF`/`-CF` `LH >= 0.40 * nozzle_diameter` and `top_one_wall_type = "all top"` + `monotonicline`.
4. **`R4_Ejection_Fixture_Rigidity`**: Enforces `T0` `PLA` on 100% of sleds, wedges, gussets, and `Z40` pry levers; rejects non-rigid `TPU` levers (`delta > 0.5 mm`) and `300 C` `PET-GF` posts.
5. **`R5_Thermal_Sled_Compatibility`**: Blocks `PLA` sleds on `> 65 C` steady beds (`PC-ABS`, `PC-FR`, `ASA`, `PA-CF`).
6. **`R6_H2D_Printable_Bounds`, `R6b_Floating_Islands` & `R6c_Shell_Travel_Crossings`**: Confines all extrusions inside H2D bounds (`[0..350] x [0..320] mm`, shared dual-nozzle `[25..325]`), flags unsupported per-layer island jumps, and bounds open-air wall crossings.
7. **`R7_MonteCarlo_Flow_Buckling` & `R7b_Thermal_LayerTime_And_Warp`**: Runs `N=2000` volumetric flow perturbations across 100% of G-code extrusions (including leading-dot floats and exact `r * dtheta` `G2`/`G3` arcs) against per-slot `MVS` / TPU column-buckling caps, plus `p10` layer-time cooling & thermal warp checks.
8. **`R8_Bore_Clearance`**: Checks 100% of emitted support points against detected nominal cylindrical bores.
9. **`R9_SevenStage_Ejection_GCode` / `R9_FirstArticle_NoEject`**: Verifies 7-stage door open/thermal-release/peel/push/sweep/door-close & exact `+25 mm` `T1` vs `T0` offset on production plates (plus prime-tower `X=46.0+dx` sweep on `pla_sled`), and safe stock end G-code on First Articles.
10. **`R10_MuJoCo_3D_Ejection_Replay`**: Executes 5 perturbed-friction headless MuJoCo 3D rigid-body push scenarios across reconstructed multi-model `3D/Objects/*.model` bodies confirming `0` jammed or retained bodies on the bed.
