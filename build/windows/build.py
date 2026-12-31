"""
Alpha-OSK Windows Build Script
================================

End-to-end build pipeline for the Windows release:

1. Check prerequisites (Python, PyInstaller, NSIS, signtool, eToken).
2. Build standalone ``.exe`` with PyInstaller.
3. Sign all ``.exe`` and ``.dll`` files with the EV certificate.
4. Package into an NSIS installer.
5. Sign the installer itself.
6. Verify all signatures.

Usage::

    # Full signed release (eToken must be plugged in)
    python build/windows/build.py

    # Unsigned dev build (no eToken needed)
    python build/windows/build.py --no-sign

    # Skip PyInstaller, just re-package and sign
    python build/windows/build.py --skip-build

    # Verify signatures on existing build
    python build/windows/build.py --verify-only

Prerequisites
-------------
- Python 3.10+ with ``pyinstaller`` installed (``pip install pyinstaller``).
- NSIS 3.x installed and ``makensis.exe`` on PATH or in default location.
- Windows SDK with ``signtool.exe`` (for signing).
- SafeNet eToken plugged in (for EV signing).
- Run from a **normal** (non-elevated) shell — eToken is not visible to
  admin processes.

Follows the same signing patterns as ``gitconnect/windows-desktop``:
- ``build/windows/sign.py`` handles retry logic for Defender file locks.
- Same EV certificate (OK Studio Inc., SHA1 thumbprint).
- Same DigiCert timestamp server.

See Also
--------
- ``build/windows/sign.py`` — Signing script with retry logic.
- ``build/windows/alpha-osk.spec`` — PyInstaller build specification.
- ``build/windows/version_resource.py`` — the exe's version resource.
- ``build/windows/manifest_check.py`` - reads the built exe's manifest back.
- ``build/windows/installer.nsh`` — NSIS installer customizations.
- ``docs/build/WINDOWS.md`` — Full Windows guide.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

# ---------------------------------------------------------------------------
#  Paths
# ---------------------------------------------------------------------------

SCRIPT_DIR = Path(__file__).parent.resolve()        # build/windows/
PROJECT_ROOT = SCRIPT_DIR.parent.parent              # repo root
DIST_DIR = PROJECT_ROOT / "dist" / "alpha-osk"
# The update screen / relauncher: a second exe in the same bundle, built
# without UIAccess (see alpha-osk.spec). Signed with everything else by
# sign_directory, which signs every .exe under DIST_DIR.
HELPER_EXE_NAME = "alpha-osk-relauncher.exe"
RELEASE_DIR = PROJECT_ROOT / "release"
# Must reach <dist>/_internal/licenses/ (the datas list in alpha-osk.spec).
LICENSE_FILES = ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "PRIVACY.md")
SPEC_FILE = SCRIPT_DIR / "alpha-osk.spec"


# ---------------------------------------------------------------------------
#  Console output helpers (same style as gitconnect's run.py)
# ---------------------------------------------------------------------------

class Colors:
    HEADER = "\033[95m"
    BLUE = "\033[94m"
    CYAN = "\033[96m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    END = "\033[0m"
    BOLD = "\033[1m"


def header(msg: str) -> None:
    print(f"\n{Colors.HEADER}{Colors.BOLD}{'=' * 60}{Colors.END}")
    print(f"{Colors.HEADER}{Colors.BOLD}{msg.center(60)}{Colors.END}")
    print(f"{Colors.HEADER}{Colors.BOLD}{'=' * 60}{Colors.END}\n")


def _safe_print(msg: str) -> None:
    """Print with fallback for terminals that can't render Unicode."""
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("ascii", errors="replace").decode("ascii"))


def step(msg: str) -> None:
    _safe_print(f"{Colors.CYAN}> {msg}{Colors.END}")


def success(msg: str) -> None:
    _safe_print(f"{Colors.GREEN}[OK] {msg}{Colors.END}")


def error(msg: str) -> None:
    _safe_print(f"{Colors.RED}[FAIL] {msg}{Colors.END}")


def warning(msg: str) -> None:
    _safe_print(f"{Colors.YELLOW}[WARN] {msg}{Colors.END}")


def info(msg: str) -> None:
    _safe_print(f"{Colors.BLUE}[INFO] {msg}{Colors.END}")


# ---------------------------------------------------------------------------
#  Prerequisite checks
# ---------------------------------------------------------------------------

def check_python() -> bool:
    """Verify Python 3.10+."""
    step("Checking Python version...")
    if sys.version_info >= (3, 10):
        success(f"Python {sys.version.split()[0]}")
        return True
    error(f"Python 3.10+ required, found {sys.version}")
    return False


def check_pyinstaller() -> bool:
    """Verify PyInstaller is installed."""
    step("Checking PyInstaller...")
    try:
        # CREATE_NO_WINDOW: python.exe is console-mode + we suppress its
        # output via capture_output, so without this flag the GUI parent
        # pops an empty cmd window per invocation.
        result = subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--version"],
            capture_output=True, text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode == 0:
            success(f"PyInstaller {result.stdout.strip()}")
            return True
    except Exception:
        pass
    error("PyInstaller not found. Install with: pip install pyinstaller")
    return False


def check_nsis() -> str | None:
    """
    Find ``makensis.exe``.

    Returns:
        Path to makensis, or None if not found.
    """
    step("Checking NSIS...")

    # Check PATH first
    on_path = shutil.which("makensis") or shutil.which("makensis.exe")
    if on_path:
        success(f"NSIS found: {on_path}")
        return on_path

    # Check common install locations
    candidates = [
        Path(r"C:\Program Files (x86)\NSIS\makensis.exe"),
        Path(r"C:\Program Files\NSIS\makensis.exe"),
    ]
    # Check via registry-style paths
    nsis_env = os.environ.get("NSIS_HOME")
    if nsis_env:
        candidates.insert(0, Path(nsis_env) / "makensis.exe")

    for p in candidates:
        if p.exists():
            success(f"NSIS found: {p}")
            return str(p)

    warning(
        "NSIS not found. Install from https://nsis.sourceforge.io/\n"
        "  Or: winget install NSIS.NSIS\n"
        "  The build will produce a portable .exe but no installer."
    )
    return None


def check_signtool() -> str | None:
    """
    Find ``signtool.exe``.

    Returns:
        Path to signtool, or None if not found.
    """
    step("Checking signtool...")
    try:
        # Import from our signing module
        sys.path.insert(0, str(SCRIPT_DIR))
        from sign import find_signtool
        path = find_signtool()
        success(f"signtool found: {path}")
        return path
    except (FileNotFoundError, ImportError):
        warning("signtool not found. Signing will be skipped.")
        return None


