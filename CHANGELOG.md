# Changelog

All notable changes to the RaidR project are documented in this file.

## [1.5.1] - 2026-12-17

### Added & Fixed
- **Star Bonus Claim Button Template:** Added `starbonus_claim.png` (and `claim_btn.png` fallback) to `_handle_chest_claim_on_frame()` so the new `[chest icon] Claim` button is detected and claimed reliably.
- **Auto-Pick Event Reward (Settings Toggle):** Added an **Auto-pick event reward** toggle in Settings (`auto_pick_event_reward`, enabled by default) that randomly clicks one of the 3 *"Pick a Reward!"* cards using resolution-independent relative coordinates whenever it appears during an attack.

---

## [1.5] - 2026-12-16

### Added & Fixed
- **Star Bonus & Chest Reward Auto-Claim:** Added fast post-attack and home-screen detection (`_handle_chest_claim_on_frame`) for the *Star Bonus received!* / chest reward popup (`chestclaim.png`), automatically clicking **Claim**, tapping through the chest opening animation, and clicking **Continue** (`chestcontinue.png`) without slowing down the farming loop.
- **StuckScreenBrain Chest Overlay Fix:** Updated `StuckScreenBrain` to recognize `bonus` / reward overlays even when Home Village buttons (`attack.png`, `buildbtn.png`) remain visible behind the modal, so stray Star Bonus popups are claimed and dismissed cleanly.
- **ApkStart ADB Support:** Added an `ApkStart (QEMU / Android 14)` preset in *Settings → Game window & Emulator* with isolated ADB server port `5044` support and automatic `adb.exe` discovery.

---

## [1.4] - 2026-11-30

### Added & Fixed
- **Tactical Spell Deployment System:** Added single-click spell deployment presets including Lead Troops Inward (parallel entry walk-in corridor), Base Core Spread, Inner Flank Line, Bullseye Center, Diamond Ring Spread, and Custom Drawn paths.
- **Dual-Stream Real-Time Action Logger:** High-level human-readable Simple logs by default with an instant-switch Detailed log mode (sub-second near-real-time action streaming).
- **Shareable Custom Strategy Codes (RAIDR1):** Instant export, import, and community sharing of complete attack strategies with embedded in-game snipped troop and spell PNG icons, custom paths, and timings.
- **Intelligent Screen Recovery Brain (StuckScreenBrain):** Multi-modal screen recovery detecting connection lost dialogs, reload prompts, and stray panels with grace periods.
- **Multi-Emulator Connection Support (Settings):** Kept Google Play Games (PC) as the default backend while adding options in *Settings -> Game window & Emulator* to connect Android emulators via ADB (BlueStacks, LDPlayer, NoxPlayer, MEmu, MuMu) or attach to custom Win32 emulator surfaces.
- **Compact Floating Widget:** Optional floating mini-dashboard displaying found loot, collected session loot, and instant bot stop control while running.
- **Auto-Upgrade Maxer/Rusher Fixes:** Linked auto-upgrade flow to the build button, added fast builder pre-checks, and eliminated first-pass discard.

---

## [1.3] - 2026-11-26

### Added & Fixed
- **Persistent Multi-Account Loading & Config Storage:** Fixed player list and multi-run configuration disappearing across app restarts. Implemented atomic file writes (`atomic_write_text`) with `.tmp` flushing and atomic rename to guarantee integrity against application exit interrupts.
- **Robust In-App Self-Updater:** Fixed PyInstaller child environment inheritance bug (`_MEIPASS2` / `_PYI_*`), which previously caused the replaced `.exe` to look for `python313.dll` in the dead parent process's deleted temporary folder (`Failed to load Python DLL: LoadLibrary: The specified module could not be found`).
- **Binary Download Integrity Verification:** Added complete Content-Length validation, minimum file size checks (>50MB), and Windows PE (`MZ`) signature checks before committing in-place executable replacement.
- **Immediate Setting Auto-Save:** Synchronized all UI inputs, checkboxes, sliders, and player table edits to instantly commit updates to `player_list.json` without requiring manual run triggers.

---

## [1.2] - 2026-11-11

