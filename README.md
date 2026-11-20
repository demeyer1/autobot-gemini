# Autobot Gemini

Run Gemini on your Mac with a terminal, desktop control and two-way voice. Google Antigravity runs the agent, CuaDriver operates your Mac, and Google handles model inference. Anyone can download and run the installer.

## Install with ChatGPT

1. [Download the installer ZIP](./autobot-gemini.zip?raw=true).
2. Attach the ZIP to a ChatGPT or Codex session that can use the terminal and desktop **on the Mac you want to set up**.
3. Paste this request.

> Install Autobot Gemini on this Mac. Read CHATGPT-SETUP.md in the ZIP and follow it. Use the trusted desktop profile so Gemini can run commands and control my apps without routine prompts. Use my personal Google subscription with credit overages off. Help me finish sign-in, macOS permissions and the voice test. Tell me which checks passed.

You'll need a logged-in Mac running macOS 13 or later, internet access, and a personal Google AI Ultra account with access to Orchestrator (Carbon) and Gemini Live. The installer includes Apple Silicon and Intel downloads. For voice, you'll need a microphone and speakers or headphones.

**Trusted desktop gives Gemini access to apps and files available to your Mac login.** For the standard profile, replace the trusted-desktop sentence in the request with “Use the standard profile and keep normal permission prompts.”

## Install from Terminal

Unzip the download, open Terminal in the extracted folder and run the following.

~~~sh
bash install.sh --check
bash install.sh --trusted-desktop
~~~

For the standard profile, run `bash install.sh` without the flag. Follow the [setup guide](./CHATGPT-SETUP.md) for sign-in, desktop settings, macOS permissions and verification. If your chat only accepts files and cannot run commands on your Mac, it can walk you through these steps.

## Use the harness

| Command | What it does |
| --- | --- |
| ~/.local/bin/autobot-gemini | Start the Gemini CLI with subscription billing settings |
| ~/.local/bin/autobot-gemini app | Open the Antigravity desktop app |
| ~/.local/bin/autobot-gemini doctor | Check the local service and macOS grants |
| ~/.local/bin/autobot-gemini verify --live | Check local screen capture and a real Gemini-to-Cua tool call |
| ~/.local/bin/autobot-gemini uninstall | Remove the harness command, service and MCP entry |

New vendor apps install in your Applications folder. The installer can reuse signed copies already on the Mac. It adds one named MCP server to Antigravity and a login service that listens on a private Unix socket. The CLI applies its settings per session.

The live check sends the local app list to Google through Antigravity. It compares Gemini's reply with CuaDriver's result. The screen check uses a temporary local PNG. To test voice, start Gemini Live in Antigravity, say a short phrase and listen for the answer.

## Verify the download

Download [SHA256SUMS](./SHA256SUMS) into the same folder as the ZIP. Run the following there.

~~~sh
shasum -a 256 -c SHA256SUMS
~~~

The package contains the setup guide and four source files. The installer checks pinned vendor downloads and Apple code signatures before installing them. To build the ZIP from this repository, run `python3 build.py`. To run the offline regression checks, use `ruby test_harness.rb`.
