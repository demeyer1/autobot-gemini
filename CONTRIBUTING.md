# Contributing & Extending `autobot-gemini`

Forking and customizing `autobot-gemini` is intentionally designed to survive upstream upgrades without merge conflicts.

## How to Extend Without Breaking Upgrades

1. **Add Custom Skills**: Drop your own skill folders into `~/.gemini/config/skills/<your-skill>/SKILL.md`. `deploy/install_or_upgrade.py` only refreshes the explicitly listed public skill folders and never deletes or modifies your custom skills.
2. **Add Custom MCP Servers**: Add your own servers to `~/.gemini/config/mcp_config.json`. `deploy/merge_configs.py` updates only `cua-driver`, `api-brain`, and (when enabled) `orcaslicer`, preserving every other entry verbatim.
3. **Add Custom `GEMINI.md` Rules**: Place your personal rules anywhere *outside* the fenced `<!-- BEGIN AUTOBOT-GEMINI ... --> ... <!-- END AUTOBOT-GEMINI -->` block. Upgrades replace only the fenced block atomically.

## Submitting Pull Requests

Before opening a PR:
1. Run the fail-closed privacy & structural gate (must pass with `0 findings`):
   ```bash
   python3 security/privacy_gate.py --root . --git-history
   ```
2. Run offline verification suites:
   ```bash
   cd mcp_servers/api-brain-mcp && API_BRAIN_GEMINI_API_KEY=dummy python3 -m pytest -q test_api_brain.py
   cd ../orcaslicer-mcp && python3 -m pytest -q test_orcaslicer.py
   python3 ../../skills/high-speed-text-triage/scripts/triage_messages.py self-test
   ```
3. Never commit hardcoded `/Users/<name>` paths, real emails, real phone numbers, API keys, SQLite ledgers, binary `.3mf`/`.gcode` files, or binary `.stl` files containing custom headers (use UTF-8 ASCII `.stl` meshes).

## Share Your Routing Profiles & Skills
Open a GitHub Discussion or Issue to share custom routing workflows, new MCP servers, or printer profiles—great community recipes are highlighted in upcoming releases!