def check_certificate() -> bool:
    """
    Verify the EV certificate is visible in the Windows cert store.

    Uses ``certutil`` to check for our certificate thumbprint.
    """
    step("Checking EV certificate...")
    from sign import CERTIFICATE_SHA1

    try:
        # CREATE_NO_WINDOW: certutil is console-mode + we suppress its
        # output via capture_output, so without this flag the GUI parent
        # pops an empty cmd window during certificate detection.
        #
        # timeout is generous (90s): with a SafeNet eToken plugged in,
        # ``certutil -store -user My`` enumerates the hardware token and
        # is routinely slow (tens of seconds).  This is only an advisory
        # pre-check -- sign.py selects the cert by thumbprint and fails
        # loudly if it is genuinely absent -- so on timeout/error we
        # PROCEED rather than silently disabling signing.  (An earlier
        # 30s timeout here caused signed releases to ship UNSIGNED
        # whenever the token was slow to enumerate.)
        result = subprocess.run(
            ["certutil", "-store", "-user", "My"],
            capture_output=True, text=True, timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        warning(
            "certutil cert enumeration timed out (common when a SafeNet\n"
            "  eToken is plugged in -- it is slow to enumerate).\n"
            "  Proceeding with signing anyway; signtool selects the cert\n"
            "  by thumbprint and will fail loudly if it is truly absent."
        )
        return True
    except Exception as e:
        warning(
            f"Could not run certutil pre-check ({e}); proceeding anyway.\n"
            "  signtool will fail loudly if the certificate is absent."
        )
        return True

    if CERTIFICATE_SHA1.lower() in result.stdout.lower():
        success("EV certificate found (OK Studio Inc.)")
        return True
    warning(
        "EV certificate not found in user store.\n"
        "  Ensure the SafeNet eToken is plugged in.\n"
        "  Verify with: certutil -store -user My"
    )
    return False


# ---------------------------------------------------------------------------
#  Build steps
# ---------------------------------------------------------------------------

def build_pyinstaller() -> bool:
    """
    Run PyInstaller to produce the standalone application directory.

    Output: ``dist/alpha-osk/`` containing ``alpha-osk.exe`` + dependencies.
    """
    header("Building with PyInstaller")

    if not SPEC_FILE.exists():
        error(f"Spec file not found: {SPEC_FILE}")
        return False

    step(f"Running PyInstaller with {SPEC_FILE.name}...")

    result = subprocess.run(
        [sys.executable, "-m", "PyInstaller", str(SPEC_FILE), "--noconfirm"],
        cwd=str(PROJECT_ROOT),
    )

    if result.returncode != 0:
        error("PyInstaller build failed")
        return False

    for exe_name in ("alpha-osk.exe", HELPER_EXE_NAME):
        exe = DIST_DIR / exe_name
        if not exe.exists():
            error(f"Expected output not found: {exe}")
            return False

    success(f"Build complete: {DIST_DIR}")

    # Count files
    file_count = sum(1 for _ in DIST_DIR.rglob("*") if _.is_file())
    total_size = sum(f.stat().st_size for f in DIST_DIR.rglob("*") if f.is_file())
    info(f"  {file_count} files, {total_size / 1024 / 1024:.1f} MB total")

    return True


def freeze_lockfile() -> Path | None:
    """Capture ``pip freeze`` output as a release-time lockfile.

    Writes ``release/Alpha-OSK-Setup-{version}-requirements.lock.txt``
    containing every Python package + exact version that was resolved
    in the build venv.  PyInstaller bundles whatever pip resolved at
    build time, so this lockfile is the reproducible record of what
    actually went into the frozen exe.

    Not a CycloneDX / SPDX SBOM (no licenses, no purls, no signed
    statements), but it's the cheapest possible answer to "what shipped
    in version X.Y.Z?" -- a single text file, no new build dependency.
    The proper SBOM upgrade path is documented in docs/build/WINDOWS.md.

    Returns the lockfile path on success, None on failure.
    """
    header("Capturing Python Dependency Lockfile")

    RELEASE_DIR.mkdir(parents=True, exist_ok=True)

    # Single source of truth -- bump src/__version__.py and rebuild.
    sys.path.insert(0, str(PROJECT_ROOT))
    from src.__version__ import __version__ as version
    lockfile = RELEASE_DIR / f"Alpha-OSK-Setup-{version}-requirements.lock.txt"

    step("Running pip freeze...")
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "freeze", "--all"],
            capture_output=True, text=True, timeout=60, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        error(f"pip freeze failed: {exc}")
        return None

    # Prepend a header so consumers (auditors, future-us) know the
    # version this lockfile pins and how it was produced.
    body = (
        f"# Alpha-OSK {version} -- Python dependency lockfile\n"
        f"# Generated by build/windows/build.py via `pip freeze --all`.\n"
        f"# Reproduce the exact build venv: `pip install -r <this file>`.\n"
        f"# This is a build-reproducibility record, NOT a CycloneDX/SPDX SBOM.\n"
        f"\n"
        + result.stdout
    )
    lockfile.write_text(body, encoding="utf-8")

    package_count = sum(
        1 for line in result.stdout.splitlines()
        if line.strip() and not line.startswith("#")
    )
    success(f"Lockfile written: {lockfile.name} ({package_count} packages)")
    return lockfile


