# Install Autobot Gemini on this Mac

Hand this ZIP to a ChatGPT or Codex session with local shell and desktop access. Ask it to install Autobot Gemini, name your preferred permission profile and follow the steps below. You can also run them yourself in Terminal.

## 1. Check the Mac

Extract the ZIP to a new empty folder. Open a terminal in the extracted folder containing this guide and run the check.

~~~sh
bash install.sh --check
~~~

Run setup as the person logged into the Mac desktop. It requires macOS 13 or later on Apple Silicon or Intel, the system Ruby, and an internet connection. A browser-only chat can guide the person through Terminal. Use their Mac for installation and their existing browser for Google sign-in.

## 2. Install the selected profile

- **Standard** uses CuaDriver's standard permissions and Antigravity's normal CLI controls. Run `bash install.sh`.
- **Trusted desktop** lets Gemini run commands and operate apps accessible to the logged-in user without routine approval prompts. When the person asks for this profile, run `bash install.sh --trusted-desktop`. Choose the matching Turbo preset in the desktop app in step 4.

The script installs the signed Google Antigravity desktop app and CLI and signed CuaDriver, or reuses compatible installations. It creates a per-user launcher, a CuaDriver login service and an Antigravity MCP entry named `autobot-gemini`. It checks the full SHA-256 for each download. Run the same command again to resume an interrupted installation. If setup reports a settings conflict, preserve that person's existing configuration and resolve the named conflict with them.

## 3. Connect the personal Google account

Open a local interactive Terminal and run the launcher.

~~~sh
~/.local/bin/autobot-gemini
~~~

Choose **Log in with Google** and select the person's own Google AI Ultra account in their browser. Check the plan and access to **Orchestrator (Carbon)**. Use personal subscription login throughout setup. If the account lacks the model, report that prerequisite. The installer does not purchase a plan.

Let the person enter passwords, passkeys or Touch ID in the first-party prompt. Keep account details and authentication codes out of chat and reports. If the CLI detects a custom provider, it names the settings conflict before launching. Use the person's preferred resolution for any existing Cloud setup.

## 4. Set up desktop control and voice

1. Open Antigravity with `~/.local/bin/autobot-gemini app`. If it was already running under a different account or billing environment, save work, quit the app normally and relaunch with this command.
2. Confirm the intended personal account and the Ultra plan in Antigravity. In account/model usage settings turn **AI credit overages** off. Select **This Computer** and **Orchestrator (Carbon)**. If trusted desktop was requested, select **Turbo** in the desktop permission preset and check the composer. For standard, use the ordinary permission preset.
3. In **System Settings > Privacy & Security**, enable **Accessibility** and **Screen Recording** (or **Screen & System Audio Recording**) for the installed **CuaDriver.app**. Use the signed copy in the user's Applications folder or /Applications. Let macOS handle permission and authentication prompts. After changing the grants run `~/.local/bin/autobot-gemini restart`.
4. In Antigravity, start **Gemini Live** with the sound-bars control. Allow microphone access if the person wants voice. Spoken audio goes to Google. Select the person's preferred input/output or keep working system defaults. When the app shows that it's listening, ask the person to say “Reply with voice test complete” and confirm they actually hear the reply. End the test call when finished.

## 5. Verify and hand off

~~~sh
~/.local/bin/autobot-gemini doctor
~/.local/bin/autobot-gemini verify --live
~~~

The live check captures a temporary local PNG, asks Gemini to list apps once through this MCP server, and checks its answer against the tool result. Google receives the installed/running app list. Local temporary test files are removed after the check. The person can choose `doctor --capture` for only the local capture check. Report that choice explicitly if the Gemini round trip is skipped.

Report the results for local control permissions, screen capture, actual Gemini tool invocation, account/overage setting, model/preset and audible voice reply. Report a missing grant, account entitlement, quota, tool failure or unconfirmed voice reply as pending. A successful install or a listening indicator alone proves only that step.

## Remove or change the setup

Run `~/.local/bin/autobot-gemini uninstall` to remove the harness launcher, its login service and its named MCP entry. Vendor apps, Google sign-in and macOS grants are managed separately. To revoke access, turn off CuaDriver in Privacy & Security and Antigravity in Microphone. If you enabled Turbo, change the preset in the app. To switch profiles, rerun the installer with the desired option and change the desktop preset to match.
