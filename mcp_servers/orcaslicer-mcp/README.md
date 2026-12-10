# OrcaSlicer & Bambu Lab MCP Server (`orcaslicer-mcp`)

Self-contained Python stdio MCP server wrapping `/Applications/OrcaSlicer.app` (or `ORCASLICER_APP` environment override) on macOS Apple Silicon for headless 3D printing workflows in Antigravity.

## Exposed MCP Tools

1. `orcaslicer_info` — Reports OrcaSlicer binary status, version, `.opc` bundle CRC32, and discovered Bambu Lab printer models (including H2D, X1C, P1S, A1, A1 mini).
2. `list_bambu_profiles` — Searches machine, process, and filament presets directly from OrcaSlicer's `ZCRO` v2 `.opc` binary cache (`BBL.opc` + `OrcaFilamentLibrary.opc`) with full `inherits` and `includes` flattening.
3. `inspect_mesh` — Inspects binary/ASCII `.stl` and multi-object `.3mf` meshes (dimensions in mm, bounding box, triangle/vertex count, object/plate counts, plus headless `--inspect-mesh` groundable face counts).
4. `slice_plate` — Runs OrcaSlicer CLI headlessly inside an isolated temporary `--datadir` to compile `.gcode.3mf` plates with optional layer height, infill, support, brim, wall-loop, process, and filament overrides.
5. `verify_bambu_plate` — Audits `.gcode.3mf` archives across 9 structural and safety checks (ZIP CRC, non-empty G-code, MD5 manifest parity, `slice_info.config` XML, printer/nozzle metadata, Bambu `G28`/`M1002` blocks, positive extrusion, sane `170–320 °C` nozzle / `0–120 °C` bed temperatures, and build-volume bounds).
6. `slice_non_planar_conical` — Executes 3-axis non-planar conical pre-warp (`z' = z + tan(alpha)*r`, `alpha <= 22°` inside H2D ~`26°` shroud clearance), slices via OrcaSlicer, and inverse-transforms G-code `(X, Y, Z', E)` back to curved physical `Z` while conserving extruded polymer volume.

## Safety Guarantees

- Executes OrcaSlicer strictly headlessly with an ephemeral `tempfile.TemporaryDirectory()` for `--datadir` and `--logfile`, leaving user GUI configurations untouched.
- Never modifies `/Applications/BambuStudio.app` or `~/Library/Application Support/BambuStudio`.
- Never initiates LAN, cloud, or MQTT physical print jobs (zero printer IPs, serials, or access codes).