def emit_sbom() -> Path | None:
    """Generate a CycloneDX 1.6 SBOM of the build venv.

    Writes ``release/Alpha-OSK-Setup-{version}-sbom.cyclonedx.json``
    containing structured component metadata (name, version, PURL,
    license expression where pkg metadata declares one, integrity
    hashes) for every Python package in the build venv.  This is the
    machine-readable counterpart to the plaintext lockfile from
    ``freeze_lockfile`` -- same packages, format that security scanners
    (Trivy, Grype, OSV-Scanner, Dependency-Track) ingest directly.

    Why both:
        * the lockfile is a pip-installable record (human-friendly,
          re-creates the env with ``pip install -r``);
        * the SBOM is the supply-chain document (machine-friendly,
          carries license + hash + purl per component, satisfies
          procurement / federal supply-chain audits).

    ``--output-reproducible`` strips time- and random-based fields so
    two builds of the same env produce byte-identical SBOMs, which
    keeps diffs noise-free.  ``--sv 1.6`` pins the spec version so
    consumers don't need to handle a moving target.

    Soft-fails (returns None + warning) if cyclonedx-bom isn't
    installed -- dev builds without it still produce a working .exe,
    they just skip the SBOM.  Production release builds should have
    it via requirements-dev.txt.
    """
    header("Generating CycloneDX SBOM")

    RELEASE_DIR.mkdir(parents=True, exist_ok=True)

    sys.path.insert(0, str(PROJECT_ROOT))
    from src.__version__ import __version__ as version
    sbom = RELEASE_DIR / f"Alpha-OSK-Setup-{version}-sbom.cyclonedx.json"

    step("Running cyclonedx-py environment...")
    try:
        subprocess.run(
            [
                sys.executable, "-m", "cyclonedx_py", "environment",
                "--of", "JSON",
                "--sv", "1.6",
                "--output-reproducible",
                "-o", str(sbom),
            ],
            check=True, timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError:
        warning(
            "cyclonedx-bom not installed -- SBOM skipped.\n"
            "  Install with: pip install -r requirements-dev.txt"
        )
        return None
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        warning(f"SBOM generation failed: {exc}")
        return None

    if not sbom.exists():
        warning(f"SBOM file not created: {sbom}")
        return None

    size_kb = sbom.stat().st_size / 1024
    success(f"SBOM written: {sbom.name} ({size_kb:.1f} KB, CycloneDX 1.6)")
    return sbom


def sign_build(signtool_path: str) -> bool:
    """
    Sign all ``.exe`` and ``.dll`` files in the build output.

    Uses ``build/windows/sign.py`` for retry logic.
    """
    header("Signing Build Output")

    sys.path.insert(0, str(SCRIPT_DIR))
    from sign import sign_directory

    try:
        count = sign_directory(str(DIST_DIR), signtool_path)
        success(f"Signed {count} files")
        return True
    except RuntimeError as e:
        error(f"Signing failed: {e}")
        return False


def build_nsis_installer(makensis_path: str) -> Path | None:
    """
    Build the NSIS installer from the PyInstaller output.

    Generates a temporary ``.nsi`` script that:
    - Installs to ``C:\\Program Files\\Alpha-OSK`` (required for UIAccess).
    - Includes all files from ``dist/alpha-osk/``.
    - Creates Start Menu and Desktop shortcuts.
    - Handles uninstall (with optional AppData cleanup).
    - Includes the custom ``installer.nsh`` macros.

    Returns:
        Path to the generated installer ``.exe``, or None on failure.
    """
    header("Building NSIS Installer")

    RELEASE_DIR.mkdir(parents=True, exist_ok=True)

    # Single source of truth — bump src/__version__.py and rebuild.
    sys.path.insert(0, str(PROJECT_ROOT))
    from src.__version__ import __version__ as version
    installer_name = f"Alpha-OSK-Setup-{version}"
    installer_exe = RELEASE_DIR / f"{installer_name}.exe"

    # Generate NSI script
    nsi_content = _generate_nsi_script(version, installer_name)
    nsi_file = SCRIPT_DIR / "_alpha-osk-installer.nsi"
    nsi_file.write_text(nsi_content, encoding="utf-8")

    step(f"Running makensis...")
    result = subprocess.run(
        [makensis_path, str(nsi_file)],
        cwd=str(PROJECT_ROOT),
    )

    # Clean up temp NSI file
    nsi_file.unlink(missing_ok=True)

    if result.returncode != 0:
        error("NSIS build failed")
        return None

    if not installer_exe.exists():
        error(f"Installer not found at: {installer_exe}")
        return None

    size_mb = installer_exe.stat().st_size / 1024 / 1024
    success(f"Installer built: {installer_exe} ({size_mb:.1f} MB)")
    return installer_exe


def _read_app_user_model_id() -> str:
    """The taskbar identity the running app sets on itself.

    Read out of ``src/keyboard_app.py`` (the single definition,
    ``APP_USER_MODEL_ID``) rather than restated here, because the
    installer stamps this exact string onto the Start Menu / Desktop
    shortcuts and a second copy is how the two would drift: a shortcut
    stamped with anything else fails to group with the running window
    and the taskbar shows two buttons for the same app.  Read by regex
    instead of import so generating the installer script never drags
    PySide6 into the build process.
    """
    source = (PROJECT_ROOT / "src" / "keyboard_app.py").read_text(encoding="utf-8")
    match = re.search(r'^APP_USER_MODEL_ID = "([^"]+)"', source, re.MULTILINE)
    if not match:
        raise RuntimeError(
            "APP_USER_MODEL_ID not found in src/keyboard_app.py; the installer "
            "cannot stamp shortcuts with an identity it cannot read"
        )
    return match.group(1)


def _generate_nsi_script(version: str, installer_name: str) -> str:
    """
    Generate the NSIS ``.nsi`` script content.

    This creates a proper Windows installer that:
    - Defaults to ``C:\\Program Files\\Alpha-OSK`` (for UIAccess).
    - Lets the user change the install directory.
    - Creates Start Menu + Desktop shortcuts.
    - Registers an uninstaller.
    - Includes the ``installer.nsh`` custom macros.
    """
    dist_dir_nsis = str(DIST_DIR).replace("/", "\\")
    app_aumi = _read_app_user_model_id()
    installer_nsh = str(SCRIPT_DIR / "installer.nsh").replace("/", "\\")
    release_dir_nsis = str(RELEASE_DIR).replace("/", "\\")
    # Icon path (if it exists)
    icon_path = str(SCRIPT_DIR / "alpha-osk.ico").replace("/", "\\")
    has_icon = (SCRIPT_DIR / "alpha-osk.ico").exists()

    # Build file list from dist directory
    file_install_lines = []
    file_uninstall_lines = []
    current_outpath = "."  # Track current SetOutPath to avoid redundant changes
    if DIST_DIR.exists():
        for f in sorted(DIST_DIR.rglob("*")):
            if f.is_file():
                rel = f.relative_to(DIST_DIR)
                parent = str(rel.parent).replace("/", "\\")
                if parent == ".":
                    # Root-level file — reset SetOutPath if we were in a subdir
                    if current_outpath != ".":
                        file_install_lines.append('  SetOutPath "$INSTDIR"')
                        current_outpath = "."
                    file_install_lines.append(
                        f'  File "{f}"'
                    )
                    file_uninstall_lines.append(
                        f'  Delete "$INSTDIR\\{rel.name}"'
                    )
                else:
                    if current_outpath != parent:
                        file_install_lines.append(
                            f'  SetOutPath "$INSTDIR\\{parent}"'
                        )
                        current_outpath = parent
                    file_install_lines.append(
                        f'  File "{f}"'
                    )
                    file_uninstall_lines.append(
                        f'  Delete "$INSTDIR\\{rel}"'
                    )

    files_block = "\n".join(file_install_lines)
    uninstall_files = "\n".join(file_uninstall_lines)

    icon_line = f'!define MUI_ICON "{icon_path}"' if has_icon else "; No icon file found"
    unicon_line = f'!define MUI_UNICON "{icon_path}"' if has_icon else ""

    # Branding images
    header_path = str(SCRIPT_DIR / "installer-header.bmp").replace("/", "\\")
    sidebar_path = str(SCRIPT_DIR / "installer-sidebar.bmp").replace("/", "\\")
    has_header = (SCRIPT_DIR / "installer-header.bmp").exists()
    has_sidebar = (SCRIPT_DIR / "installer-sidebar.bmp").exists()

    # EULA: clickwrap Apache 2.0 license (generated from the root LICENSE
    # by scripts/gen_license_rtf.py, never edited by hand). RTF renders with bold headers and
    # plays nicely with the recent NSIS high-contrast-mode fix on the
    # license control. ``MUI_LICENSEPAGE_CHECKBOX`` forces the user to
    # tick a box before Next un-greys; that's the modern clickwrap
    # pattern most installers (and every commercial EULA guide) ship.
    # Silent install (``/S``, used by the auto-updater) bypasses pages
    # entirely so this never blocks an upgrade.
    license_path = str(SCRIPT_DIR / "LICENSE.rtf").replace("/", "\\")
    has_license = (SCRIPT_DIR / "LICENSE.rtf").exists()
    if has_license:
        license_checkbox_def = "!define MUI_LICENSEPAGE_CHECKBOX"
        license_checkbox_text = (
            '!define MUI_LICENSEPAGE_CHECKBOX_TEXT '
            '"I have read and accept the terms of the license agreement."'
        )
        license_text_top = (
            '!define MUI_LICENSEPAGE_TEXT_TOP '
            '"Please review the license terms. '
            'You must accept them to install Alpha-OSK."'
        )
        license_page_insert = (
            f'!insertmacro MUI_PAGE_LICENSE "{license_path}"'
        )
    else:
        license_checkbox_def = ""
        license_checkbox_text = ""
        license_text_top = ""
        license_page_insert = (
            "; (no LICENSE.rtf found - license page skipped)"
        )

    return f"""; Alpha-OSK NSIS Installer
; Auto-generated by build/windows/build.py
; Do not edit — regenerated on every build.

!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "LogicLib.nsh"
; WM_SETFONT, for the fixed-pitch sample-payload block on the invite page.
!include "WinMessages.nsh"

; --- App metadata ---
!define APP_NAME "Alpha-OSK"
!define APP_VERSION "{version}"
!define APP_PUBLISHER "OK Studio Inc."
!define APP_URL "https://github.com/owenpkent/alpha-osk"
!define APP_EXE "alpha-osk.exe"
!define APP_GUID "alpha-osk-keyboard"
; The Qt settings organisation, i.e. HKCU\\Software\\${{APP_ORG}}.  MUST match
; app.setOrganizationName() in src/keyboard_app.py: that key is where every
; user setting lives, and the uninstaller is the only thing that removes it.
; Windows registry keys are case-insensitive, so "Alpha-OSK" would resolve to
; this same key -- do not spell it from ${{APP_NAME}}.
!define APP_ORG "alpha-osk"
; The taskbar identity the running app sets on itself
; (keyboard_app.py::APP_USER_MODEL_ID, read from that file at generation
; time so the two cannot drift).  Stamped onto the Start Menu / Desktop
; shortcuts by StampShortcutAppId below; a shortcut without it does not
; group with the running window and the taskbar shows two buttons.
!define APP_AUMI "{app_aumi}"
!define INSTALL_DIR "$PROGRAMFILES64\\Alpha-OSK"

; --- Installer metadata ---
Name "${{APP_NAME}} ${{APP_VERSION}}"
OutFile "{release_dir_nsis}\\{installer_name}.exe"
; $INSTDIR comes from InstallDir below, or an explicit /D= on the
; command line (see src/updater.py::_launch_installer). Deliberately no
; InstallDirRegKey: nothing in this build ever writes
; HKCU\\Software\\Alpha-OSK, so that key exists only if something else
; (potentially unprivileged, attacker-controlled) created it, and NSIS
; prefers a present InstallDirRegKey value over the InstallDir default.
InstallDir "${{INSTALL_DIR}}"
RequestExecutionLevel admin

; --- Version resource ---
; Load-bearing, not metadata.  src/updater.py::_verify_signature reads
; this installer's own embedded FileVersion and refuses to run it unless
; it matches the release the updater asked for, precisely so a renamed
; or re-uploaded asset cannot roll users back onto an older signed
; build.  An installer with no version resource reports an empty string,
; which fails that check closed: it is rejected exactly like a forgery.
; NSIS requires VIProductVersion to carry all four components.
VIProductVersion "{version}.0"
VIAddVersionKey /LANG=1033 "ProductName" "${{APP_NAME}}"
VIAddVersionKey /LANG=1033 "FileVersion" "{version}.0"
VIAddVersionKey /LANG=1033 "ProductVersion" "{version}.0"
VIAddVersionKey /LANG=1033 "CompanyName" "${{APP_PUBLISHER}}"
VIAddVersionKey /LANG=1033 "LegalCopyright" "Copyright (C) ${{APP_PUBLISHER}}"
VIAddVersionKey /LANG=1033 "FileDescription" "${{APP_NAME}} Setup"
{icon_line}
{unicon_line}

; --- Variables for shortcut options ---
Var CreateDesktopShortcut
Var CreateStartMenuShortcut

; --- Variables for the research-participation invite page below ---
Var StudyInvite
Var StudyInviteCheckboxHwnd
Var StudyInviteMonoFont

; --- MUI Branding ---
!define MUI_ABORTWARNING
; Runs once the installer window exists (MUI2 calls it from .onGUIInit).
; Must be defined before MUI_LANGUAGE, which is what emits that function.
!define MUI_CUSTOMFUNCTION_GUIINIT AlphaOskGuiInit
{"!define MUI_HEADERIMAGE" if has_header else ""}
{"!define MUI_HEADERIMAGE_BITMAP " + '"' + header_path + '"' if has_header else ""}
{"!define MUI_HEADERIMAGE_RIGHT" if has_header else ""}
{"!define MUI_WELCOMEFINISHPAGE_BITMAP " + '"' + sidebar_path + '"' if has_sidebar else ""}
{"!define MUI_UNWELCOMEFINISHPAGE_BITMAP " + '"' + sidebar_path + '"' if has_sidebar else ""}
!define MUI_WELCOMEPAGE_TITLE "Welcome to Alpha-OSK ${{APP_VERSION}}"
!define MUI_WELCOMEPAGE_TEXT "The smartest keyboard you'll never touch.$\\r$\\n$\\r$\\nClick less. Type faster. Alpha-OSK predicts what you want to say before you finish typing it.$\\r$\\n$\\r$\\nClick Next to install."
!define MUI_FINISHPAGE_TITLE "Alpha-OSK Installed"
!define MUI_FINISHPAGE_TEXT "Alpha-OSK has been installed on your computer.$\\r$\\n$\\r$\\nClick Launch to start using it now."
; Launch as the original (non-elevated) user via Explorer shell
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Launch ${{APP_NAME}}"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchAsUser

; --- License page (clickwrap) ---
{license_checkbox_def}
{license_checkbox_text}
{license_text_top}

; --- Pages ---
!insertmacro MUI_PAGE_WELCOME
{license_page_insert}
!insertmacro MUI_PAGE_DIRECTORY
Page custom ShortcutOptionsPage ShortcutOptionsLeave
Page custom StudyInvitePage StudyInviteLeave
; Asked here, not in .onInit: over a visible window, and only once the user
; has committed to the install.  See customCloseRunningApp in installer.nsh.
!define MUI_PAGE_CUSTOMFUNCTION_PRE ConfirmCloseRunningApp
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

; --- Uninstaller pages ---
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

; --- Language ---
!insertmacro MUI_LANGUAGE "English"

; --- Include custom macros ---
!include "{installer_nsh}"

; ============================================================
;  Shortcut Options Page
; ============================================================
Function ShortcutOptionsPage
  ; Without this the header still reads "Choose Install Location", carried
  ; over from MUI_PAGE_DIRECTORY: a custom page sets no header of its own.
  !insertmacro MUI_HEADER_TEXT "Shortcuts" "Choose which shortcuts to create."
  nsDialogs::Create 1018
  Pop $0
  ${{If}} $0 == error
    Abort
  ${{EndIf}}

  ; Popped and discarded, not left on the stack.  Every ${{NSD_Create*}} is a
  ; nsDialogs::CreateControl call and pushes the control's handle, so an
  ; unpopped one strands an item for the life of the process and a page the
  ; user can reach twice strands one per visit.  This was the only such site
  ; in the file; the invite page pops all five of its controls.
  ${{NSD_CreateLabel}} 0 0 100% 20u "Choose which shortcuts to create:"
  Pop $0

  ; Seeded from the variables, not from a literal BST_CHECKED, for the
  ; reason the consent box next door carries a guard: NSIS rebuilds a
  ; custom page's dialog every time the page is entered, so a literal
  ; re-ticks both boxes on a return visit and ShortcutOptionsLeave then
  ; records the default rather than the answer.  Untick Desktop, click
  ; Back, click Next, and the shortcut was created anyway.
  ;
  ; No guard is needed here because .onInit already seeds both variables
  ; to BST_CHECKED, so the variable IS the default on a first visit and
  ; the user's own answer on any later one.
  ${{NSD_CreateCheckbox}} 20u 30u 100% 15u "Create Desktop shortcut"
  Pop $1
  ${{NSD_SetState}} $1 $CreateDesktopShortcut

  ${{NSD_CreateCheckbox}} 20u 50u 100% 15u "Create Start Menu shortcut"
  Pop $2
  ${{NSD_SetState}} $2 $CreateStartMenuShortcut

  nsDialogs::Show
FunctionEnd

Function ShortcutOptionsLeave
  ${{NSD_GetState}} $1 $CreateDesktopShortcut
  ${{NSD_GetState}} $2 $CreateStartMenuShortcut
FunctionEnd

; ============================================================
;  Research Participation Invite Page (optional, opt-in telemetry)
; ============================================================
; Never runs during a silent install (/S, which is all the auto-updater
; ever uses -- see src/updater.py::_launch_installer). A custom page's
; Show/Leave functions are only invoked when NSIS is actually drawing
; wizard pages, so $StudyInvite stays "" on every auto-update and the
; registry seed below is simply never written on that path.
Function StudyInvitePage
  ; See the note in ShortcutOptionsPage: without this the header reads
  ; "Choose Install Location" over a page about research participation.
  !insertmacro MUI_HEADER_TEXT "Help improve Alpha-OSK" "Optional. Share ten anonymous totals about your typing."
  nsDialogs::Create 1018
  Pop $0
  ${{If}} $0 == error
    Abort
  ${{EndIf}}

  ; ---------------------------------------------------------------
  ; LAYOUT BUDGET: the page area is exactly 140u tall.  A control
  ; placed past that is clipped by its parent dialog and simply never
  ; draws -- it still reports itself visible, so this fails silently.
  ; The "Read more" link shipped at 144u and was invisible for exactly
  ; that reason.  Nothing below may end past 140u; the guard is
  ; tests/test_windows_installer.py::TestTheStudyPageFitsItsDialog.
  ; ---------------------------------------------------------------
  ; No in-page title: the header set above already reads "Help improve
  ; Alpha-OSK", and repeating it here cost a line of a page that has none
  ; to spare.
  ;
  ; Three jobs, in this order.  Say the numbers are COUNTS before naming
  ; any of them: the first wording led with "keystrokes, words, ..." as a
  ; bare list, which reads as though the typed text itself is sent.  Then
  ; say what they are FOR, because a request with no stated purpose reads
  ; as collection for its own sake, and this one has a specific answer.
  ; Then show the message, so none of the first two has to be taken on
  ; trust.
  ${{NSD_CreateLabel}} 0 0u 100% 34u "Once a week, Alpha-OSK can send ten numbers. Every one is a total: a count of how often something happened, never anything you typed. They are the only measure of whether the predictions really save you clicks, which settings people can actually use, and whether a release helped or hurt. This is the entire message, exactly as it is sent:"
  Pop $1

  ; The sample IS the explanation, so it has to be the real field names
  ; from src/telemetry.py::_build_payload with plausible values, not an
  ; abridged or prettified stand-in: this is the one part of the page
  ; that can be checked against the product, and it is worth nothing if
  ; it does not match.  app_version is the live define rather than a
  ; literal, so a sample cannot go stale, and it sits at the end of its
  ; row because a longer version number would otherwise shift the column
  ; to its right.
  ${{NSD_CreateLabel}} 0 36u 100% 54u "anon_id            8f2c1a9e-4d63-4b10-9f27-b4718c0ad5e2$\\r$\\nos                 windows            app_version        ${{APP_VERSION}}$\\r$\\nkeystrokes         48,210             words              7,940$\\r$\\nminutes            1,183              sessions           214$\\r$\\nprediction_offers  12,305             predictions        3,118$\\r$\\nkeystrokes_saved   9,442"
  Pop $2
  ; Fixed pitch, or the columns above do not line up and the block reads
  ; as prose rather than as a record.  Deliberately unguarded: if the
  ; typeface is missing the label keeps the dialog font, which is uglier
  ; and still correct, and a font lookup must never be able to fail an
  ; install.
  CreateFont $StudyInviteMonoFont "Consolas" 8 400
  SendMessage $2 ${{WM_SETFONT}} $StudyInviteMonoFont 1

  ${{NSD_CreateLabel}} 0 92u 100% 17u "Never the words you type, your files, your screen, or your IP address. You can turn this off any time in Settings, or delete everything you have shared."
  Pop $3

  ${{NSD_CreateLink}} 0 110u 100% 10u "Read more about the study"
  Pop $4
  ${{NSD_OnClick}} $4 StudyInviteLinkClick

  ; TICKED BY DEFAULT, and everything above is what pays for it: the
  ; purpose is stated, the exact payload is on screen, and one click
  ; declines.  It shipped unticked until 2026-09-08.
  ;
  ; The argument against was checked against the sources rather than
  ; assumed, and it is stronger than the usual hand-wave about cookies.
  ; Three findings, each from a primary text:
  ;   - This is inside ePrivacy Art 5(3) despite there being no browser
  ;     and no cookie.  EDPB Guidelines 2/2023 v2.0 (7 Oct 2024) para 33
  ;     describes this app almost exactly: an entity "distributes
  ;     software on the terminal equipment of the user that is stored and
  ;     will then proactively call an Application Programming Interface
  ;     ('API') endpoint over the network.  Such access clearly falls
  ;     within the scope of Article 5(3) ePD."  Para 44 draws the line
  ;     where we cross it: local-only use is fine, "but when this
  ;     information or any derivation of this information is accessed,
  ;     Article 5(3) ePD would apply."  Writing telemetry.json is the
  ;     storage limb (para 36, "customized software, regardless of who
  ;     created or installed" it); the weekly POST is the access limb.
  ;   - Art 5(3) requires consent, and CJEU C-673/17 (Planet49, 1 Oct
  ;     2019) holds consent "is not validly constituted if ... permitted
  ;     by way of a pre-checked checkbox which the user must deselect".
  ;     GDPR Recital 32 says the same in terms: "Silence, pre-ticked
  ;     boxes or inactivity should not therefore constitute consent."
  ;   - The obvious escape is closed.  EDPB Opinion 5/2019 para 40: Art
  ;     5(3) "shall take precedence over article 6 of the GDPR with
  ;     regards to the activity of storing or gaining access to this
  ;     information", so "the controller cannot rely on the full range of
  ;     possible lawful grounds" -- no legitimate-interests route for the
  ;     storage/access step.  (Note Art 5(3) bites whether or not the
  ;     payload is personal data, so the anon_id question does not
  ;     rescue it either.)
  ; So for a user in the EU this default is defective, not merely untidy.
  ;
  ; Against that, and why it ships anyway: no DPA has been found to have
  ; enforced against a small or open-source desktop app over usage
  ; telemetry, and VS Code, Firefox, Docker Desktop, the .NET SDK and
  ; Homebrew all ship telemetry ON with no box at all, which makes a
  ; visible ticked box the more conservative position rather than the
  ; less.  Owen's call, made with both in view.
  ;
  ; What this checkbox does NOT do is enrol anyone in the typing study,
  ; which has its own consent form in the app (docs/research/
  ; STUDY_CONSENT.md).  An earlier version of this comment said a
  ; pre-ticked box weakened the study; that was simply wrong, and the
  ; research objection does not apply to this page at all.
  ;
  ; To reverse it, drop the SetState below and flip
  ; tests/test_windows_installer.py::TestTheCheckboxDefaultsToChecked.
  ${{NSD_CreateCheckbox}} 0 124u 100% 12u "Yes, share anonymous usage statistics"
  Pop $StudyInviteCheckboxHwnd
  ; Ticked on the way in, but NOT over a decline the user has already made.
  ; NSIS rebuilds a custom page's dialog every time the page is entered, so
  ; an unconditional SetState here re-ticks the box on a return visit: untick
  ; it, click Back, click Next, and the decline is gone with nothing on screen
  ; to say so, because StudyInviteLeave then reads the box rather than the
  ; choice.  Unticked was the safe direction to be wrong in and this was
  ; harmless while that was the default; ticked, it silently reverses the one
  ; answer the page exists to collect, which is exactly the defect the note
  ; above is about.  $StudyInvite is "" until the page has been left once.
  ${{If}} $StudyInvite != "declined"
    ${{NSD_SetState}} $StudyInviteCheckboxHwnd ${{BST_CHECKED}}
  ${{EndIf}}

  nsDialogs::Show
FunctionEnd

Function StudyInviteLinkClick
  ExecShell "open" "https://alphaosk.com/study"
FunctionEnd

Function StudyInviteLeave
  ${{NSD_GetState}} $StudyInviteCheckboxHwnd $0
  ${{If}} $0 == ${{BST_CHECKED}}
    StrCpy $StudyInvite "accepted"
  ${{Else}}
    StrCpy $StudyInvite "declined"
  ${{EndIf}}
FunctionEnd

; ============================================================
;  .onInit — runs on installer start
; ============================================================
Function .onInit
  !insertmacro customInit

  ; Default shortcut options to checked
  StrCpy $CreateDesktopShortcut ${{BST_CHECKED}}
  StrCpy $CreateStartMenuShortcut ${{BST_CHECKED}}

  ; Empty unless the study-invite page actually runs and the user leaves
  ; it (see the page functions above): stays "" for the whole install on
  ; every silent /S run, which is what keeps an auto-update from ever
  ; touching the registry seed below.
  StrCpy $StudyInvite ""
FunctionEnd

; ============================================================
;  .onGUIInit: runs once the installer window has been created
; ============================================================
Function AlphaOskGuiInit
  !insertmacro customGuiInit
FunctionEnd

; ============================================================
;  INSTFILES page pre: close a running Alpha-OSK before extracting
; ============================================================
Function ConfirmCloseRunningApp
  !insertmacro customCloseRunningApp
FunctionEnd

; ============================================================
;  Closing a running Alpha-OSK
; ============================================================
; Functions rather than macros because both close paths use them, and a
; macro inserted twice would declare its labels twice.  Called from
; .onInit as well as from a page, so neither may touch the GUI.
Function AlphaOskIsRunning
  !insertmacro customAlphaOskIsRunning
FunctionEnd

Function CloseAlphaOsk
  !insertmacro customCloseAlphaOsk
FunctionEnd

; ============================================================
;  Taskbar identity for shortcuts
; ============================================================
; A Function, not an inline macro, because it is called once per
; shortcut and a macro inserted per call site would duplicate its body.
Function StampShortcutAppId
  !insertmacro customStampShortcutAppId
FunctionEnd

; ============================================================
;  Launch as original (non-elevated) user
; ============================================================
Function LaunchAsUser
  ; Use Explorer to launch so the app runs as the normal user, not admin
  Exec '"$WINDIR\\explorer.exe" "$INSTDIR\\${{APP_EXE}}"'
FunctionEnd

; ============================================================
;  Install Section
; ============================================================
Section "Install"
  SetOutPath "$INSTDIR"

  ; --- Clean up previous same-directory install ---
  ; If an old uninstaller exists at this path, run it silently first.
  ; This removes orphaned files from prior versions before we extract.
  ; (Different-directory cleanup is handled in customInstall.)
  IfFileExists "$INSTDIR\\uninstall.exe" 0 skipSameDirCleanup
    DetailPrint "Removing previous installation..."
    ; Old uninstallers can erase the Qt settings key even with /S, so this
    ; goes through the guard rather than a bare ExecWait. It runs BEFORE the
    ; replacement files are extracted, which is why the guard does not abort
    ; on the old uninstaller's exit code: see upgrade_settings.nsh.
    Push '"$INSTDIR\\uninstall.exe" /S _?=$INSTDIR'
    Call RunPreviousUninstaller
    ; No Sleep here. It covered the window between NSIS's self-copy launcher
    ; returning and the real uninstaller finishing, and _?= plus the ExecWait
    ; inside the guard removed that window; the Delete below is best-effort
    ; anyway, since WriteUninstaller overwrites the file a few lines later.
    ; Delete the old uninstaller itself (_? flag keeps it from self-deleting)
    Delete "$INSTDIR\\uninstall.exe"
  skipSameDirCleanup:

  ; Install all files from PyInstaller dist
{files_block}

  ; Write uninstaller
  WriteUninstaller "$INSTDIR\\uninstall.exe"

  ; --- Research-participation invite seed ---
  ; Read once, on this machine's next launch, by
  ; TelemetryClient.apply_install_invite() in src/telemetry.py. Written
  ; ONLY when the page actually ran and set $StudyInvite (never on a
  ; silent auto-update install, see StudyInvitePage above).
  ;
  ; The key is "alpha-osk-setup", deliberately NOT "alpha-osk": registry
  ; keys are case-insensitive, and "alpha-osk" is the Qt settings
  ; organisation key (see keyboard_app.py's setOrganizationName). CLAUDE.md
  ; documents a shipped bug where the uninstaller deleted a key spelled
  ; from ${{APP_NAME}} and it resolved to that same organisation key,
  ; wiping every user setting on every upgrade. A seed key that collided
  ; with it here would be one rename away from repeating that.
  ${{If}} $StudyInvite != ""
    WriteRegStr HKLM "Software\\alpha-osk-setup" "Invite" "$StudyInvite"
  ${{EndIf}}

  ; Run custom install macros (old version cleanup). Before the Add/Remove
  ; Programs entry below is written: customInstall reads the previous
  ; install's entry, and writing ours first replaced it with $INSTDIR, so
  ; the different-directory branch could never fire.
  !insertmacro customInstall

  ; Write registry keys for Add/Remove Programs.
  ;
  ; HKLM, not HKCU: this is an elevated, machine-wide install into Program
  ; Files, and the hive has to match the privilege that wrote it. Releases
  ; up to 1.4.1 wrote HKCU, which any process running as the user can
  ; write, and customInstall read that entry back as trusted. See
  ; removePreviousInstallAt in installer.nsh.
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${{APP_GUID}}" "DisplayName" "${{APP_NAME}}"
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${{APP_GUID}}" "DisplayVersion" "${{APP_VERSION}}"
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${{APP_GUID}}" "Publisher" "${{APP_PUBLISHER}}"
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${{APP_GUID}}" "URLInfoAbout" "${{APP_URL}}"
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${{APP_GUID}}" "UninstallString" "$INSTDIR\\uninstall.exe"
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${{APP_GUID}}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${{APP_GUID}}" "DisplayIcon" "$INSTDIR\\${{APP_EXE}}"

  ; Calculate installed size
  ${{GetSize}} "$INSTDIR" "/S=0K" $0 $1 $2
  IntFmt $0 "0x%08X" $0
  WriteRegDWORD HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${{APP_GUID}}" "EstimatedSize" "$0"


  ; Create shortcuts — use All Users context so they appear for everyone
  ; and resolve correctly under admin elevation
  SetShellVarContext all

  ${{If}} $CreateStartMenuShortcut == ${{BST_CHECKED}}
    CreateDirectory "$SMPROGRAMS\\Alpha-OSK"
    CreateShortCut "$SMPROGRAMS\\Alpha-OSK\\Alpha-OSK.lnk" "$INSTDIR\\${{APP_EXE}}" "" "$INSTDIR\\${{APP_EXE}}" 0
    CreateShortCut "$SMPROGRAMS\\Alpha-OSK\\Uninstall Alpha-OSK.lnk" "$INSTDIR\\uninstall.exe"
  ${{EndIf}}

  ${{If}} $CreateDesktopShortcut == ${{BST_CHECKED}}
    CreateShortCut "$DESKTOP\\Alpha-OSK.lnk" "$INSTDIR\\${{APP_EXE}}" "" "$INSTDIR\\${{APP_EXE}}" 0
  ${{EndIf}}

  ; Stamp the taskbar identity (${{APP_AUMI}}) on this install's app
  ; shortcuts.  Unconditional rather than inside the ${{If}} blocks
  ; above: the function no-ops on a missing file, and a silent update
  ; that ever stops recreating shortcuts must still stamp the ones a
  ; previous install left behind (installs before 1.5.1 created them
  ; unstamped).  The uninstall shortcut is deliberately not stamped:
  ; grouping the uninstaller with the running keyboard would be wrong.
  Push "$SMPROGRAMS\\Alpha-OSK\\Alpha-OSK.lnk"
  Call StampShortcutAppId
  Push "$DESKTOP\\Alpha-OSK.lnk"
  Call StampShortcutAppId
SectionEnd

; ============================================================
;  Uninstall Section
; ============================================================
Section "Uninstall"
  ; Run custom uninstall macros
  !insertmacro customUnInstall

  ; Clean up shortcuts (All Users context to match install)
  SetShellVarContext all
  Delete "$DESKTOP\\Alpha-OSK.lnk"
  Delete "$SMPROGRAMS\\Alpha-OSK\\Alpha-OSK.lnk"
  Delete "$SMPROGRAMS\\Alpha-OSK\\Uninstall Alpha-OSK.lnk"
  RMDir "$SMPROGRAMS\\Alpha-OSK"

  ; Remove files
{uninstall_files}
  Delete "$INSTDIR\\uninstall.exe"

  ; Remove install directory
  RMDir /r "$INSTDIR"

  ; Remove registry keys
  ;
  ; The Add/Remove Programs entry only.  The user's SETTINGS key
  ; (HKCU\\Software\\${{APP_ORG}}, written by Qt) is deliberately NOT
  ; deleted here -- see the customUnInstall macro in installer.nsh, which
  ; removes it only on an interactive uninstall the user answered yes to.
  ; Deleting it from this section wiped every setting on every upgrade,
  ; because the Install section above runs the old uninstaller silently
  ; before extracting.
  ; Both hives: this build writes HKLM, releases up to 1.4.1 wrote HKCU.
  DeleteRegKey HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${{APP_GUID}}"
  DeleteRegKey HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${{APP_GUID}}"
SectionEnd
"""


def sign_installer(installer_path: Path, signtool_path: str) -> bool:
    """Sign the final NSIS installer .exe."""
    header("Signing Installer")

    sys.path.insert(0, str(SCRIPT_DIR))
    from sign import sign_file

    try:
        sign_file(str(installer_path), signtool_path)
        success(f"Installer signed: {installer_path.name}")
        return True
    except RuntimeError as e:
        error(f"Failed to sign installer: {e}")
        return False


def verify_installer_version() -> bool:
    """Check the installer embeds the version the auto-updater expects.

    ``src/updater.py::_verify_signature`` reads the downloaded
    installer's own embedded ``FileVersion`` and refuses to run it unless
    the first three components match the release it asked for.  An
    installer built without a version resource reports an empty string
    and is rejected exactly like a forged one, which does not fail here
    at build time or there at download time in any visible way: the
    update simply never installs, for every user, with one line in a log
    file to say why.  So it is checked here, on the artefact, rather than
    trusted to the NSIS script having been right.

    Read through PowerShell deliberately, because that is how the
    updater reads it.  A check that agrees with the code it guards only
    by construction is a check that can drift away from it.
    """
    step("Checking embedded installer version...")
    from src.__version__ import __version__ as version

    installer = RELEASE_DIR / f"Alpha-OSK-Setup-{version}.exe"
    if not installer.exists():
        warning(f"Installer not found, skipping version check: {installer.name}")
        return True

    escaped = str(installer).replace("'", "''")
    try:
        # CREATE_NO_WINDOW: powershell is console-mode + we suppress its
        # output via capture_output, so without this flag a build started
        # from a GUI shell pops an empty console.
        result = subprocess.run(
            [
                "powershell", "-NoProfile", "-NonInteractive", "-Command",
                f"(Get-Item -LiteralPath '{escaped}').VersionInfo.FileVersion",
            ],
            capture_output=True, text=True, timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        error(f"Could not read embedded version: {exc}")
        return False

    embedded = result.stdout.strip()
    if embedded.split(".")[:3] != version.split(".")[:3]:
        error(
            f"Installer embeds FileVersion {embedded!r}, expected {version!r}. "
            "The auto-updater will refuse this installer."
        )
        return False

    success(f"Installer embeds FileVersion {embedded}")
    return True


def verify_exe_requests_uiaccess() -> bool:
    """Check the built exe's embedded manifest asks Windows for UIAccess.

    Releases 1.2.0 through 1.5.0 shipped ``uiAccess="false"``: PyInstaller
    6 rewrites ``requestedExecutionLevel`` from ``EXE(uac_uiaccess=...)``
    and ignores the attribute in ``alpha-osk.exe.manifest``, so the file
    said one thing and the exe another.  Nothing fails visibly when that
    happens: the keyboard runs, it just cannot type into an elevated
    window, and the only symptom is a user finding out.  So it is read
    back off the artefact here, the way the loader reads it, rather than
    trusted to the spec having been right.
    """
    step("Checking the exe's manifest requests UIAccess...")
    main_exe = DIST_DIR / "alpha-osk.exe"
    if not main_exe.exists():
        error(f"Main exe not found, cannot check UIAccess: {main_exe}")
        return False

    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    from manifest_check import read_embedded_manifest, requested_execution_level

    # ElementTree's ParseError is a SyntaxError, not an OSError.
    try:
        manifest = read_embedded_manifest(main_exe)
        level = (requested_execution_level(manifest) if manifest else None) or {}
    except (OSError, SyntaxError) as exc:
        error(f"Could not read the exe's embedded manifest: {exc}")
        return False

    ui_access = level.get("uiAccess")
    if ui_access != "true":
        error(
            f"{main_exe.name} requests uiAccess={ui_access!r}, expected 'true'. "
            "Windows will start it without UIAccess, so it cannot type into "
            "elevated windows.  PyInstaller sets this from EXE(uac_uiaccess=...), "
            "not from the manifest file: check alpha-osk.spec passes uac_uiaccess=True."
        )
        return False

    success(f"{main_exe.name} requests uiAccess='true' (level={level.get('level')!r})")
    return True


def verify_helper_does_not_request_uiaccess() -> bool:
    """Check the update helper's embedded manifest does NOT ask for UIAccess.

    The inverse of :func:`verify_exe_requests_uiaccess`, for the same
    reason: PyInstaller writes ``requestedExecutionLevel`` from
    ``EXE(uac_uiaccess=...)``, so what the helper's spec entry says is what
    ships.  The helper has to be a plain exe because the updater runs it
    from ``%TEMP%``, and Windows refuses to start a UIAccess image from
    outside a secure location (WinError 740), which is how the update screen
    stopped appearing in 1.6.0.  A helper that regressed to UIAccess would
    look fine in a build and fail only on a user's machine, mid-update.
    """
    step("Checking the update helper's manifest does not request UIAccess...")
    helper_exe = DIST_DIR / HELPER_EXE_NAME
    if not helper_exe.exists():
        error(f"Update helper not found, cannot check its manifest: {helper_exe}")
        return False

    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    from manifest_check import read_embedded_manifest, requested_execution_level

    try:
        manifest = read_embedded_manifest(helper_exe)
        level = (requested_execution_level(manifest) if manifest else None) or {}
    except (OSError, SyntaxError) as exc:
        error(f"Could not read the update helper's embedded manifest: {exc}")
        return False

    ui_access = level.get("uiAccess")
    if ui_access != "false":
        error(
            f"{helper_exe.name} requests uiAccess={ui_access!r}, expected 'false'. "
            "Windows would refuse to start it from %TEMP% (WinError 740), so the "
            "update screen would never appear.  Check alpha-osk.spec passes "
            "uac_uiaccess=False to the helper's EXE()."
        )
        return False

    success(f"{helper_exe.name} requests uiAccess='false' (level={level.get('level')!r})")
    return True


def verify_helper_stage_runs(dist_dir: Path = DIST_DIR) -> bool:
    """Stage the update helper the way the updater does, and run the staged copy.

    The updater copies only the files listed in ``_internal/relauncher-files.txt``
    (written by ``alpha-osk.spec`` from the helper's own analysis) into
    ``%TEMP%`` and runs the helper from there.  A list that left something out
    would build fine and fail on a user's machine in the middle of an update,
    with no update screen, which is the failure the helper exists to prevent.
    So the same staging code runs here against ``dist_dir`` and the staged exe
    is started with ``--self-test`` on a hidden desktop: it forces Qt's ``offscreen`` platform (no
    window can appear), paints the real widget, loads the two plugins a real
    run needs and reports through a file.  The environment is scrubbed down to
    the system directory so a DLL found on this machine's PATH cannot make an
    incomplete stage pass.

    The build fails when there is no usable list too: shipping without one
    would quietly put every update back on the slow whole-bundle copy.
    """
    step("Staging the update helper and running the staged copy...")
    import tempfile

    helper_exe = dist_dir / HELPER_EXE_NAME
    if not helper_exe.exists():
        error(f"Update helper not found, cannot stage it: {helper_exe}")
        return False

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from src import update_stage

    with tempfile.TemporaryDirectory(prefix="alpha-osk-helper-selftest-") as tmp:
        bundle = Path(tmp) / "bundle"
        try:
            mode = update_stage.stage_bundle(
                dist_dir, bundle, helper_exe=HELPER_EXE_NAME, main_exe="alpha-osk.exe"
            )
        except OSError as exc:
            error(f"Could not stage the update helper: {exc}")
            return False
        if mode != update_stage.SUBSET:
            error(
                f"No usable {update_stage.MANIFEST_RELPATH} in {dist_dir}: every update would "
                "stage the whole bundle.  Check alpha-osk.spec writes the helper's file list."
            )
            return False
        staged_mb = sum(f.stat().st_size for f in bundle.rglob("*") if f.is_file()) / 1e6
        report = Path(tmp) / "report.txt"
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        env = {
            "SystemRoot": system_root,
            "windir": system_root,
            "PATH": str(Path(system_root) / "System32"),
            "TEMP": tmp,
            "TMP": tmp,
            "QT_QPA_PLATFORM": "offscreen",
        }
        if str(SCRIPT_DIR) not in sys.path:
            sys.path.insert(0, str(SCRIPT_DIR))
        from hidden_desktop import run_on_hidden_desktop

        # On a desktop of its own, never the user's: a stage that cannot start
        # makes PyInstaller's bootloader raise a modal MessageBox, which
        # offscreen Qt does nothing about.  See hidden_desktop.py.
        try:
            code = run_on_hidden_desktop(
                [str(bundle / HELPER_EXE_NAME), "--self-test", str(report)],
                env=env,
                cwd=tmp,
                timeout_s=120,
            )
        except OSError as exc:
            error(f"The staged update helper could not be run: {exc}")
            return False
        said = report.read_text(encoding="utf-8") if report.exists() else "(no report written)"
        if code is None:
            error(
                "The staged update helper did not finish within 120 s and was stopped "
                f"({said}).  The file list in alpha-osk.spec left out something it needs."
            )
            return False
        if code != 0 or said != "ok":
            error(
                f"The staged update helper failed its self-test (exit {code}): "
                f"{said}.  The file list in alpha-osk.spec left out something it needs."
            )
            return False
    success(f"The update helper starts from its {staged_mb:.0f} MB stage")
    return True


def verify_license_files(dist_dir: Path = DIST_DIR) -> bool:
    """Check the built tree carries the licence, notices and privacy policy.

    NSIS installs the dist tree, and an automatic update never shows the
    licence page, so these files are a user's only copy.
    """
    step("Checking the licence files are in the build...")
    folder = dist_dir / "_internal" / "licenses"
    missing = [name for name in LICENSE_FILES if not (folder / name).is_file()]
    if missing:
        error(
            f"Missing from {folder}: {', '.join(missing)}.  "
            "Check the datas list in alpha-osk.spec."
        )
        return False
    success(f"Licence files present in {folder}")
    return True


def verify_license_page(generator: ModuleType | None = None) -> bool:
    """Check LICENSE.rtf exists and matches its generator, before packaging.

    ``_generate_nsi_script`` skips the licence page when the file is missing,
    so without this a release could ship an installer that asks nothing.
    """
    step("Checking the installer's licence page...")
    if generator is None:
        path = PROJECT_ROOT / "scripts" / "gen_license_rtf.py"
        spec = importlib.util.spec_from_file_location("alpha_osk_gen_license_rtf", path)
        assert spec is not None and spec.loader is not None
        generator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(generator)
    try:
        stale = generator.main(["--check"])
    except (OSError, ValueError) as exc:
        error(f"Could not check LICENSE.rtf: {exc}")
        return False
    if stale:
        error("LICENSE.rtf is missing or stale.  Run: python scripts/gen_license_rtf.py")
        return False
    success("LICENSE.rtf matches LICENSE")
    return True


def verify_build(signtool_path: str) -> bool:
    """Verify signatures on the main exe and installer, the installer's
    embedded version, and that the exe's manifest requests UIAccess."""
    header("Verifying Signatures")

    sys.path.insert(0, str(SCRIPT_DIR))
    from sign import verify_file

    all_ok = verify_installer_version()
    if not verify_exe_requests_uiaccess():
        all_ok = False
    if not verify_helper_does_not_request_uiaccess():
        all_ok = False
    if not verify_license_files():
        all_ok = False

    # Verify main exe and the update helper
    for exe_name in ("alpha-osk.exe", HELPER_EXE_NAME):
        exe_path = DIST_DIR / exe_name
        if exe_path.exists():
            if not verify_file(str(exe_path), signtool_path):
                all_ok = False
        else:
            warning(f"Exe not found: {exe_path}")

    # Verify installer(s)
    if RELEASE_DIR.exists():
        for installer in RELEASE_DIR.glob("*.exe"):
            if not verify_file(str(installer), signtool_path):
                all_ok = False

    if all_ok:
        success("All signatures verified")
    else:
        error("Some signatures failed verification")

    return all_ok


# ---------------------------------------------------------------------------
#  Main pipeline
# ---------------------------------------------------------------------------

def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Alpha-OSK Windows Build Pipeline"
    )
    parser.add_argument(
        "--no-sign", action="store_true",
        help="Skip code signing (dev builds without eToken)",
    )
    parser.add_argument(
        "--skip-build", action="store_true",
        help="Skip PyInstaller build (re-package/re-sign existing dist)",
    )
    parser.add_argument(
        "--verify-only", action="store_true",
        help="Only verify existing signatures",
    )
    parser.add_argument(
        "--no-installer", action="store_true",
        help="Skip NSIS installer (produce portable build only)",
    )
    args = parser.parse_args()

    header("Alpha-OSK Windows Build")
    info(f"Project root: {PROJECT_ROOT}")
    info(f"Build output: {DIST_DIR}")
    info(f"Release output: {RELEASE_DIR}")

    # --- Prerequisites ---
    header("Checking Prerequisites")

    if not check_python():
        return 1

    if not args.verify_only and not args.skip_build:
        if not check_pyinstaller():
            return 1

    makensis = None
    if not args.no_installer and not args.verify_only:
        makensis = check_nsis()

    signtool = None
    can_sign = False
    if not args.no_sign:
        signtool = check_signtool()
        if signtool:
            can_sign = check_certificate()
            if not can_sign:
                warning("Signing will be skipped (no certificate found)")
        else:
            warning("Signing will be skipped (no signtool)")

    # --- Verify only mode ---
    if args.verify_only:
        if not signtool:
            error("Cannot verify without signtool")
            return 1
        ok = verify_build(signtool)
        return 0 if ok else 1

    # Before the long build: a missing or stale LICENSE.rtf stops it here.
    if not args.no_installer and not args.verify_only:
        if not verify_license_page():
            return 1

    # --- Build ---
    if not args.skip_build:
        if not build_pyinstaller():
            return 1
    else:
        info("Skipping PyInstaller build (--skip-build)")
        if not DIST_DIR.exists():
            error(f"Dist directory not found: {DIST_DIR}")
            return 1

    # --- UIAccess ---
    # Checked here, before anything is signed or packaged, as well as in
    # verify_build: an exe that does not request UIAccess is not fit to
    # ship whether or not it is signed, and verify_build's result is not
    # what decides this script's exit code.
    if not verify_exe_requests_uiaccess():
        return 1
    # The helper is the opposite case and fails the build the same way.
    if not verify_helper_does_not_request_uiaccess():
        return 1
    # And the staged copy of it has to start, or an update has no screen.
    if not verify_helper_stage_runs():
        return 1
    if not verify_license_files():
        return 1

    # --- Capture dependency lockfile + SBOM ---
    # Both run even on --skip-build because they reflect the current
    # build venv state, and bumping the version (which is what
    # --skip-build is for) should still update their filenames.
    # Lockfile = pip freeze (human/pip-friendly).
    # SBOM     = CycloneDX 1.6 (machine/scanner-friendly).
    # See docs/build/WINDOWS.md "Dependency Lockfile & SBOM" for the
    # rationale on shipping both.
    lockfile_path = freeze_lockfile()
    if lockfile_path is None:
        warning("Lockfile generation failed -- continuing without it")

    sbom_path = emit_sbom()
    if sbom_path is None:
        warning("SBOM generation failed -- continuing without it")

    # --- Sign build output ---
    if can_sign and signtool:
        if not sign_build(signtool):
            return 1
    elif not args.no_sign:
        warning("Skipping signing (no certificate or signtool)")

    # --- Build NSIS installer ---
    installer_path = None
    if makensis and not args.no_installer:
        installer_path = build_nsis_installer(makensis)
        if not installer_path:
            warning("Installer build failed, but portable build is available")
    else:
        if not args.no_installer:
            info("Skipping installer (NSIS not available)")

    # --- Sign installer ---
    if installer_path and can_sign and signtool:
        sign_installer(installer_path, signtool)

    # --- Verify ---
    if can_sign and signtool:
        verify_build(signtool)

    # --- Summary ---
    header("Build Complete")

    portable = DIST_DIR / "alpha-osk.exe"
    if portable.exists():
        size = portable.stat().st_size / 1024 / 1024
        success(f"Portable: {portable} ({size:.1f} MB)")

    if installer_path and installer_path.exists():
        size = installer_path.stat().st_size / 1024 / 1024
        success(f"Installer: {installer_path} ({size:.1f} MB)")

    if lockfile_path and lockfile_path.exists():
        success(f"Lockfile: {lockfile_path}")

    if sbom_path and sbom_path.exists():
        success(f"SBOM:     {sbom_path}")

    if can_sign:
        success("All outputs are EV code-signed")
    else:
        warning("Outputs are UNSIGNED (dev build)")

    print()
    info("Next steps:")
    if not can_sign:
        info("  • Plug in eToken and re-run without --no-sign for a signed release")
    if installer_path:
        info(f"  • Test installer: {installer_path}")
    info(f"  • Test portable: {portable}")
    info("  • After installing to Program Files, verify UIAccess works")
    info("    (type into an elevated Command Prompt)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
