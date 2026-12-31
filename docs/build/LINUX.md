# Linux Build Guide

End-to-end guide for running, bundling, and packaging Alpha-OSK on Linux.
The Windows counterpart lives in [WINDOWS.md](WINDOWS.md).

---

## Running from source

```bash
# System dependency for key synthesis (pick one)
sudo apt install xdotool    # X11 (most desktops)
sudo apt install ydotool    # Wayland (requires user-space daemon setup)

# Qt 6.5+ xcb platform plugin dependency (X11 sessions): without it the
# keyboard exits with "Could not load the Qt platform plugin xcb"
sudo apt install libxcb-cursor0

# Optional: enable password-field auto-detection (see Privacy Mode below)
sudo apt install python3-gi gir1.2-atspi-2.0

# Launch: run.py auto-creates a venv and installs PySide6
python run.py
```

`run.py` uses Qt's `xcb` platform plugin by default so `xdotool` works
out of the box. Wayland users who prefer `ydotool` can override it:

```bash
QT_QPA_PLATFORM=wayland python run.py
```

Whenever Qt may end up on Wayland, the app defaults
`QT_QPA_PLATFORMTHEME=generic` when no theme is set: a `-platform wayland`
argument (it wins over the environment), Wayland anywhere in a
`QT_QPA_PLATFORM` list (Qt falls through to it when an earlier entry cannot
start), or no platform named in a Wayland session (`WAYLAND_DISPLAY`, or
`XDG_SESSION_TYPE=wayland`). The reason: on Ubuntu 26.04 GNOME, Qt's
Wayland platform with its default (GTK) theme aborts at start with `GLib-GIO-ERROR ... does not contain a key named
'antialiasing'`, before any window or log line (issue #276). A theme you set
yourself, or one your desktop sets (KDE's `kde`), is kept. `xcb`, the
default, is unaffected and keeps GTK's native file dialogs. The test suite
applies the same rule in `tests/conftest.py`.

Dictation capture does not go through `xdotool` at all: it opens the
microphone through Qt's multimedia backend, which needs a working
**PipeWire or PulseAudio** sound server on the host. Most desktops ship
one; without it the mic button reports that the microphone could not be
opened.

---

## Platform-parity features

Features whose Linux behaviour is worth stating explicitly, either because
they were written for Windows first and now also work here, or because how
they behave under X11 versus Wayland is not obvious:

| Feature | X11 | Wayland | Mechanism |
|---------|-----|---------|-----------|
| Atomic prediction replacement (`replace_text`) | ✅ | ✅ | `xdotool key shift+Left…` chord chain; `ydotool key` with Shift down, Left×N, Shift up, in calls of at most 100 taps (see *ydotool generations*) |
| App-switch context reset | ✅ | ❌ | `xdotool getactivewindow` polled every 250 ms; Wayland compositors don't expose focused window to unprivileged clients |
| Password-field auto privacy mode | ✅ | ✅ (if toolkit speaks AT-SPI) | `gi.repository.Atspi` focus listener, needs `python3-gi` + `gir1.2-atspi-2.0` |
| Sticky-modifier hold / release | ✅ | ✅ (ydotool 1.x only) | `xdotool keydown/keyup`, or `ydotool key <code>:1` / `<code>:0` on 1.x. **Super/Meta (Win) is never held**: see note below |
| Defensive modifier release on startup | ✅ | ✅ | `LinuxKeySynthesizer.reset_modifier_state()` (see Troubleshooting) |
| Dictation microphone capture | ✅ | ✅ | `QAudioSource` (QtMultimedia) talking to the host's PipeWire or PulseAudio server; no X11 / Wayland involvement either way |

> **Super/Meta (the Win key) is sent only as a chord, never held.** Holding Super down makes the window manager (Mutter/KWin) grab the pointer for window move/resize gestures, so every click (including on the OSK's own keys) is swallowed as a WM gesture and the keyboard becomes unusable until the hold is released. `LinuxKeySynthesizer.hold_modifier()` therefore skips `win`/`super`; Super+`<key>` combos (Win+D, Win+L, Win+arrow) still work because they go out as an atomic `xdotool key super+<key>` chord. Other modifiers (Shift/Ctrl/Alt) are still held so Shift+drag selection etc. work in the target app.

### Privacy Mode (password auto-detection)

When Alpha-OSK can see that the focused text field is a password box, it
suppresses prediction learning and clears typing state so sensitive
characters never reach the n-gram cache or model JSON on disk. The title
bar icon flips to the padlock state and the prediction bar shows
"Learning paused".

How it works on Linux:

1. `src/platform/password_detect.py::_LinuxATSPIDetector` tries to
   `import gi` and initialise AT-SPI 2. If either step fails (package
   missing, at-spi-2-core daemon not running, no D-Bus session), the
   detector reports `available=False` and we fall back to the null
   detector; the manual "Learning" switch in the title bar
   still works.
2. On success, a daemon thread owns a dedicated GLib main loop that
   listens for `object:state-changed:focused` (and the legacy `focus:`
   event for older toolkits). Each arrival event reads the source
   accessible's state set; if it contains
   `Atspi.StateType.PASSWORD_TEXT`, the shared `_is_password` flag
   flips on. Defocus events (detail1=0) are ignored, they describe
   focus *leaving* the source, not arriving anywhere specific.
3. The bridge polls `is_password_field()` on a 200 ms timer *and* on
   every keystroke (rate-limited to 50 ms) to close the race window
   where the first characters after focus-change would otherwise leak
   into the prediction cache.

Tested toolkits: GTK 3 / 4 (`GtkEntry` with `visibility=false`), Qt
(`QLineEdit` with `EchoMode.Password`), Firefox + Chromium
(`<input type="password">`). If your app doesn't trip the detector,
`accerciser` (Ubuntu: `sudo apt install accerciser`) will show you
whether AT-SPI sees it as a password field at all.

### App-switch context reset

Polling-based, 4 Hz. When the focused window ID changes, the bridge
wipes `_current_word`, `_context_buffer`, `_sentence_buffer`, and
current predictions so suggestions from the previous app's context
don't leak into the new one. Cost: one `xdotool getactivewindow`
subprocess every 250 ms (~5 ms wall time each). On Wayland the helper
returns 0 and the clearing path is simply skipped, there's no
unprivileged API to ask the compositor which window has focus.

---

## Building a standalone bundle

The Linux build pipeline mirrors the Windows one, PyInstaller produces
a single-directory bundle under `dist/alpha-osk/` that can be run
directly or wrapped into an AppImage for distribution.

```bash
# One-time: install the pinned build tools (PyInstaller, cyclonedx-bom) into the project venv
venv/bin/pip install -r requirements-dev.txt

# Bundle only (≈300 MB folder with bundled Qt)
python build/linux/build.py

# Bundle + AppImage (downloads appimagetool on first run)
python build/linux/build.py --appimage --fetch-appimagetool

# Skip PyInstaller, only re-wrap an existing dist/ into an AppImage
python build/linux/build.py --skip-build --appimage

# Also a .deb (needs dpkg-deb) and/or a portable tar.gz with install.sh
python build/linux/build.py --deb --tarball
# --all is shorthand for --appimage --deb --tarball
```

Outputs:

| Path | Produced by |
|------|-------------|
| `dist/alpha-osk/alpha-osk` | PyInstaller single-directory bundle |
| `release/Alpha-OSK-<version>-x86_64.AppImage` | `--appimage` wrapper |
| `release/alpha-osk_<version>_amd64.deb` | `--deb` |
| `release/alpha-osk-<version>-linux-x86_64.tar.gz` | `--tarball`, with `install.sh` / `uninstall.sh` |
| `release/Alpha-OSK-<version>-linux-requirements.lock.txt` | `pip freeze --all` of the build venv, human/pip-friendly. Always emitted. |
| `release/Alpha-OSK-<version>-linux-sbom.cyclonedx.json` | CycloneDX 1.6 SBOM of the build venv, machine/scanner-friendly (purl, license, hashes). Always emitted. |

Run the bundle directly with `./dist/alpha-osk/alpha-osk`, no install
needed. Runtime still requires `xdotool` or `ydotool` on the host,
because those are OS-level tools (not Python libraries) and are not
bundled.

**If dictation is in scope, complete one run against a real microphone
from the bundle**, not only from source. Launching the bundle is not
sufficient on its own: naming `PySide6.QtMultimedia` in the spec bundles
the *module*, while opening a device also needs Qt's `multimedia`
**plugin** directory, and a missing plugin surfaces as the message "The
microphone could not be opened." rather than as a crash, so it will not
show up in any other step. Check the device picker lists your inputs too,
since it goes through the same backend. Same check as `WINDOWS.md` §
*Test the installer* step 9.

### Dependency Lockfile & SBOM

`build/linux/build.py` emits both a plaintext lockfile
(`freeze_lockfile`) and a CycloneDX 1.6 SBOM (`emit_sbom`) alongside
the AppImage / .deb / tarball. Same shape and rationale as the Windows
build, see `WINDOWS.md` § *Dependency Lockfile & SBOM* for what
each artefact is for, the CI-time `osv-scan` job that reads both
lockfiles for transitive CVEs, and how to bump the toolchain.

---

## Layout

```
build/
├── launcher.py              # Shared PyInstaller entry point
└── linux/
    ├── alpha-osk.spec       # PyInstaller spec (datas, hidden imports, excludes)
    ├── build.py             # Pipeline driver (PyInstaller → AppDir → appimagetool)
    ├── AppRun               # AppImage entry script (sets Qt plugin paths)
    └── alpha-osk.desktop    # Desktop integration for AppImage
```

### Licence files

All three package formats carry `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md` and
`PRIVACY.md` in the bundle's `_internal/licenses/`. `build/linux/build.py` fails if
one is missing.

### What the spec excludes

To keep the bundle small, `build/linux/alpha-osk.spec` drops:

- **QtWebEngine** (`libQt6WebEngineCore.so` is ≈100 MB, we never embed a
  browser). If you add an in-app browser later, re-include the WebEngine
  / WebView / WebChannel modules in both `excludes` and
  `_DROP_BINARY_PREFIXES`, then re-measure the bundle size.
- **Heavy ML libraries** (torch, transformers, numpy, etc.), the
  LLM-based predictor is optional and not shipped in the default bundle.
- **Windows-only modules** (`src.platform.windows`).

---

## AppImage internals

An AppImage is a self-extracting squashfs that runs `AppRun` as the
entry point. Our `AppRun` at `build/linux/AppRun`:

1. Points `PATH`, `QT_PLUGIN_PATH`, and `QML2_IMPORT_PATH` at the
   bundled Qt plugins and QML modules under `usr/bin/_internal/`.
2. Defaults `QT_QPA_PLATFORM=xcb` (overridable by the user).
3. `exec`s the PyInstaller bootloader.

The `.desktop` file declares the app's name, icon, and
`Categories=Utility;Accessibility;` so it shows up in accessibility
menus once the user integrates the AppImage (e.g. via
[appimaged](https://github.com/probonopd/go-appimage)).

### appimagetool provenance

`--fetch-appimagetool` used to download `appimagetool` from GitHub's mutable
`continuous` tag, which is rebuilt on every upstream merge with no fixed
content to check against. `build/linux/build.py` now pins a specific tagged
release (`APPIMAGETOOL_URL`, currently `1.9.1`) and verifies its SHA256
(`APPIMAGETOOL_SHA256`) before the downloaded binary is ever executed. This
is trust-on-first-use, not a signed guarantee (upstream doesn't ship a signed
checksum manifest), but it does catch a later swap, a re-pointed tag, or a
corrupted or intercepted download.

**If you ever bump the appimagetool version, bump `APPIMAGETOOL_URL` and
`APPIMAGETOOL_SHA256` in the same change.** Updating the URL without updating
the hash makes every build fail closed (the verification step refuses to run
an unexpected binary, it doesn't skip the check), and updating the hash
without the URL pins to a version you didn't intend. Compute the new hash by
downloading the release asset once by hand and hashing it locally; don't
trust a hash pasted from anywhere other than a file you fetched yourself.

### ydotool generations (Wayland)

Two incompatible programs ship as `ydotool`, and neither has the `--key-down` / `--key-up` options an earlier version of this code used. `LinuxKeySynthesizer._ydotool_mode` runs `ydotool key --help` once on the first key and has three outcomes: `<keycode>:<pressed>` means 1.x, 0.1.x's own usage sentence (`Each key sequence can be any number of modifiers`) means 0.1.x, and both are then remembered. Anything else (no output, a timeout, or the `failed to connect socket` error 1.x prints when `ydotoold` is not running yet) is unknown: that key is sent as 1.x, nothing is remembered, and the probe is asked again no sooner than 30 s later. So `ydotoold` may start after the keyboard.

A modifier held through `hold_modifier` is remembered, and a chord presses every modifier it names but releases only those not already held (Ctrl+C with Ctrl held is `29:1 46:1 46:0`), so a locked modifier survives a shortcut and still reaches a restarted daemon's fresh device. A held Shift survives typed capitals: `ydotool type` presses Shift itself for a capital (v1.0.4 `Client/tool_type.c`; it never touches Ctrl or Alt), so while Shift is held a single capital goes out as key events on a confirmed plain US layout (elsewhere it is typed, which maps the character, and the Shift is put back), and any other text is followed by a lone Shift key-down to put the device back in step (it is briefly unshifted in between). A modifier release that fails is remembered and retried before the next ydotool call; until that succeeds the keycap can read off while the device still has the key down, and a hold of that modifier always sends its key-down again (a restarted `ydotoold` has a fresh virtual device with nothing down, v1.0.4 `Daemon/ydotoold.c`) and counts as held only if that call succeeded. While a release is owed, ordinary input (keys, text, replacements) is dropped until one retry has been confirmed, so a key never lands under a stuck modifier: while the daemon is unreachable keys were not arriving anyway, and now they also wait for that one successful call after it comes back. Exempt: a release or reset (they are the retry), a hold, and a chord that names the owed modifier (it presses and releases it). The bridge hears about undelivered input two ways. `withholding_input()` is asked before a keystroke is recorded (it retries the owed release first): while it is true the bridge refuses the key whole, so nothing is sent, nothing is learned, and the word typed so far is still the prefix once keys flow again. Function keys are not asked, because one may carry a programmed chord that names the owed modifier and so pays the debt. `take_undelivered()` reports once when a call failed or timed out, or when input was withheld on a path that did not ask first; there the outcome on screen is not known, so the bridge drops its typing context (the next pill must not complete a prefix that is not on screen) and the keystroke is not counted or learned: a Space that failed completes no word. A selection for a replacement is sent in groups of at most 100 Left taps (about 2.4 s each at 1.x's 12 ms per event), each pressing its own Shift (and releasing it unless we hold it); if one fails, Shift is released and the replacement is not typed. A bare Right tap collapses the selection only when an earlier group finished, because only then does a selection certainly exist; a killed first group may have sent no Left, and a Right with no selection moves the caret (a retried Save then turned `helo!` into `hHello`), so it is left alone and the outcome reported unknown (the popup closes with "Check the text"). A group stopped by a signal (a negative return code) counts as killed, the same as a timeout; only a positive exit means the tool refused before sending anything. A chord that fails (killed between its key-down and key-up) owes the modifiers it pressed that we do not hold, so the next call releases them first and the next Backspace does not run under a stuck Ctrl. Input withheld behind an owed release is reported once at WARNING and then at DEBUG until the release is paid, which is logged once at INFO.

The bridge is told two things about a failure. `take_undelivered()` says input may not have arrived. `take_nothing_delivered()`, asked right after, says the target is certainly untouched (input withheld before it was sent, or a selection that failed and was put back): then a retry is safe, and `editPrediction` keeps the replaced span and the popup. Anything that failed after it started (a `type` that timed out, a chord that was cut) is "unknown": it may be on screen, so the edit popup and the draft preview close rather than invite a second, doubled insert, and nothing is learned. `editPrediction` and `insertDictationDraft` return `"ok"`, `"withheld"` or `"unknown"` for QML.

| | 1.x (`v1.0.4`) | 0.1.x (`v0.1.8`) |
|---|---|---|
| `key` syntax | raw `<keycode>:<pressed>` pairs, Linux input-event-codes (`_YDOTOOL_KEYCODES`); a chord is one call | `+`-joined names (`ctrl+c`); a few keys need other spellings (`enter`, `esc`, `sysrq`), see `_YDOTOOL_NAMED_SPECIALS` |
| Held modifiers | yes (`<code>:1`, later `<code>:0`) | no: hold/release is a logged no-op, a modifier only acts inside a chord |
| `type` | we pass `--escape=0` so backslashes stay literal | no escape option, none passed |
| Daemon | needs `ydotoold` running | none |
| F13 to F24 | yes | no (not in its tables), the key is refused and logged |

A key the active generation cannot express is never sent (that would be keycode 0 on 1.x, or the name's first letter on 0.1.x); the log says so without naming the key.

**Long inserts run on the UI thread.** `type` is run synchronously and the keyboard does not respond until it returns. The kill deadline is `max(2 s, 1 s + length x per-character allowance)`, capped at 30 s (0.05 s a character on 1.x, 0.02 s on 0.1.x and xdotool). Typing on a worker thread is a separate change. The synthesizer interface returns nothing, so a timeout or non-zero exit is logged (tool and subcommand only, never the text) and the bridge cannot know that an insert came out short.

**ydotool assumes a US layout.** It sends keycodes, which are key positions on a US keyboard, for typed text and for chords alike. Typed text is not refused (it is still mostly right, and refusing it would leave the keyboard dead), so on another layout `ydotool type` output can be wrong. A chord whose key is a character (Ctrl+Z, Alt+F4's letters, any letter, digit or punctuation key) is refused, because the wrong shortcut is worse than none (AZERTY Ctrl+Z arrived as Ctrl+W). Named keys (Tab, the arrows, F-keys, Escape, BackSpace, Return) are the same on every layout and still go out. Only sources that name the ACTIVE layout count: `XKB_DEFAULT_LAYOUT` (and `XKB_DEFAULT_VARIANT`) when it names one layout (a list such as `us,fr` does not say which group is active, so the probes below are asked); GNOME's `gsettings`, where a `sources` list of exactly one is that source whatever `mru-sources` says (removing US in Settings can leave it first there), and with several the `mru-sources` head counts only while it is still a configured source and `per-window` is off. IBus sources are counted (they are never `us`), so a US layout beside an input method is not mistaken for the only source. Several sources with `per-window` on (the Ubuntu default) or unreadable are unknown, because GNOME restores a window's own source on focus without updating `mru-sources` (gnome-shell 50.0 `status/keyboard.js`), so the history can say `us` while the focused window types AZERTY; and `setxkbmap -query` on X11 only (under Wayland it describes XWayland's keymap, which can say `us` while the compositor uses another layout). `localectl` is the system default, not the active layout, so it is not used, and a list of several layouts with no way to tell which is active is unknown. The answer is cached for 5 s (`_LAYOUT_TTL_S`) because the user can switch layouts; only a character chord or a held-Shift capital asks, so no probe runs on the plain typing path. On a Wayland desktop that keeps no layout in GNOME's settings (KDE, sway) the layout is unknown unless `XKB_DEFAULT_LAYOUT` is set, so character chords are refused there. Only a layout of exactly `us` counts as US, so `us(intl)`, dvorak and colemak are refused, and so is an unknown layout. The refusal is logged once at WARNING, with no key named. Tests: `tests/test_linux_layout_chords.py`.

A failed xdotool selection in `replace_text` is reported through `take_undelivered()` as well (a killed call is not collapsed, for the same reason as the ydotool groups, and is reported unknown), and the 0.1.x selection (one call carrying every `shift+left`) gets a deadline scaled to its length, with a bare Shift tap afterwards if it fails.

Tests for the ydotool paths: `TestLinuxYdotoolRawKeys`, `TestLinuxYdotoolRawModifiers`, `TestLinuxYdotoolRawText`, `TestLinuxYdotoolNamedKeys`, `TestLinuxYdotoolFlavourProbe`, `TestLinuxYdotoolProbeUnknownOutput`, `TestLinuxYdotoolHeldModifiersAreNotReleased`, `TestLinuxSelectionGroupsAndFailure`, `TestLinuxYdotoolHeldShiftSurvivesTyping`, `TestLinuxYdotoolFailedReleaseIsRetried`, `TestLinuxYdotoolOwedModifierHoldsInputBack`, `TestLinuxYdotoolChordSurvivesADaemonRestart`, `TestLinuxYdotoolReportsUndeliveredInput`, `TestYdotoolKeycodesMatchInputEventCodes`, `TestLinuxYdotoolSaysWhenItWillWithholdInput`, and `tests/test_undelivered_input.py` for the bridge half.

None of the ydotool paths has been run against a real compositor from this change; they rest on the upstream source and on tests of the exact arguments (`tests/test_platform.py`).

---

## Troubleshooting

**Where the log is.** `~/.config/alpha-osk/alpha-osk.log` (rotating, 2 MB x 3), reachable from the app at *Settings -> Data & Privacy -> Diagnostics -> Open Log Folder*. An AppImage launched from a file manager has no console, so that file is the only place errors and crash tracebacks land, including a crash during startup.

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `ModuleNotFoundError` at runtime | Missing hidden import in spec | Add it to `hiddenimports` in `build/linux/alpha-osk.spec` |
| Bundle runs but no keys typed | `xdotool` / `ydotool` not installed on host | `sudo apt install xdotool` |
| `Could not load the Qt platform plugin "xcb"` at launch | Qt 6.5+ needs `libxcb-cursor`, missing on the host | `sudo apt install libxcb-cursor0` (`run.py` now preflight-warns for this on X11) |
| Window flashes and exits under Wayland | Qt picked Wayland plugin; `xdotool` is X11-only | `QT_QPA_PLATFORM=xcb ./alpha-osk` (or use `ydotool` for native Wayland) |
| Process dies at start under Wayland with `GLib-GIO-ERROR ... 'antialiasing'` (Ubuntu 26.04 GNOME) | Qt's GTK platform theme reads a GNOME settings key that no longer exists | Fixed: the app defaults `QT_QPA_PLATFORMTHEME=generic` under Wayland. For another Qt tool, set it yourself |
| AppImage won't run | Missing `libfuse2` on the host | `sudo apt install libfuse2` (required to mount AppImages) |
| `libtiff.so.5` warning at build time | Qt imageformats plugin looks for it | Benign, we don't use TIFF; warning doesn't affect the bundle |
| Real keyboard feels like Ctrl/Shift is held | Another OSK (e.g. GNOME On-Board) is still running and has its own `keydown` pinned | `killall onboard`; check with `pgrep -a onboard`. Press-and-release Ctrl/Shift on the physical keyboard to clear, or `xdotool keyup ctrl shift alt super` |
| Alpha-OSK sticky modifier stays held after quit | Old builds fired `xdotool keydown` without a matching `keyup` on shutdown | Fixed, `KeyboardBridge.shutdown()` now releases Ctrl/Alt/Win on `aboutToQuit`. Rebuild if you're on an older bundle |
| Fresh Alpha-OSK launch inherits a stuck modifier from a prior crash | Previous instance was killed before it could release | Fixed, `KeyboardBridge.__init__` issues a defensive `keyup` on Ctrl/Alt/Shift/Super at startup (see `LinuxKeySynthesizer.reset_modifier_state()`). Launching Alpha-OSK alone clears the stuck state |

---

## See also

- [WINDOWS.md](WINDOWS.md): Windows build / EV signing / NSIS installer.
- [PLATFORM_ARCHITECTURE.md](../architecture/PLATFORM_ARCHITECTURE.md): cross-platform
  design rationale for the key-synthesizer abstraction.
- [AUTO_UPDATE.md](AUTO_UPDATE.md): the auto-updater (currently
  Windows-only, Linux story TBD).

## Linux build (moved from CLAUDE.md)

- The Linux pipeline in `build/linux/` mirrors the Windows one but skips the NSIS and signing legs (AppImage is unsigned by design; EV signing is Windows-specific). Commands: `venv/bin/pip install -r requirements-dev.txt` (one-time, pinned build tools); `python build/linux/build.py` (bundle -> `dist/alpha-osk/`); `python build/linux/build.py --appimage --fetch-appimagetool` (+ AppImage -> `release/Alpha-OSK-<ver>-x86_64.AppImage`).
- `build/linux/alpha-osk.spec`: same exclusions as the Windows spec (torch, transformers, QtWebEngine, etc.).
- `build/linux/build.py` optionally downloads `appimagetool` to `~/.cache/alpha-osk-build/` on first `--appimage` run. It is pinned to a tagged release (`1.9.1`, not the mutable `continuous` tag) and verified against `APPIMAGETOOL_SHA256` before it is ever executed; bump the tag and the hash together, never one without the other. This is trust-on-first-use, not independent verification (appimagetool ships no signed checksum manifest), but it catches the actual risk: the release asset being swapped, the tag re-pointed, or a corrupted or intercepted download, all of which the old `continuous`-tag fetch would have silently executed.
- `build/linux/AppRun` points `QT_PLUGIN_PATH` / `QML2_IMPORT_PATH` at the bundled Qt and defaults `QT_QPA_PLATFORM=xcb`. `build/linux/alpha-osk.desktop` has `Categories=Utility;Accessibility;` so the app surfaces in accessibility menus once the AppImage is integrated.
- `xdotool` / `ydotool` are **not** bundled; they are OS-level tools that must be installed on the host. The bundle starts without them but key synthesis silently no-ops.
