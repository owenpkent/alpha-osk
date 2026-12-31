# Alpha-OSK on Windows

Complete guide to running, building, and deploying Alpha-OSK on Windows.

---

## Table of Contents

- [Quick Start](#quick-start)
- [How It Works](#how-it-works)
- [Key Synthesis: SendInput API](#key-synthesis-sendinput-api)
- [Window Behaviour](#window-behaviour)
- [UIAccess and EV Code Signing](#uiaccess-and-ev-code-signing)
- [UAC and the Secure Desktop](#uac-and-the-secure-desktop)
- [Building a Standalone Executable](#building-a-standalone-executable)
- [Code Signing Walkthrough](#code-signing-walkthrough)
- [Installation for UIAccess](#installation-for-uiaccess)
- [Security Notes](#security-notes)
- [Troubleshooting](#troubleshooting)
- [Differences from the Linux Version](#differences-from-the-linux-version)
- [Architecture Reference](#architecture-reference)

---

## Quick Start

### Prerequisites

- **Python 3.10+** (download from [python.org](https://www.python.org/downloads/))
- **No additional system dependencies**: unlike Linux, Windows key synthesis
  uses the built-in `SendInput` API via Python's `ctypes`.

### Run from Source

```powershell
# Clone the repository
git clone https://github.com/owenpkent/alpha-osk.git
cd alpha-osk

# Launch the keyboard (auto-creates venv, installs PySide6)
python run.py
```

The launcher automatically:
1. Creates a virtual environment (`venv/`) if it doesn't exist.
2. Installs PySide6 and dependencies from `requirements.txt`.
3. Launches the on-screen keyboard.

### Run the Dashboard

```powershell
python run.py --dashboard
```

Dashboard opens at `http://localhost:8080`.

---

## How It Works

Alpha-OSK uses the same Python + PySide6 + QML architecture on Windows as it
does on Linux.  The only difference is the **key synthesis backend**, the
component that injects keystrokes into other applications.

```
┌────────────────────────────────────────────────────────────────┐
│                      Alpha-OSK (Python)                        │
│                                                                │
│  ┌──────────────┐   ┌──────────────────┐   ┌───────────────┐  │
│  │  QML / Qt UI │──▶│  KeyboardBridge   │──▶│  Prediction   │  │
│  │  (Main.qml)  │   │  (Python↔QML)    │   │  Engine       │  │
│  └──────────────┘   └───────┬──────────┘   └───────────────┘  │
│                             │                                  │
│                    ┌────────▼─────────┐                        │
│                    │  Platform Layer  │                        │
│                    │  (src/platform/) │                        │
│                    └────────┬─────────┘                        │
└─────────────────────────────┼──────────────────────────────────┘
                              │
           ┌──────────────────┼──────────────────┐
           │                  │                  │
     ┌─────▼──────┐   ┌──────▼──────┐   ┌──────▼──────┐
     │  Linux:    │   │  Windows:   │   │  Windows:   │
     │  xdotool   │   │  SendInput  │   │  SendInput  │
     │  ydotool   │   │  (standard) │   │  + UIAccess │
     └────────────┘   └─────────────┘   └─────────────┘
```

---

## Key Synthesis: SendInput API

On Windows, Alpha-OSK injects keystrokes using the Win32 **`SendInput()`**
function from `user32.dll`, accessed via Python's built-in `ctypes` module.

### Three Injection Modes

| Mode | Used For | How It Works |
|------|----------|--------------|
| **Scancode** | ASCII text characters **and** modifier combos / chords (Ctrl+C, Ctrl+V, Alt+Tab) and held modifiers | Sends `KEYBDINPUT` with `wVk = 0`, the layout scancode in `wScan`, and the `KEYEVENTF_SCANCODE` flag set, indistinguishable from a physical keypress |
| **Virtual-Key** | Fallback only, keys with no scancode on the active layout (some media / browser keys) | Sends `KEYBDINPUT` with the virtual-key code in `wVk` and the layout scancode (if any) in `wScan`, **without** `KEYEVENTF_SCANCODE` |
| **Unicode** | Per-character fallback when scancode is unsafe | Sends `KEYBDINPUT` with `wVk = 0`, the UTF-16 code point in `wScan`, and the `KEYEVENTF_UNICODE` flag set |

> **Chords use scancode mode for remote-desktop relay.** Modifier combos (`send_key`) and held modifiers (`hold_modifier` / `release_modifier`) route through `_make_vk_scancode_event`, which sets `KEYEVENTF_SCANCODE` just like the character path. Remote-desktop tools (TeamViewer / RDP / VNC / AnyDesk) forward keystrokes **by scancode over the wire** and reliably relay scancode-mode events but drop the modifier half of a `wVk`-mode chord. The earlier Virtual-Key chord path made plain typing work over TeamViewer while **Ctrl+V / Ctrl+C silently failed** (the remote saw a bare `v`). Virtual-Key mode is now only a fallback for keys with no scancode. See `tests/test_platform.py::TestWindowsChordScancodeMode`.

### Why Scancode Mode for ASCII

`KEYEVENTF_UNICODE` synthesises a `WM_KEYDOWN` event with the sentinel virtual-key code `VK_PACKET` (`0xE7`), followed by `WM_CHAR`. Many applications filter on real virtual-key codes and ignore `VK_PACKET`, or read raw scancodes directly via `RegisterRawInputDevices` and never see the Unicode-injected event at all. The list of confirmed cases that broke under pure-Unicode injection: Blender (the GHOST input layer keys off the real VK and scancode for shortcuts and viewport ops), VirtualBox (the kernel-mode keyboard filter forwards by scancode to the guest VM), DirectInput-based games and DAWs, raw-input-based 3D and CAD tools (Maya, Houdini, ZBrush, SolidWorks, Fusion 360 and similar). The general pattern: any application that wants `WM_KEYDOWN` rather than `WM_CHAR` was unreachable from Unicode mode.

`KEYEVENTF_SCANCODE` instead tells the OS "this is a physical key with this scancode." The OS looks up the virtual key from the scancode using the active layout and dispatches a normal `WM_KEYDOWN(VK_X)` plus `WM_CHAR`. Indistinguishable from a real keypress, which is why the Windows on-screen keyboard uses this mode.

Resolution path for a single ASCII character:

1. `VkKeyScanW(char)` returns the VK plus the layout shift state.
2. `MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)` returns the hardware scancode under the active layout.
3. `MapVirtualKeyW(vk, MAPVK_VK_TO_CHAR)` returns the unshifted character with bit 31 set when the VK is a dead-key trigger on this layout (apostrophe on US-International, grave on French AZERTY). Bit-31 results are skipped: arming a dead-key composition would consume the next keypress instead of producing the character.
4. The OS Caps Lock state is folded in via `GetKeyState(VK_CAPITAL)`, so a clicked lowercase `a` produces `a` even when the OS Caps Lock LED is on.
5. A synthetic Shift press/release wraps the keystroke when needed and not already held. The wrap is skipped when Shift is already physically held (whether by the user or the OSK's sticky modifier state) so the trailing release does not unbalance the user's held key.

### When Scancode Mode Falls Back to Unicode

Per-character fallback to `KEYEVENTF_UNICODE` (the call still completes; only that one character takes the alternate path) when any of the following holds:

- The character is non-ASCII (≥ U+0080). Unicode mode covers the entire Unicode range including emoji, CJK, and accented chars not on the active layout.
- `VkKeyScanW` returns -1 (no single-keystroke mapping on the active layout, e.g. typing `ñ` on US English).
- The layout requires AltGr (Ctrl+Alt) or a bare Ctrl modifier to produce the char (German `@` is AltGr+Q). We do not synthesise AltGr because its semantics vary across layouts.
- The VK is a dead-key trigger on the active layout (bit 31 set on the `MAPVK_VK_TO_CHAR` probe).
- Shift is currently physically held *and* the character does not need shift. We cannot safely release a key the user is holding; Unicode mode bypasses shift state entirely for that character.

### Implementation

The Windows synthesizer lives in `src/platform/windows.py`. Key features:

- **Zero external dependencies**: uses only `ctypes` (Python stdlib).
- **Atomic injection**: all events for a keystroke (modifier press → key
  press → key release → modifier release) are sent in a single `SendInput`
  call, preventing race conditions with other input.
- **Per-character mode dispatch**: `send_text` and the typed portion of `replace_text` try the scancode path first per character, falling back to the Unicode path on a per-character basis. Mixed strings (e.g. `"Hi 👋"`) interleave the modes naturally; the target app sees the events in order.
- **Select-and-replace for predictions**: when a prediction is selected,
  the typed prefix is selected via Shift+Left (not deleted via Backspace),
  then the replacement text overwrites the selection. This prevents Electron
  apps (Slack, Teams, Discord) from closing the compose area when Backspace
  would empty the input field.
- **Extended key handling**: correctly sets `KEYEVENTF_EXTENDEDKEY` for
  navigation keys (arrows, Home, End, Insert, Delete, Page Up/Down) which
  require it on Windows.
- **Surrogate pair support**: characters outside the Basic Multilingual
  Plane (code point > 0xFFFF) take the Unicode path automatically and are sent as UTF-16 surrogate pairs.

---

## Window Behaviour

Alpha-OSK must behave differently from a normal application window:

1. **Stay on top** of all other windows.
2. **Never steal keyboard focus** from the user's active application.
3. **Have a normal taskbar entry**, so the standard minimize button has
   somewhere to drop the OSK into and clicking that entry restores it.
   Accepted trade-off: the OSK also shows up in the Alt+Tab switcher.
4. **Be draggable** by its custom title bar.

### How This Is Achieved on Windows

| Mechanism | What It Does |
|-----------|-------------|
| Qt `WindowStaysOnTopHint` | Keeps the window above normal windows |
| Qt `Tool` | Tells the window manager this is a utility window |
| Qt `FramelessWindowHint` | Removes the OS title bar (we draw our own in QML) |
| Qt `WindowDoesNotAcceptFocus` | Qt-level focus prevention |
| Win32 `WS_EX_NOACTIVATE` | OS-level: window is **never** activated on click |
| Win32 `WS_EX_TOOLWINDOW` | Actively *cleared* (Qt adds it on its own to an already-shown window); clearing it is what keeps the taskbar entry |
| Win32 `WS_EX_APPWINDOW` | Set alongside the `WS_EX_TOOLWINDOW` clear, so the taskbar entry doesn't depend on Qt leaving the rest of the style word alone |

The Win32 extended styles are applied in `src/keyboard_app.py` via
`SetWindowLongW()` after the Qt window is created.  This is necessary
because Qt's flag system doesn't expose `WS_EX_NOACTIVATE`, which is
**critical**: without it, clicking a key on the OSK would steal focus
from the user's text editor.

`WS_EX_TOPMOST` is deliberately **not** part of this write. Always-on-top
comes from a separate `SetWindowPos(HWND_TOPMOST)` call: the style bit
and the topmost Z-order band are different pieces of state, and writing
the bit alone leaves the band untouched, producing a window that reports
itself as topmost while sitting behind ordinary ones. See
`apply_extended_styles()` in `src/platform/windows_window.py` for the full
story.

The taskbar button needs one more thing than the right bits: the shell
decides whether a window gets a button when it first becomes visible, and
the keyboard is visible before the styles are written. So the write is
wrapped in `ShowWindow(SW_HIDE)` / `ShowWindow(SW_SHOWNOACTIVATE)`, the
documented way to change a visible window's taskbar presence. Without it
the button stayed in its pinned, half-size state until clicked.

---

## UIAccess and EV Code Signing

### The Problem

By default, a standard-privilege process **cannot** send keystrokes to
windows running at a higher integrity level.  This means:

- ❌ Cannot type into an **elevated Command Prompt** (Run as Admin).
- ❌ Cannot type into **Task Manager** or **Registry Editor**.

For an on-screen keyboard used by someone with a motor disability, this is
a serious accessibility barrier.

### The Solution: UIAccess

Windows provides a mechanism called **UIAccess** specifically designed for
assistive technology like on-screen keyboards.  When a process has UIAccess
privileges:

- ✅ `SendInput` reaches **all** elevated windows on the regular desktop,
  regardless of integrity level.
- ⚠️ **Does not** grant access to the Secure Desktop (UAC consent prompts,
  Ctrl+Alt+Del, lock screen).  See [UAC and the Secure Desktop](#uac-and-the-secure-desktop)
  below for the only available workaround.

### Requirements for UIAccess

All **four** conditions must be met:

1. **UIAccess manifest**: The `.exe` must embed a manifest with
   `uiAccess="true"`.  Alpha-OSK's manifest is at
   `build/windows/alpha-osk.exe.manifest`.

2. **EV code signing**: The `.exe` must be signed with an **Extended
   Validation (EV)** code signing certificate.  Standard OV certificates
   are **not** sufficient for UIAccess.

3. **Secure location**: The `.exe` must reside in one of:
   - `C:\Program Files\`
   - `C:\Program Files (x86)\`
   - `C:\Windows\System32\`

4. **`uac_uiaccess=True` in the spec**: `build/windows/alpha-osk.spec`
   must pass `uac_uiaccess=True` to `EXE(...)`.  The manifest file alone
   is not enough, because PyInstaller 6 rewrites `requestedExecutionLevel`
   from that flag and overwrites the file's `uiAccess="true"` with
   `"false"` when it is absent.  That is how every release from 1.2.0
   (the first built with PyInstaller 6; 5.x kept the file's attribute)
   through 1.5.0 shipped `uiAccess="false"`.  `build.py` now reads the
   built exe's embedded manifest back (`manifest_check.py`) and fails the
   build if it does not request UIAccess.

If any condition is not met, Windows silently ignores `uiAccess="true"` and
launches the process with standard privileges.  The keyboard still works,
but cannot send input to elevated windows.

### How to Check if UIAccess Is Active

Alpha-OSK checks UIAccess status at startup and logs it:

```
[KeyboardApp] INFO: UIAccess: active
```

or:

```
[KeyboardApp] INFO: UIAccess: not active
```

You can also check programmatically via `src/platform/__init__.py`:

```python
from src.platform import get_platform_info
info = get_platform_info()
print(info["ui_access"])  # True or False
```

### UAC and the Secure Desktop

UIAccess solves elevated-window injection on the **regular desktop** but
does **not** get Alpha-OSK onto the **Secure Desktop**, which is where
Windows draws:

- UAC consent prompts (the password box that appears when an app asks for
  admin rights),
- the Ctrl+Alt+Del screen,
- the login and lock screens.

The Secure Desktop is a separate, isolated session that only allows
specific Microsoft-signed processes (`winlogon`, the built-in `osk.exe`,
Magnifier, Narrator).  This is intentional: it prevents malware from
spoofing the prompt or simulating clicks to approve elevation.  No
EV-signed third-party app can join, there is no public API.

#### Workaround for UAC consent prompts only

You can tell Windows to display UAC prompts on the **regular desktop**
instead of the Secure Desktop.  Once it's there, Alpha-OSK's existing
UIAccess privilege is enough to type into it.

**Trade-off:** with the Secure Desktop disabled, any same-session process
running as the user can theoretically observe or interact with the UAC
prompt.  This weakens UAC's spoofing protection.  Users with
accessibility needs often accept this trade-off; document it clearly in
release notes if you ship guidance on enabling it.

**Via `secpol.msc`** (preferred, survives Windows Update):

1. Run `secpol.msc` as administrator.
2. Navigate to **Local Policies → Security Options**.
3. Set **"User Account Control: Switch to the secure desktop when
   prompting for elevation"** to **Disabled**.
4. Reboot.

**Via the registry** (equivalent: useful for automation or Home edition,
which lacks `secpol.msc`):

```
HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System
    PromptOnSecureDesktop = 0    (REG_DWORD)
```

#### What about the login/lock screen?

There is no override for these.  They are always on the Secure Desktop.
The only on-screen keyboard available there is Microsoft's `osk.exe`,
launched via the Ease of Access (wheelchair) menu in the bottom-left of
the login screen.  Users who need an OSK at login should rely on that.

---

## Building a Standalone Executable

### Prerequisites

```powershell
pip install -r requirements-dev.txt
```

That file pins the build tools exactly (PyInstaller, and `cyclonedx-bom` for the SBOM) alongside the test tools, so a release builds with the versions CI checked. A bare `pip install pyinstaller` takes whatever is newest and skips the SBOM tool. Run it again before a release if the Python you build with has been upgraded or cleaned up: `build.py` stops at *Checking Prerequisites* with "PyInstaller not found" otherwise (2.0.0's first build did).

Optionally, install **NSIS** for an installer (otherwise you get a portable build):

```powershell
winget install NSIS.NSIS
```

### One-Command Build

The build script handles everything, PyInstaller, signing, and NSIS packaging:

```powershell
# Full signed release (eToken must be plugged in)
python build/windows/build.py

# Unsigned dev build (no eToken needed)
python build/windows/build.py --no-sign

# Re-sign / re-package without rebuilding
python build/windows/build.py --skip-build

# Verify signatures on existing build
python build/windows/build.py --verify-only

# Portable only (skip NSIS installer)
python build/windows/build.py --no-installer
```

### Manual Build (Step by Step)

```powershell
# 1. Build with PyInstaller
pyinstaller build/windows/alpha-osk.spec --noconfirm

# 2. Sign all .exe/.dll in the output
python build/windows/sign.py dist/alpha-osk/

# 3. Verify
python build/windows/sign.py dist/alpha-osk/alpha-osk.exe --verify
```

### Output

| Path | Description |
|------|-------------|
| `dist/alpha-osk/alpha-osk.exe` | Portable executable + dependencies |
| `release/Alpha-OSK-Setup-{version}.exe` | NSIS installer (if NSIS is installed) |
| `release/Alpha-OSK-Setup-{version}-requirements.lock.txt` | `pip freeze --all` of the build venv, human/pip-friendly, reproducible install via `pip install -r`. See *Dependency Lockfile & SBOM* below. |
| `release/Alpha-OSK-Setup-{version}-sbom.cyclonedx.json` | CycloneDX 1.6 SBOM of the build venv, machine/scanner-friendly, ingested directly by Trivy / Grype / OSV-Scanner / Dependency-Track. Includes per-component purl, license expression, and integrity hashes. See *Dependency Lockfile & SBOM* below. |

### What the Build Includes

- Python runtime (bundled).
- PySide6 and Qt6 libraries.
- QML UI files (`qml/`).
- Data files (`data/`: dictionaries, training corpus).
- Dashboard templates (`templates/`).
- Windows UIAccess manifest (embedded in `.exe`).
- NSIS installer license page (rendered from `build/windows/LICENSE.rtf`).
- `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md` and `docs/PRIVACY.md`, in `_internal/licenses/`. `build.py::verify_license_files` fails the build if one is missing.

### Installer pages and the EULA

The generated NSIS installer ships these pages (interactive install only, silent install via `/S` bypasses pages entirely, which is what the auto-updater path uses):

| Order | Page | Notes |
|-------|------|-------|
| 1 | Welcome | "The smartest keyboard you'll never touch." Friendly tagline + Next button. |
| 2 | **License (EULA)** | Renders `build/windows/LICENSE.rtf` in a scrollable control. **Clickwrap**: Next is greyed out until the user ticks "I have read and accept the terms of the license agreement." `MUI_LICENSEPAGE_TEXT_TOP` carries a one-line hint so the action is obvious without reading the body. RTF (not TXT) because the NSIS license control renders RTF with bold headers and the recent NSIS high-contrast-mode fix targets it. |
| 3 | Directory | Default `C:\Program Files\Alpha-OSK` (required for UIAccess, see *UIAccess and EV Code Signing*). |
| 4 | Shortcut options | Custom page: checkboxes for Desktop + Start Menu shortcuts (both default on). |
| 5 | Install | Progress bar driven by NSIS during file extraction. |
| 6 | Finish | "Launch Alpha-OSK" checkbox (defaults on) launches via `explorer.exe` for medium-IL semantics. |

If you ever need to rewrite the EULA:

1. Do not edit `build/windows/LICENSE.rtf` by hand: it is generated. The licence terms come from the top-level `LICENSE` (the unedited Apache 2.0 text), and the accessibility / privacy / auto-update notices above them are the `NOTICES` in `scripts/gen_license_rtf.py`. Keep those ASCII (`>`, `-`, `"`): `→`, the em dash and smart quotes render as mojibake on the installer's old-style license control, and the generator refuses them.
2. Run `python scripts/gen_license_rtf.py` (`--check` only compares). `tests/test_license_rtf.py` fails if the RTF is stale, and pins `LICENSE` to the published Apache 2.0 text by hash. The page leaves off the licence's appendix, which is advice to licensors and not a term.
3. Rebuild + visually confirm the page renders correctly. The "I accept" checkbox should appear at the bottom of the page and Next should grey out until it's ticked.

`build/windows/build.py::_generate_nsi_script` gates the license page on `(SCRIPT_DIR / "LICENSE.rtf").exists()`, so on its own a missing RTF would mean no license page. `build.py::verify_license_page` therefore stops the build before packaging when the RTF is missing or stale (skipped with `--no-installer`).

### Build Options

The `.spec` file (`build/windows/alpha-osk.spec`) can be customized:

| Setting | Default | Description |
|---------|---------|-------------|
| `console` | `False` | Set `True` to show a console window for debugging |
| `upx` | `True` | Compress binaries with UPX |
| `manifest` | `alpha-osk.exe.manifest` | Path to the UIAccess manifest |
| `uac_uiaccess` | `True` | What actually requests UIAccess: PyInstaller writes `requestedExecutionLevel` from this flag and ignores the manifest file's attribute. Never remove it |
| `icon` | (none) | Path to `.ico` file for the exe icon |
| `version` | generated | Version resource (FileDescription, ProductName, version). Written by the spec from `version_resource.py` and `src/__version__.py` into the work directory on every build; nothing to bump |

---

## Code Signing: EV Certificate (Current Setup)

Uses the **same EV certificate and signing workflow** as
[gitconnect's windows-desktop](../../../gitconnect/windows-desktop/docs/PACKAGING.md).

### What We Have

| Field | Value |
|-------|-------|
| **Certificate** | Sectigo Public Code Signing CA EV R36 |
| **Issued to** | OK Studio Inc. |
| **Type** | EV (Extended Validation). Shows the verified **OK Studio Inc.** publisher name. Note: EV no longer grants immediate SmartScreen trust (Microsoft removed that in 2024). See *SmartScreen warnings are NOT a signing failure* below. |
| **Hardware** | SafeNet USB eToken (physical USB key) |
| **Thumbprint** | `fc22b5221318f3f3f6b3eb2d969d7f99091557bf` |
| **Expires** | 2026-12-31 23:59:59 UTC. Nothing can be signed with it after that; files already signed stay valid, because they are timestamped. |
| **Timestamp server** | `http://timestamp.digicert.com` |
| **Sign script** | `build/windows/sign.py` (retry logic for Defender file locks) |

### Renewing the certificate

1. Order an **EV** code signing certificate for the same legal entity (OK Studio Inc., Delaware registration number 7464649). Installed copies recognise a renewal by those details and refuse anything else: see *When the certificate is renewed* in [AUTO_UPDATE.md](AUTO_UPDATE.md), including which release has to be out first.
2. Put the new thumbprint in `CERTIFICATE_SHA1` (`build/windows/sign.py`) and in the table above. **Leave `EV_CERT_SHA1_THUMBPRINT` (`src/updater.py`) alone:** it names the 2026 certificate and never moves, so that installed copies and the new build judge the renewed certificate by the same rule (a test fails if it changes).
3. Before publishing, check that installed copies accept the new installer, and that the new build will accept the one after it. Run this twice, once from a checkout of the previous release's tag and once from the commit being released:

   ```powershell
   python -c "from pathlib import Path; from src import updater; print(updater._verify_signature(Path(r'C:\path\to\Alpha-OSK-Setup-X.Y.Z.exe'), 'X.Y.Z'))"
   ```

   It must print `True` both times. `False` from the previous tag means every installed copy would refuse this update; `False` from the new commit means this release could never install the next one.

### What Gets Signed

`build/windows/build.py` signs every `.exe` in `dist/alpha-osk/` (the main
`alpha-osk.exe` and any helper executables) and the final NSIS installer
`.exe`. It does **not** sign the bundled `.dll` files: `sign_directory` takes
`exe_only=True` and `sign_build` calls it with the default. The bundled
Python and Qt DLLs therefore ship unsigned inside the signed installer, which
is the common arrangement for PyInstaller applications and is what the
auto-updater's trust chain assumes (it verifies the installer, not the
unpacked tree). An environment that enforces signatures on every loaded
module (WDAC, AppLocker) would need the DLLs signed too: `exe_only=False` in
`sign_build` covers the 318 `.dll` files, and the 24 `.pyd` extension modules
would need adding to its glob. Decided against on 2026-09-15: at one EV token
operation plus a timestamp round trip each, that is 15 to 25 minutes per
release for an environment class no user has asked for. This paragraph used
to say every DLL was signed; the September 2026 security audit found that it
never was.

### Step-by-Step: Building a Signed Release

**Prerequisites:**

- SafeNet Authentication Client installed (comes with the USB eToken)
- USB eToken physically plugged in
- Certificate visible in Windows cert store:

  ```powershell
  certutil -store -user My
  # Look for "OK Studio Inc." with thumbprint fc22b522...
  ```

**Build (from a normal, non-elevated PowerShell):**

```powershell
python build/windows/build.py
```

> **Why non-elevated?** The SafeNet eToken driver makes the certificate
> available to the **current user session**, not to elevated (admin)
> processes.  Running from an elevated shell causes "Cannot find
> certificate."  Always build from a normal shell.

**Verify signatures:**

```powershell
# Verify main exe
python build/windows/sign.py dist/alpha-osk/alpha-osk.exe --verify

# Verify installer
python build/windows/sign.py release/Alpha-OSK-Setup-{version}.exe --verify

# Quick PowerShell check
(Get-AuthenticodeSignature "dist\alpha-osk\alpha-osk.exe").Status
```

### `build/windows/sign.py`: Retry Script

The signing script handles Windows Defender temporarily locking `.exe` files
during scanning (same problem gitconnect's `sign.js` solves).  Key behaviour:

- Finds `signtool.exe` across common Windows SDK paths.
- Signs with SHA-256 + RFC 3161 timestamp.
- Retries up to 5× with linear backoff (2, 4, 6, 8 s), each `signtool` attempt capped at 60 s.
- Throws on permanent failure so the build pipeline fails loudly.

### Troubleshooting Signing

| Symptom | Cause | Fix |
|---------|-------|-----|
| `Cannot find certificate` | Running from elevated PowerShell | **Use normal shell**, eToken not visible to admin context |
| `SignTool Error: file being used by another process` | Windows Defender scanning | `sign.py` retry logic handles this automatically |
| `Cannot find certificate` by subject | Multiple certs | `sign.py` pins the `CERTIFICATE_SHA1` thumbprint, verify with `certutil -store -user My` |
| Every `signtool` attempt times out at 60 s (and `certutil` enumeration times out too) | The eToken is not answering its private-key step; the cert is not missing | Re-seat the token or log in to it in SafeNet Authentication Client, confirm with one manual `signtool` call (run it from PowerShell or cmd: Git Bash rewrites `/fd` into a file path), then `python build/windows/build.py --skip-build` re-signs the existing build without rebuilding |
| Timestamp server timeout | DigiCert slow | Alternative: `http://timestamp.sectigo.com`, edit `TIMESTAMP_SERVER` in `sign.py` |

### SmartScreen warnings are NOT a signing failure

Users (especially on a fresh PC) sometimes report the installer "isn't signed right": a blue **"Windows protected your PC"** SmartScreen box, often described as "Unknown Publisher." Before re-investigating the certificate, confirm what's actually happening, because in every case so far the signature has been fine.

Triage on the affected machine:

```powershell
Get-AuthenticodeSignature "<path>\Alpha-OSK-Setup-<ver>.exe" | Format-List Status, StatusMessage, SignerCertificate
```

- **`Status: Valid`** (the common case). The signature is trusted and shows `CN=OK Studio Inc.` This is purely **SmartScreen reputation**, not a signing problem. Microsoft removed the EV "instant reputation" fast-pass in **2024** (see the [SmartScreen reputation doc](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation)); EV and OV now build reputation identically, from download volume on both the file hash and the publisher cert. There is **no developer mechanism to prime consumer SmartScreen reputation** (the Microsoft file-submission portal only covers enterprise/managed deployments and Defender AV false-positives). The warning fades on its own as installs accumulate, and reputation **carries forward to future releases signed with the same OK Studio cert**, so keep using the same cert and never modify a file after signing. The user can install immediately via **More info, then Run anyway**, which shows the verified publisher.
- **`NotTrusted` / `UnknownError`**: the target machine is missing the Sectigo root/intermediate (offline or policy-blocked automatic root update). Get it online + Windows Update, or manually import the **Sectigo Public Code Signing Root R46** root.
- **`HashMismatch`**: corrupted download. Re-fetch the official asset.

The only guaranteed zero-warning path is the Microsoft Store (re-signs with Microsoft's cert), which is a non-starter for Alpha-OSK because it needs `SendInput` + UIAccess that Store sandboxing won't grant. The practical mitigation is the user-facing note shipped in the README and every GitHub release body (see Release Checklist step 7).

**Distribution channels that often skip the prompt (not yet adopted).** A browser download attaches the "Mark of the Web" zone tag (`Zone.Identifier` NTFS stream), and that tag is what triggers the SmartScreen App Reputation prompt. Installing through a package manager (`winget install`, Chocolatey, Scoop) usually does not attach that tag, so users typically never see the blue box even before reputation builds. The app is already a clean fit for winget (stable public releases repo, EV-signed installer, versioned asset names), so a winget manifest is the highest-value next step if the prompt is costing installs. This is likely-helps rather than guaranteed; verify current winget + SmartScreen behavior before relying on it. Reputation still accrues to the publisher cert in parallel regardless of channel, and **cert reputation carries forward to future releases**, so seasoning the OK Studio cert (funnel downloads through one canonical URL, avoid over-churning versions) is the permanent fix.

---

## NSIS Installer

The build script generates a proper NSIS installer that:

- **Defaults to `C:\Program Files\Alpha-OSK`**: required for UIAccess.
- **Lets the user choose** a different install directory.
- **Closes the running keyboard** before upgrading, allowing it to save first.
- **Detects previous installs** at different paths and offers to uninstall.
- **Creates shortcuts**: Desktop + Start Menu.
- **Registers in Add/Remove Programs** for clean uninstall.
- **Asks about AppData** on uninstall (keep learned vocabulary or delete).
- **Silent (auto-update) installs pin the target directory explicitly** instead of reading it from the registry. `installer.nsh` used to declare an `InstallDirRegKey HKCU` value that nothing in the build ever wrote, so an unprivileged local process could create that value first and redirect the next silent install into an attacker-writable directory. It's removed; the auto-updater now computes the target itself via `_install_target_dir()` and passes it as `/S /D=<dir>` (see `AUTO_UPDATE.md` for the full threat-model writeup). Interactive installs are unaffected: the Directory page below still lets the user pick, and its default is still `C:\Program Files\Alpha-OSK`.

The installer customizations live in `build/windows/installer.nsh`, following the
same macro patterns as gitconnect's `build/windows/installer.nsh`.

### Installer Upgrade Behavior

| Scenario | Behavior |
|----------|----------|
| Same directory (default `C:\Program Files\Alpha-OSK`) | Copies the settings registry tree, silently runs the old uninstaller, and restores settings before extracting new files. Preserves `%APPDATA%\alpha-osk` (learned vocabulary). |
| Different directory | Prompts user: "Remove previous version?" If yes, protects settings around the old uninstaller with the same helper. If no, both coexist. |
| Running instance detected | Interactive setup asks before closing; silent setup closes automatically. Both first request a normal exit and force termination only if the app does not exit in time. |
| Interactive uninstall | Prompts whether to delete `%APPDATA%\alpha-osk` (learned vocabulary) and the settings registry tree. |

`build/windows/upgrade_settings.nsh::RunPreviousUninstaller` protects upgrades
from releases through 1.3.0, whose uninstallers deleted the Qt settings key even
with `/S`. It copies values and subkeys directly with `RegCopyTreeW`, including
their registry types, to a unique sibling under
`HKCU\Software\alpha-osk-upgrade-backups`. It checks and flushes the copy before
starting cleanup, and restores it even if the old process reports an error.
The old command uses `/S _?=<directory>` so setup waits for the actual uninstaller
instead of its temporary-copy launcher, and the command it runs is always the
validated `<directory>\uninstall.exe` the caller resolved, never a string read
from the registry.

**Copy failure and restore failure stop setup; the old uninstaller's own exit
code does not.** That asymmetry is deliberate. On a same-directory upgrade the
helper runs before the replacement files are extracted, so aborting on the old
uninstaller's exit code left a user whose only input device is this keyboard
with the previous install already removed, no new one, no shortcuts, and a retry
that failed at the same point every time; the auto-updater's relauncher cannot
rescue that either, because it waits for a newly written executable an aborted
install never produces. A backup failure is different, since nothing destructive
has run yet, and so is a restore failure, since the settings then exist only in
the copy.

A retained recovery copy is announced in two durable places, because the message
box is auto-answered by `/SD IDOK` on the silent path the auto-updater drives and
`DetailPrint` writes to a details pane silent mode never shows: a
`LastRetainedBackup` value on the fixed `HKCU\Software\alpha-osk-upgrade-backups`
key, and `settings-recovery.txt` in the install folder. A successful restore
removes its copy, and a name already in use is stepped past rather than treated
as a failure, since `GetTempFileName` is only unique against what is in `%TEMP%`
at the time and a collision used to make every retry fail identically.

Two limits. This protects preferences still present at upgrade time, not
preferences an earlier update already erased. And **the elevated installer's
`HKEY_CURRENT_USER` is the profile that elevated**: where a standard user
elevates by typing an administrator's credentials, the tree copied and restored
is that administrator's, and the keyboard's own user is not protected. That is
the same hazard that puts the study-invite seed in HKLM.

---

## Release Checklist

End-to-end process for shipping a new Windows version. **Do not skip steps**, unsigned builds won't get UIAccess, and forgetting to bump the version means the installer overwrites without proper upgrade logic.

### 1. Bump the version

Single source of truth: `src/__version__.py`. `build/windows/build.py` reads from it; the auto-updater compares against it.

```python
__version__ = "x.y.z"
```

This flows into the installer filename (`Alpha-OSK-Setup-x.y.z.exe`), NSIS `APP_VERSION` (Add/Remove Programs), and the registry `DisplayVersion`.

**Always three parts, even for a major release: `2.0.0`, never `2.0`.** The updater's `_parse_version` accepts only a clean MAJOR.MINOR.PATCH tag and ignores anything else, so a `v2.0` release would never be offered to anyone.

### 2. Update `CHANGELOG.md`

Add a new `## [x.y.z] (YYYY-MM-DD)` section at the top under `[Unreleased]`. Categorize under `### Added` / `### Fixed` / `### Changed` / `### Chores`.

### 2a. Verify telemetry endpoint (if telemetry is in scope for this release)

Check `src/telemetry.py::DEFAULT_ENDPOINT`. It must be either:
- the empty string (telemetry stays inert; safe for any release), **or**
- the **production** Cloudflare Worker URL (not a staging URL, not localhost).

Shipping a release with a staging URL would route real users' opt-in submissions to the wrong database. Shipping with localhost would silently fail every submit. Full deployment workflow is in `../architecture/TELEMETRY.md` § "Deployment & release".

### 3. Merge the release PR

Main is protected, so the bump goes through a PR like any other change:

```bash
git switch -c chore/release-x.y.z origin/main   # or a fresh worktree
git add src/__version__.py CHANGELOG.md
git commit -m "chore(release): x.y.z"
git push -u origin chore/release-x.y.z
gh pr create --base main --title "chore(release): x.y.z"
python scripts/merge_pr.py <n>   # once CI is green
git switch main && git pull --ff-only
```

To change the version after the PR is open (2.0.0 started as 1.10.1), push a new commit to the same branch and edit the PR title. **Do not rename the branch**: GitHub closes a PR whose head branch is renamed, and it cannot be reopened, so you end up opening a fresh one.

### 4. Build + sign

**From the main checkout after step 3, in a normal (non-elevated) shell, with the eToken plugged in.** The installer must come from the commit you tag. Do not build in the release PR's worktree to save time while CI runs: that worktree is removed when the PR merges, and `dist/` and `release/` go with it (the 1.9.5 build was lost this way and redone).

```bash
python build/windows/build.py
```

The script: checks prereqs → runs PyInstaller → checks the exe's embedded manifest requests UIAccess (`verify_exe_requests_uiaccess`) → signs all `.exe` in `dist/alpha-osk/` → builds NSIS installer → checks the installer's version (`verify_installer_version`) → signs installer → verifies signatures.

### 5. Test the installer

1. Run `release/Alpha-OSK-Setup-x.y.z.exe`.
2. **Confirm the License page appears between Welcome and Directory.** The "I have read and accept…" checkbox should be unchecked by default and Next should be greyed out until it's ticked. If the page is missing, `build/windows/LICENSE.rtf` is absent or unreadable, see *Installer pages and the EULA*.
3. Verify it detects and removes the previous version (same directory: silent uninstall; different: prompts).
4. Verify install to `C:\Program Files\Alpha-OSK` and Desktop + Start Menu shortcuts.
5. Launch via the installer's "Launch Alpha-OSK" checkbox.
6. **Test UIAccess**: open an elevated Command Prompt (Run as Admin) and verify keystrokes reach it.
7. Verify `Settings → Data & Privacy → Updates` shows the new version.
8. **(If updater changed)** Manually trigger an auto-update from a prior version: confirm the download popup shows live MB/% progress, the pre-install toast appears, the relauncher splash shows the marquee progress bar settling on Done, and the post-install ✓ toast confirms the new version.
9. **(If dictation is in scope)** Enter a Deepgram key in `Settings → Dictation`, then complete one run against a real microphone. Launching the exe is not enough on its own: naming `PySide6.QtMultimedia` in the spec bundles the *module*, while opening a device also needs Qt's `multimedia` **plugin** directory, and a missing plugin surfaces as the message "The microphone could not be opened." rather than as a crash, so it will not show up in any other step. Check the device picker lists your inputs too, since it goes through the same backend.

### 6. Tag

```bash
git tag vX.Y.Z
git push origin vX.Y.Z
```

Main already carries the release commit from step 3; the tag goes on that commit.

### 7. Create the GitHub release: on the PUBLIC releases repo

Upload the installer, the lockfile, **and** the CycloneDX SBOM so the release page carries the full build record:

```bash
gh release create vX.Y.Z \
  release/Alpha-OSK-Setup-X.Y.Z.exe \
  release/Alpha-OSK-Setup-X.Y.Z-requirements.lock.txt \
  release/Alpha-OSK-Setup-X.Y.Z-sbom.cyclonedx.json \
  --repo owenpkent/alpha-osk-releases \
  --latest=false \
  --title "vX.Y.Z" \
  --notes "See https://github.com/owenpkent/alpha-osk/blob/main/CHANGELOG.md"
```

> **The `--latest` flag is never left to the default, and it has exactly two values.**
>
> - **2.0.1 only: replace `--latest=false` with `--latest`.** 2.0.1 is the bridge release and has to *become* `latest`: builds through 2.0.0 read `releases/latest` alone, so published with `--latest=false` it would never be offered to them.
> - **Every release after 2.0.1: `--latest=false`, as written above.** `releases/latest` has to keep naming 2.0.1, the last release signed with the 2026 certificate, because those builds can install nothing signed with the renewal. Builds from 2.0.1 on find later releases through the release list.
>
> **After every publish, read the pointer back:**
>
> ```bash
> gh api repos/owenpkent/alpha-osk-releases/releases/latest --jq '.tag_name, .assets[].name'
> ```
>
> It must print `v2.0.1` and `Alpha-OSK-Setup-2.0.1.exe` (with its lockfile and SBOM). Anything else, whichever flag mistake caused it, is put right with `gh release edit v2.0.1 --repo owenpkent/alpha-osk-releases --latest`. See *When the certificate is renewed* in [AUTO_UPDATE.md](AUTO_UPDATE.md).

The lockfile (~5-10 KB) is the human/pip-friendly answer; the SBOM (~100 KB) is the machine-friendly answer that compliance scanners ingest directly. See *Dependency Lockfile & SBOM* below for what each is for.

> ⚠️ **The `--repo owenpkent/alpha-osk-releases` flag is mandatory.** The auto-updater's API URL is hard-pinned to the releases repo (`src/updater.py::GITHUB_API_URL`). Forgetting `--repo` will create the release in the source repo where end users' updaters won't look. Tag the source repo for changelog tracking; publish binaries in the releases repo.

**Add the SmartScreen note to the top of every release body.** Downloaders land on the releases page, not the README, so the install warning explanation belongs there too. Prepend this block above the changelog (em-dash-free, matches the README copy):

```markdown
> **Installing on Windows: about the SmartScreen prompt.**
> On first launch you may see a blue "Windows protected your PC" screen. This is normal for newer apps and does **not** mean anything is wrong. Alpha-OSK is digitally signed by **OK Studio Inc.** Click **More info** and you will see that publisher name, then click **Run anyway** to install. The prompt stops appearing on its own as more people install. (Microsoft removed the SmartScreen fast-pass for code-signed apps in 2024, so reputation now builds from download volume, not from the certificate.)

---
```

To add it to an already-published release: `gh release view vX.Y.Z --repo owenpkent/alpha-osk-releases --json body --jq .body > body.md`, prepend the block, then `gh release edit vX.Y.Z --repo owenpkent/alpha-osk-releases --notes-file body.md`. See *SmartScreen warnings are NOT a signing failure* under Code Signing for why this is reputation, not a signing bug.

### 8. Confirm alphaosk.com picked it up

**There is nothing to edit and nothing to deploy.** The site (`owenpkent/alpha-osk-website`) reads
the newest release from the releases API on every page load (`latest` and the release list, the
higher version of the two, see `WEBSITE.md`) and writes it into its download buttons, so
publishing step 7 is what updates the site. This step is a check, not a task, and it exists so
nobody adds a "bump the version on the website" step that has no file to change.

Open [alphaosk.com](https://alphaosk.com) and check the **Windows card** in the Download
section: it must read the new version with a size (such as `v2.0.2 · 94.7 MB`), and its link must end in
`Alpha-OSK-Setup-X.Y.Z.exe` (hover it, or copy the link address; no download is needed). The
Linux card is not part of this check: a release with no AppImage leaves it on "Build it from
source", which is correct, and the header's Download button carries its version only in its
accessible label.

What the card shows instead tells you which half failed:

- **It shows 2.0.1, with a size.** The site got `releases/latest` (parked on 2.0.1, step 7) but
  not the release list, or the list did not contain an acceptable newer release. Open the
  browser's network panel, reload, and look at the request for `releases?per_page=10`. A 403 is
  GitHub's anonymous rate limit (it resets within the hour) and a request that hung is given up
  on after 8 seconds: in both cases wait and reload, and **leave the `latest` pointer alone**.
  If the request succeeded, read its response for the new tag and go down the list below.
- **It reads "Latest release" with no version.** Both requests failed for this visitor. The
  static link to the releases page is the fallback. Same checks: network panel, wait, reload.

If the list request succeeded and the release is still not offered:

- The release is a **draft** or a pre-release. The site skips both, so publish it.
- The installer is not attached yet, not under its exact name, or its upload did not finish.
  The site, like the updater, skips a release with no finished `Alpha-OSK-Setup-{version}.exe`.
  A failed upload leaves the name on the release with a size of 0: delete that asset and upload
  it again (`gh release upload vX.Y.Z <installer> --repo owenpkent/alpha-osk-releases --clobber`).
- The tag has something after the numbers, such as `v2.0.2-rc1`. That is skipped. A missing or
  capital `v` is **not** a cause: both spellings are accepted, though releases are published as
  `vX.Y.Z`.
- The release is not marked `latest`. That is on purpose after 2.0.1 (step 7) and is **not** a
  cause: the site reads the release list as well.
- The release went to the **wrong repo**. Step 7's `--repo` flag is the usual culprit, and it is
  the same mistake that leaves end users' updaters looking at nothing.
- The browser cached the page. The HTML is served `must-revalidate`, so a normal reload is enough.

A failed lookup is deliberately silent and non-fatal. With one request lost the buttons offer what
the other found, and with both lost they fall back to the static text in the markup and still link
to the releases page, so a rate limit never leaves a broken download.

### Tracking downloads

GitHub stamps a `download_count` on every release asset. To see the per-release breakdown and total:

```bash
python scripts/downloads.py
```

The script just wraps `gh api repos/owenpkent/alpha-osk-releases/releases --paginate` and sums each release's asset counts. Requires `gh` to be authenticated against an account with read access to the releases repo.

Caveat: the count includes auto-updater fetches as well as manual clicks from the release page; GitHub doesn't distinguish. Treat it as a directional number (downloads, not unique installs). If you ever need true install / DAU numbers, that requires a separate telemetry endpoint (off by default, opt-in setting); see the auto-update doc for the model.

### Bundle size

PyInstaller spec at `build/windows/alpha-osk.spec` excludes `Qt6WebEngineCore.dll` (193 MB by itself) and the WebEngine / WebView / WebChannel families. Installer is ~85 MB instead of ~165 MB. If you ever add an in-app browser, re-include them in `excludes` and re-measure, losing 100 MB of installer in one careless re-include is easy.

To inspect the bundle:

```bash
du -sm dist/alpha-osk/PySide6/* | sort -rn | head -20
```

### Dependency Lockfile & SBOM

Every release ships two dependency artefacts alongside the installer. They cover the same packages from two angles:

| Artefact | Format | Audience | Tool |
|---|---|---|---|
| `Alpha-OSK-Setup-{version}-requirements.lock.txt` | Plaintext `pip freeze` | Human reading the release page; future-you doing `pip install -r` to recreate the build venv | `pip freeze --all` |
| `Alpha-OSK-Setup-{version}-sbom.cyclonedx.json` | CycloneDX 1.6 JSON | Security scanners (Trivy, Grype, OSV-Scanner, Dependency-Track), procurement reviewers, compliance pipelines | `python -m cyclonedx_py environment` |

Both emit unconditionally on every build (including `--skip-build`, since bumping the version is what `--skip-build` is for and the filenames encode the version). Both run *before* PyInstaller's output is signed, so the SBOM reflects exactly what got bundled.

**Lockfile** (`build/windows/build.py::freeze_lockfile`). `pip freeze --all` with a short header naming the version and explaining how to reproduce the env. ~5-10 KB depending on dep count.

**SBOM** (`build/windows/build.py::emit_sbom`). `python -m cyclonedx_py environment --of JSON --sv 1.6 --output-reproducible -o ...`. CycloneDX 1.6 JSON with per-component name, version, PURL (`pkg:pypi/<name>@<version>`), license expression where the package metadata declares one, and integrity hashes. `--output-reproducible` strips time/random fields so two builds of the same env produce byte-identical SBOMs (diffs stay noise-free). About 100 KB / 80 components at the current dep set. Soft-fails (warning, no abort) if `cyclonedx-bom` isn't installed in the venv, dev builds without it still produce a working installer, they just skip the SBOM. Production release builds pull it in via `requirements-dev.txt`.

**Worker side.** `backend/cf-worker/` ships a second SBOM via `npm run sbom` (npm's built-in `npm sbom --sbom-format cyclonedx`, which writes CycloneDX 1.5). The `predeploy` npm script chains it before `wrangler deploy`, so every deploy has a fresh SBOM next to it (file is in `.gitignore`: regenerate any time from the committed `package-lock.json`). The lockfile *is* checked in, and the SBOM is read from it (`--package-lock-only`), so it is the same on every machine. It describes the build toolchain (Wrangler, TypeScript, esbuild): the worker has no runtime `dependencies`.

**CI-time CVE scanning.** `.github/workflows/ci.yml` runs `google/osv-scanner-action`, pinned by SHA (not quoted here, since a bump would leave this page stale) in two jobs: `osv-scan`, which runs on pull requests through the reusable PR workflow and fails only on vulnerabilities the PR introduces, and `osv-scan-main`, the full scan on every push to `main`. `.github/workflows/osv-nightly.yml` pins the same action for the daily full scan, and a bump changes all three occurrences together. It reads both lockfiles (`requirements-dev.txt` + `backend/cf-worker/package-lock.json`) and queries the OSV database. **Merges are gated** (`fail-on-vuln: true`): any CVE in either lockfile fails CI. The earlier known noise (six Wrangler-3.x findings: one moderate esbuild, five medium-to-high undici) was resolved by upgrading the worker to Wrangler 4.x, which ships clean esbuild and miniflare 4. The Python side had one transitive lxml advisory (GHSA-vfmq-68hx-4jfw, fixed in 6.1.0) flowing through `cyclonedx-bom`; it's pinned away via `lxml>=6.1.0` in `requirements-dev.txt`. SARIF upload to the Security tab is **disabled** (`upload-sarif: false`) by default; findings surface in the job's annotations / summary. Originally disabled because the source repo was private and GitHub Advanced Security was off; the repo went public on 2026-05-16, so SARIF upload could be re-enabled, left off for now because the job summary already carries the same findings and publishing to the Security tab is a separate disclosure decision. If a new advisory lands that we cannot fix before the next push, quarantine it with an `osv-scanner.toml` ignore entry rather than flipping `fail-on-vuln` back to false.

**Maintenance.** Bump `cyclonedx-bom` in `requirements-dev.txt` when CVE advisories appear (it's a build-only tool, so bumps are low-risk). Bump `wrangler` in `backend/cf-worker/package.json` when transitive CVEs flow through it (run `osv-scanner --lockfile=backend/cf-worker/package-lock.json` locally to confirm the fix before pushing; the worker is a minimal ESM-module / D1-binding worker, so major bumps are typically drop-in). Bump the `google/osv-scanner-action` pinned SHA (all three occurrences, in `ci.yml` and `osv-nightly.yml`) quarterly or when a feature is needed (Dependabot does not yet reliably bump reusable-workflow refs):

```bash
gh api repos/google/osv-scanner-action/releases/latest --jq '.tag_name'
gh api repos/google/osv-scanner-action/git/refs/tags/<tag> --jq '.object.sha'
```

Update the `@<sha> # <tag>` line in each place and commit.

**Quarantining an unfixable advisory.** With `fail-on-vuln: true`, an unpatched CVE against a dependency already on `main` fails the full scan on every push to `main` and the daily `osv-nightly.yml` run until it's addressed (pull requests fail only on advisories they introduce). The normal path is to upgrade the affected package (bump the direct dep, or pin a transitive constraint as we did for `lxml`). If a fix genuinely is not yet available upstream, add an `osv-scanner.toml` **beside the lockfile it applies to** (the repo root for `requirements-dev.txt`, `backend/cf-worker/` for the worker; the scanner does not look anywhere else, so a worker entry at the root is silently ignored) listing the specific advisory IDs to ignore, with a reason and a review date:

```toml
[[IgnoredVulns]]
id = "GHSA-xxxx-xxxx-xxxx"
ignoreUntil = 2026-08-01
reason = "Upstream fix not yet released; tracked in upstream issue #1234. Re-check on the review date."
```

`osv-scanner` reads the file automatically. Keep the list short and each entry's `ignoreUntil` short (weeks, not months) so the quarantine does not silently become permanent. Do **not** flip `fail-on-vuln` back to `false` globally to work around a single advisory.

### Regenerating the app icon

Source logos in `assets/`. To rebuild `build/windows/alpha-osk.ico` from a new PNG:

```python
from PIL import Image
img = Image.open("assets/logo-1024.png").convert("RGBA")
sizes = [(256,256),(128,128),(64,64),(48,48),(32,32),(16,16)]
resized = [img.resize(s, Image.LANCZOS) for s in sizes]
resized[0].save("build/windows/alpha-osk.ico", format="ICO", sizes=sizes, append_images=resized[1:])
```

---

## Installation for UIAccess

The NSIS installer handles this automatically, it defaults to
`C:\Program Files\Alpha-OSK\`, creates shortcuts, and registers the
uninstaller.

### Manual Installation (without NSIS)

```powershell
# Create installation directory
mkdir "C:\Program Files\Alpha-OSK"

# Copy build output
xcopy /E /I "dist\alpha-osk\*" "C:\Program Files\Alpha-OSK\"
```

Run from the installed location:

```powershell
"C:\Program Files\Alpha-OSK\alpha-osk.exe"
```

### Programmatic Shortcut Creation

Alpha-OSK includes helper functions for shortcut management:

```python
from src.platform.windows import (
    create_start_menu_shortcut,
    create_desktop_shortcut,
    add_to_startup,
    remove_from_startup,
)

exe = r"C:\Program Files\Alpha-OSK\alpha-osk.exe"

create_start_menu_shortcut(exe)   # Start Menu → Alpha-OSK
create_desktop_shortcut(exe)       # Desktop shortcut
add_to_startup(exe)                # Launch on login
remove_from_startup()              # Remove from Startup
```

---

## Security Notes

### Administrator Privileges and UIPI

Alpha-OSK requests administrator privileges on Windows so that `SendInput` can
reach windows running at a higher integrity level (e.g. an elevated Command
Prompt).  If the UAC prompt is declined, the keyboard falls back to standard
privileges and logs a warning, it will still work for most applications.

The privilege re-launch in `run.py` passes only the same command-line arguments
the user already supplied; no new arguments are constructed or injected.

### Shortcut Creation

The `create_shortcut` helper in `src/platform/windows.py` constructs a
PowerShell script to create `.lnk` files.  All string values passed to the
script (paths, description, icon path) have `"` characters escaped as `""`
before interpolation, preventing PowerShell string-literal breakout if a path
contains embedded quotes.

### File Import (Training Data)

`importTextFile` and `importFolder` in `src/keyboard_bridge.py` accept
user-supplied paths to read text files for training the prediction model.
These functions are intended to be driven by the user via the file picker UI
and operate entirely within the user's own filesystem permissions, no
server-side or cross-user data access is possible.

### UIAccess vs. Always-Admin

Alpha-OSK prefers the UIAccess mechanism (EV code signing + `Program Files`
install) over requiring permanent administrator rights.  UIAccess grants only
the specific capability needed for an on-screen keyboard (injecting input into
higher-integrity windows) without granting broad admin access.  See the
[UIAccess and EV Code Signing](#uiaccess-and-ev-code-signing) section above.

---

## Troubleshooting

**"Check the logs" below means `alpha-osk.log` in the config directory (`%APPDATA%\alpha-osk\`), reachable from the app at *Settings -> Data & Privacy -> Diagnostics -> Open Log Folder*. The installed build is windowed and has no console, so that file is the only place errors and crash tracebacks land, including a crash during startup (the launcher writes the traceback there before showing its error dialog).**

### Keystrokes Not Reaching Target Application

| Symptom | Cause | Fix |
|---------|-------|-----|
| Keys don't appear in any app | SendInput failing | Check logs for errors; restart Alpha-OSK |
| Keys don't appear in **elevated** apps | No UIAccess | Sign with EV cert and install to Program Files |
| Keys don't appear in **Blender / VirtualBox / a DirectInput game** | Older builds used Unicode-only injection (`VK_PACKET`) which raw-input apps filter out | Update to a build that includes scancode-mode dispatch (see "Three Injection Modes" above). If still broken, file a bug with the app name and the foreground-window class. |
| **Plain typing works over TeamViewer/RDP/VNC but Ctrl+V / Ctrl+C / other shortcuts do nothing** | Earlier builds sent chords in Virtual-Key mode; remote-desktop clients forward by scancode and dropped the modifier, so Ctrl+V arrived as a bare `v` | Update to a build where chords use scancode mode (see the chord note under "Three Injection Modes"). Letters always worked because text already used scancode mode. |
| Keys appear but **wrong case** in a specific app | OS Caps Lock LED out of sync with the OSK's Caps button | Toggle the OSK Caps button to resync, or press the physical Caps Lock once. The scancode path queries the OS Caps Lock LED, so the OSK side reflects whatever the OS thinks. |
| Keys appear but wrong characters on a non-US layout | Most chars take the scancode path which is layout-aware via `VkKeyScanW`; a few exotic chars fall back to Unicode mode (also layout-independent). File a bug with the layout name and the failing chars. |

### Window Behaviour Issues

| Symptom | Cause | Fix |
|---------|-------|-----|
| Keyboard steals focus on click | `WS_EX_NOACTIVATE` not applied | Check logs for "Failed to apply Windows extended styles" |
| Keyboard has no taskbar entry / minimize button has nowhere to go | `WS_EX_TOOLWINDOW` clear or `WS_EX_APPWINDOW` set failed | Check logs for "Failed to apply Windows extended styles". Note: the keyboard appearing in Alt+Tab is expected, not a bug (see "How This Is Achieved on Windows" above); don't re-add `WS_EX_TOOLWINDOW` to "fix" it. |
| Keyboard disappears behind other windows | Topmost not working | Try restarting Alpha-OSK |
| Taskbar button stays small and unlabelled until clicked | The hide / re-show around the style write did not run | Check logs for "Failed to apply Windows extended styles"; the re-show is in a `finally`, so a hidden keyboard means the hide itself failed |
| **Window becomes massive after moving to a different monitor** | Qt's default DPI rounding multiplies logical window dimensions when crossing monitors with different scale factors | Fixed: `PassThrough` DPI rounding policy set in `keyboard_app.py`; `onScreenChanged` in `Main.qml` clamps width to the new screen's available width |

### Build Issues

| Symptom | Cause | Fix |
|---------|-------|-----|
| `ModuleNotFoundError` at runtime | Missing hidden import | Add module to `hiddenimports` in `.spec` file |
| QML files not found | Data files not bundled | Check `datas` list in `.spec` file |
| Manifest not embedded | Wrong path in `.spec` | Verify `manifest` path is correct |

### Checking UIAccess Status

```python
# In Python
from src.platform import get_platform_info
info = get_platform_info()
print(f"UIAccess: {info.get('ui_access', False)}")
```

Or check the startup log output:

```
[KeyboardApp] INFO: UIAccess: active
```

---

## Differences from the Linux Version

| Aspect | Linux | Windows |
|--------|-------|---------|
| **Key synthesis** | `xdotool` (X11) or `ydotool` (Wayland) via subprocess | `SendInput` API via `ctypes` |
| **External deps** | `sudo apt install xdotool` | None (built-in) |
| **Text injection** | xdotool `type` (per-char Unicode) | Per-char dispatch: `KEYEVENTF_SCANCODE` for ASCII, `KEYEVENTF_UNICODE` fallback for non-ASCII / dead-key / AltGr / unsafe-shift |
| **Focus prevention** | Qt flags only | Qt flags + `WS_EX_NOACTIVATE` |
| **Elevated access** | Not applicable (X11/Wayland don't have integrity levels) | UIAccess with EV signing |
| **Config directory** | `~/.config/alpha-osk/` | `%APPDATA%\alpha-osk\` |
| **Model storage** | `~/.config/alpha-osk/models/` | `%APPDATA%\alpha-osk\models\` |
| **Venv Python path** | `venv/bin/python` | `venv\Scripts\python.exe` |
| **Build/packaging** | PyInstaller via `build/linux/build.py` (optional AppImage) | PyInstaller (`build/windows/alpha-osk.spec`) plus NSIS, driven by `build/windows/build.py` |
| **Display server** | X11 or Wayland | Windows Desktop Window Manager |

### What's Identical

- QML UI (all `.qml` files), completely shared.
- Prediction engine (n-gram, PPM, fuzzy, transformer), completely shared.
- Keyboard bridge logic (modifier state, predictions, context), shared.
- Data files (dictionaries, training corpus), shared.

---

## Architecture Reference

### Files Changed for Windows Support

| File | Change |
|------|--------|
| `src/platform/__init__.py` | NEW: Platform detection, factory, config paths |
| `src/platform/base.py` | NEW: Abstract key synthesizer interface |
| `src/platform/linux.py` | NEW: Linux backend (extracted from old bridge) |
| `src/platform/windows.py` | NEW: Windows SendInput backend |
| `src/keyboard_bridge.py` | MODIFIED: Uses platform layer instead of direct xdotool |
| `src/keyboard_app.py` | MODIFIED: Cross-platform env setup, Win32 window styles |
| `src/prediction/hybrid_predictor.py` | MODIFIED: Cross-platform model dir |
| `run.py` | MODIFIED: Cross-platform venv paths and dep checks |
| `build/windows/alpha-osk.exe.manifest` | NEW: UIAccess manifest for EV signing |
| `build/windows/alpha-osk.spec` | NEW: PyInstaller build specification |
| `build/windows/version_resource.py` | NEW: the exe's version resource, generated from `src/__version__.py` |

### Key Design Decisions

1. **ctypes, not pywin32**: We use `ctypes` to call `SendInput` directly
   rather than depending on `pywin32`.  This means **zero additional
   dependencies** on Windows: `ctypes` is part of the Python stdlib.

2. **Scancode mode for ASCII text, Unicode mode as fallback**: Originally we used `KEYEVENTF_UNICODE` for every printable character because it is layout-independent and supports the full Unicode range. That choice broke any application that filters on real virtual-key codes or reads raw scancodes (Blender, VirtualBox, DirectInput games, raw-input 3D / CAD / audio software) because Unicode injection synthesises a `WM_KEYDOWN(VK_PACKET)` that those apps ignore. The current default is `KEYEVENTF_SCANCODE`, which produces a normal `WM_KEYDOWN(VK_X)` derived from the scancode under the active layout. Per-character fallback to `KEYEVENTF_UNICODE` covers non-ASCII chars, dead-key triggers, AltGr-required chars, and the unsafe corner case where the user is physically holding Shift but the char does not need shift. See "Three Injection Modes" above for the full resolution path.

3. **Scancode events for specials and chords**: Special keys (Backspace, Enter,
   F-keys, arrows) and modifier combinations (Ctrl+C) are named by virtual-key
   code but sent through `_make_vk_scancode_event`, which translates the VK to the layout scancode and sets `KEYEVENTF_SCANCODE` so remote-desktop forwarding works. A `wVk`-mode event is only the fallback for a key with no scancode on the active layout.

4. **UIAccess via manifest**: Rather than requiring the user to run as
   Administrator (which has security implications), we use the UIAccess
   mechanism designed specifically for assistive technology.


## Building & Signing a Release (moved from CLAUDE.md)

Items from the CLAUDE.md section of this name that the sections above did not already carry.

- **Publishing: 2.0.1 goes out with `--latest`, every release after it with `--latest=false`**, and the `latest` pointer is read back after each publish (step 7 of the *Release Checklist*).
- Quick mental model: bump `src/__version__.py` and update `CHANGELOG.md` in a `chore(release)` PR, merged with `scripts/merge_pr.py`; build and sign from the **main checkout after that merge**, in a **non-elevated shell** with the eToken plugged in (`python build/windows/build.py`); test the installer in `release/`, including UIAccess against an elevated shell; `git tag vX.Y.Z && git push origin vX.Y.Z`; `gh release create` with the installer, lockfile and SBOM and `--repo owenpkent/alpha-osk-releases` (mandatory: the updater hard-pins `src/updater.py::GITHUB_API_URL` to that repo); track downloads with `python scripts/downloads.py` (includes auto-updater fetches, so directional, not unique installs).
- Asset and icon regeneration: `docs/build/BRANDING.md`.
- **The exe carries a version resource** (`build/windows/version_resource.py`), generated by the spec into the PyInstaller work directory from `src/__version__.py` and never checked in. Without one the shell names things after the bare filename: a taskbar pin made from the *running* button came out as `alpha-osk`, and Explorer suffixed it `(2)` because a pin of that name already existed (a pin is named from `FileDescription`). The publisher string must stay equal to `APP_PUBLISHER` in `build.py`, which `tests/test_windows_version_resource.py` checks; the round-trip test loads the text through PyInstaller's own parser when installed.
- **This does not rename a pin that already exists.** A pin's name is its own `.lnk` file name in `User Pinned\TaskBar`, and the taskbar's registry record (`Taskband\Favorites`) stores that name. A display-name override in that folder's `desktop.ini` (`[LocalizedFileNames]`) was tried and does not work: File Explorer showed the new name, but the taskbar was back to `alpha-osk (2)` after the next Explorer restart. The fix for an existing pin is to unpin and re-pin once the installed build carries this resource and the shortcuts carry the app ID (#138).