### Added
- **Universal Depleted Card Filter:** Real-time color channel divergence filter ignores exhausted `x0` cards (troops, spells, knocked-out heroes) across all attack strategies to prevent post-deploy button spamming.
- **Hero Ability Timing in Strategy Editor:** Configure individual hero abilities to trigger `Never`, `Random (5–12s)`, or custom seconds after deployment.
- **Dual-Resource Wall Upgrading:** Builder Base checks wall prices and upgrades with both Gold and Elixir every 5 battles.
- **Automated Loot Cart Collection:** Collects Builder Base elixir loot cart every 8 battles with multi-threshold recognition and camera settling.
- **4-Second Build Button Detection:** Dedicated 4-second wait for the Build button after battle ends to ensure the Builder Base screen settles before opening the build panel.
- **Clean Single-Tap Builder Base Deploy:** Eliminated accidental duplicate clicks and removed post-deploy camp re-clicks.

---

## [1.1] - 2026-11-10

### Added
- **Dual-Resource Wall Upgrading (Gold + Elixir):** Builder Base wall upgrader now checks and upgrades 5x walls with Gold, and if Elixir is also available, performs a second pass to upgrade 5x walls with Elixir in the same cycle.
- **Hero Ability Trigger Timing in Strategy Editor:** Configure each individual hero's ability trigger timing with options for `Random (5–12s)`, `Custom delay (seconds)`, or `Never` (leaves ability for auto-activation or manual use), complete with quick presets (`All Random`, `All 15s`, `All Never`).
- **Post-Deployment Verification & Recheck Sweep:** The bot now actively re-scans the bottom deployment bar after deploying armies. If any troops, heroes, siege machines, or spells were missed (due to tap lag, frame drops, or red forbidden drop boundaries), the bot selects and deploys them immediately.
- **Builder Base Multi-Camp & Hero Deployment:** Builder Base attacks now explicitly cycle through each Army Camp slot individually and verify Battle/Flying Machine deployment with multi-threshold fallback, preventing missed camp troops.
- **In-Built Game Launcher:** Added a one-click "🎮 Launch Game" button to the top navigation bar and the Run page controls to launch Clash of Clans directly via Google Play Games PC.
- **Strict Background Window Input Isolation:** Hardened input dispatch to strictly target the game window surface (`hwnd`). Completely eliminated cursor movement (`SetCursorPos`) and hardware wheel events (`mouse_event`) so browsing YouTube or working in other apps will never experience unwanted clicks, cursor jumps, or scrolls.
- **No-Steal Window Restore:** Background capture restores minimized windows via `SW_SHOWNOACTIVATE` without stealing foreground focus from the user's active apps.
- **Text-Only Templates for Wall Actions:** Added clean text-only templates for `Upgrade More`, `Add Wall`, and `Remove Wall` across both 16:9 and 16:10 aspect ratios to ensure 100% template match confidence regardless of wall level graphics.
- **5-Wall Batch Upgrade Routine:** Builder Base wall upgrading now operates in batches of 5 walls at a time, calculating affordability and safely executing the batch.
- **Battle & Deployment Keep-Alive Protection:** Anti-inactivity zoom is strictly paused during battles and troop drops, only running while safely idling in the village.
- **Automated Bundled Tesseract Discovery:** Automatic fallback and binding for `tesseract_bundle/tesseract.exe` in source execution mode without requiring system-wide installation.
- **CLI Automation Flag:** Added `--bb-walls-only` (and `tools/run_bb_walls_only.py`) for standalone or automated Builder Base wall upgrading.
- **In-App Changelog Viewer:** Added a Changelog dialog in the settings interface to inspect version history and new features.

### Fixed
- Fixed accidental clicks and scrolls on YouTube and external windows during background automation.
- Fixed Builder Base wall upgrader failure caused by template mismatch on Level 8+ wall icons.
- Fixed `_bb_wall_batch_sequence` failure where unlimited adds waited indefinitely for unaffordable resource states.
- Fixed OCR failure in dev/source mode when Tesseract was not installed in `Program Files`.
- Fixed window enumeration across isolated desktop sessions in Windows API.

---

## [1.0.2] - 2026-11-06
- Added loot-based matchmaking filters, including optional dark-elixir filtering and configurable skip limit.
- Tracked loot from pre-attack HUD with configurable post-star cleanup delay.
- Added optional secondary troop deployment with icon template and configurable count.
- Recovered from Clan Capital screen using Return Home button.
- Bundled Tesseract OCR in standalone build.

---

## [1.0.1] - 2026-11-06
- Added auto-updater service with in-app banner and modal dialog.
- Added support for Windows 10/11 taskbar thumbnail integration.

---

## [1.0.0] - 2026-10-26
- Initial release of RaidR research automation suite.
