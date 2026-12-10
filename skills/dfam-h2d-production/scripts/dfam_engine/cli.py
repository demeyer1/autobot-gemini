"""CLI entrypoint for the DfAM & Bambu Lab H2D Production Expert."""

from __future__ import annotations

import argparse
import json
import sys

from .dual_compiler import run_full_dfam_pipeline
from .geometry_dfam import analyze_part_geometry, load_mesh_mm
from .material_db import MATERIAL_DB, optimize_process_parameters, resolve_material
from .plate_nester import nest_plate_high_density
from .redteam_sim import run_redteam_audit


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dfam", description="DfAM & Bambu Lab H2D Production Expert CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # 1. analyze-part
    p_an = sub.add_parser("analyze-part", help="Run 3D DfAM geometry, bore, overhang & orientation analysis")
    p_an.add_argument("input", help="Path to STL or 3MF part")
    p_an.add_argument("--preserve-pose", action="store_true")

    # 2. optimize-material
    p_mat = sub.add_parser("optimize-material", help="Return calibrated H2D process & polymer physics parameters")
    p_mat.add_argument("--material", required=True, help=f"Material key ({', '.join(sorted(MATERIAL_DB))})")
    p_mat.add_argument("--nozzle", type=float, default=0.4)
    p_mat.add_argument("--layer-height", type=float, default=None)
    p_mat.add_argument("--narrow-crests", action="store_true")
    p_mat.add_argument("--overhangs", action="store_true")

    # 3. nest-plate
    p_nest = sub.add_parser("nest-plate", help="Compute high-density H2D polygon packing & keepouts")
    p_nest.add_argument("input")
    p_nest.add_argument("--layout", default="auto", choices=["auto", "full", "half", "coupon", "direct_pei", "first_article_1x"])
    p_nest.add_argument("--gap", type=float, default=5.0)

    # 4. redteam-sim
    p_rt = sub.add_parser("redteam-sim", help="Run Adversarial Red-Team Simulation (G-Code MC + Beam/Thermal + MuJoCo)")
    p_rt.add_argument("archive", help=".3mf or .gcode.3mf path")
    p_rt.add_argument("--material", required=True)
    p_rt.add_argument("--pre-slice", action="store_true")
    p_rt.add_argument("--no-eject", action="store_true")
    p_rt.add_argument("--no-mujoco", action="store_true")

    # 5. full-pipeline
    p_fp = sub.add_parser("full-pipeline", help="Run full DfAM -> Optimize -> Parallel 1x First-Article + Nx Auto-Eject -> Red-Team")
    p_fp.add_argument("input", help="Input part (.stl or .3mf)")
    p_fp.add_argument("--material", required=True)
    p_fp.add_argument("--output-dir", required=True)
    p_fp.add_argument("--part-name", default=None)
    p_fp.add_argument("--layout", default="auto", choices=["auto", "full", "half", "coupon", "direct_pei"])
    p_fp.add_argument("--nozzle", type=float, default=0.4)
    p_fp.add_argument("--layer-height", type=float, default=None)
    p_fp.add_argument("--preserve-pose", action="store_true")
    p_fp.add_argument("--regime", default=None)

    args = ap.parse_args(argv)

    if args.cmd == "analyze-part":
        rep = analyze_part_geometry(args.input, preserve_supplied_pose=args.preserve_pose)
        print(json.dumps(rep.to_dict(), indent=2))
        return 0

    if args.cmd == "optimize-material":
        mat = resolve_material(args.material)
        res = optimize_process_parameters(
            mat,
            nozzle_diameter=args.nozzle,
            requested_layer_height=args.layer_height,
            has_narrow_curved_crests=args.narrow_crests,
            has_critical_overhangs=args.overhangs,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "nest-plate":
        mesh = load_mesh_mm(args.input)
        plan = nest_plate_high_density(mesh, layout_mode=args.layout, part_gap_mm=args.gap)
        print(json.dumps(plan.to_dict(), indent=2))
        return 0

    if args.cmd == "redteam-sim":
        rep = run_redteam_audit(
            args.archive,
            args.material,
            require_sliced=not args.pre_slice,
            expect_ejection=not args.no_eject,
            run_mujoco=not args.no_mujoco,
        )
        print(json.dumps(rep.to_dict(), indent=2))
        return 0 if rep.overall_pass else 2

    if args.cmd == "full-pipeline":
        res = run_full_dfam_pipeline(
            args.input,
            args.material,
            args.output_dir,
            part_name=args.part_name,
            layout_mode=args.layout,
            nozzle_diameter=args.nozzle,
            layer_height=args.layer_height,
            preserve_pose=args.preserve_pose,
            ejection_regime_override=args.regime,
        )
        print(json.dumps(res, indent=2))
        return 0 if res["all_redteam_passed"] else 2

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
