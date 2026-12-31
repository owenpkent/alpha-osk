"""
Auto-updater for Alpha-OSK.

Checks the GitHub Releases API for a newer signed installer, downloads
it, **verifies that its Authenticode signature is ours** (the pinned EV
certificate, or a renewal of it), and launches it silently.

Threat model & defences
-----------------------
The updater is the highest-value MITM target in the app - a successful
attacker gets to ship arbitrary signed code on the user's behalf.  The
defences below are layered so any single layer can fail without
unlocking code execution.

================  ===================  =================================
Threat            Layer that catches   Notes
================  ===================  =================================
TLS strip / MITM  ``urllib`` + scheme  ``urlopen`` validates certs by
                  whitelist            default; we additionally reject
                                       any non-``https`` URL up front.
DNS hijack to     Authenticode pin     Even with a valid TLS cert for
attacker host                          a spoofed host, the served exe
                                       cannot be signed by our key.
Compromised       Authenticode pin     ``_verify_signature`` rejects
GitHub asset                           anything not signed by SHA1
                                       ``fc22b522...`` or by a later EV
                                       certificate issued to the same
                                       registered company (see
                                       ``signer_identity.py``).
Signed-asset      Embedded-version     ``_verify_signature`` also
rollback          pin                  requires the exe's own
                                       ``FileVersion`` to match the
                                       release tag we asked for, so a
                                       genuinely-signed OLDER installer
                                       can't be re-served under a
                                       NEWER version's filename.
Asset URL         Host whitelist       Only ``github.com``,
redirection                            ``objects.githubusercontent.com``,
                                       and ``release-assets.githubusercontent.com``
                                       (the historical and current
                                       release-asset CDNs) are
                                       accepted.
Disk-fill         Bounded download     ``_MAX_DOWNLOAD_BYTES`` aborts
                                       runaway downloads.
Downgrade attack  Strict semver        Older or equal versions are
                                       silently rejected.
Tag confusion    Published releases   We never trust an arbitrary
                  only                 tag - only the repository's
                                       "latest" pointer and its
                                       published, non-prerelease
                                       releases, each vetted the same
                                       way.
TOCTOU on        Private temp dir      Downloaded to a per-user temp
download          + a held handle      dir, then held open denying
                                       writes and deletes from before
                                       the signature check until after
                                       the launch, so the bytes we
                                       verified are the bytes that run.
Release-notes    Sanitisation          ``_sanitize_notes`` strips
injection                              control chars + caps length
                                       before reaching QML.
================  ===================  =================================

Anything that isn't covered above (e.g. private-key compromise of the
EV cert itself) is out of scope for client-side defences and would
require a build-pipeline / cert-rotation response.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import ctypes
import hashlib
import http.client
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple
from urllib.parse import urlparse

from . import update_signals, update_stage
from .__version__ import __version__ as CURRENT_VERSION
from .platform import powershell_env, powershell_path
from .signer_identity import is_company_ev_certificate

_logger = logging.getLogger("Updater")

# --- Pinned identity --------------------------------------------------------
#
# Anything you change here weakens or relocates the trust anchor.  Treat
# these constants the same way you'd treat a TLS pin.
GITHUB_API_URL = "https://api.github.com/repos/owenpkent/alpha-osk-releases/releases/latest"
# The newest releases, newest first.  Read as well as "latest", and the
# higher version of the two wins, because "latest" is parked for good on
# 2.0.1: builds through 2.0.0 read "latest" alone and trust only the 2026
# certificate, so it has to keep pointing at the last release signed with
# it, and every later release is published with ``--latest=false``.  Those
# are found here.  If this request fails the check is what it always was.
GITHUB_RELEASES_URL = (
    "https://api.github.com/repos/owenpkent/alpha-osk-releases/releases?per_page=10"
)
# The repo above hosts only release binaries.  The application source
# lives in a separate public repo (``owenpkent/alpha-osk``).  The split
# was originally a private/public boundary (source private until
# 2026-05-16) and is now preserved because every shipped client is
# hard-pinned to the releases-repo URL; moving release artefacts to a
# different URL would orphan all existing installs until the user
# manually upgraded.
#
# The releases repo moved from the ``okstudio1`` org to ``owenpkent`` on
# 2026-08-17, and every build up to and including 1.2.2 is pinned to the
# old URL.  Those installs keep updating **only** because GitHub answers
# a transferred repo's old REST path with a 301 to
# ``api.github.com/repositories/<id>/...``, which ``urlopen`` follows
# transparently.  Two consequences, both load-bearing: a repo named
# ``alpha-osk-releases`` must never be created under ``okstudio1`` again
# (reclaiming the name kills the redirect and strands those installs),
# and the download-URL check below stays host-scoped rather than
# path-scoped, because assets served through the redirect carry the new
# owner in their path.
# SHA1 thumbprint of the OK Studio Inc. EV code-signing certificate.
# Lowercase, no spaces.  Matches what ``signtool sign /sha1`` uses and
# what ``Get-AuthenticodeSignature .Thumbprint`` returns (we normalise
# both sides to lowercase for the compare).
#
# This certificate expires on 2026-12-31.  A renewal has another thumbprint,
# so a signature that does not match this one is accepted only if it passes
# _is_renewed_certificate.  Builds up to 2.0.0 know the thumbprint alone and
# can never install a release signed with a renewed certificate.
#
# DO NOT put a renewed certificate's thumbprint here.  This names the 2026
# certificate and stays that way; every later certificate goes through
# _is_renewed_certificate, in this build and in the one before it alike.
# Re-pinning would judge the same certificate by two rules (the exact CN
# below here, the company registration in older builds), and a renewal the
# CA spelled "OK STUDIO INC" would pass the release check from the previous
# build and then be refused by every copy of the new one.  The thumbprint
# to *sign* with lives in build/windows/sign.py.
EV_CERT_SHA1_THUMBPRINT = "fc22b5221318f3f3f6b3eb2d969d7f99091557bf"
EXPECTED_SIGNER_CN = "OK Studio Inc."

# Hosts we accept download URLs from.  GitHub itself plus the two
# canonical CDN hostnames it redirects release-asset downloads to.
# Any other host is treated as an attacker-controlled redirect.
#
# GitHub's release-asset CDN has migrated over the years -
# ``objects.githubusercontent.com`` was the historical name and still
# appears in older URLs; ``release-assets.githubusercontent.com`` is
# the current production hostname (signed Azure-blob proxy).  We pin
# the specific hostnames rather than allow ``*.githubusercontent.com``
# so an attacker who finds a way to publish content under the wider
# umbrella can't redirect us there.
_ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)

# --- Bounds & timeouts ------------------------------------------------------
_HTTP_TIMEOUT_SECONDS = 15
_MAX_API_RESPONSE_BYTES = 1 * 1024 * 1024  # 1 MB JSON cap
# Ten releases, each with a body GitHub caps at 125 000 characters.
_MAX_LIST_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_DOWNLOAD_BYTES = 500 * 1024 * 1024  # 500 MB installer cap
_MAX_NOTES_LENGTH = 4000
_USER_AGENT = f"alpha-osk-updater/{CURRENT_VERSION}"


@dataclass(frozen=True)
class UpdateInfo:
    """A vetted release record returned by :func:`check_for_update`."""

    version: str
    download_url: str
    asset_name: str
    notes: str


# ---------------------------------------------------------------------------
#  Version comparison
# ---------------------------------------------------------------------------

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def _parse_version(tag: str) -> Optional[Tuple[int, int, int]]:
    """Parse a ``v1.2.3`` / ``1.2.3`` tag into a comparable tuple.

    Returns ``None`` for anything that isn't a clean MAJOR.MINOR.PATCH
    triple - we deliberately refuse pre-release or git-describe style
    tags so an attacker can't ship ``1.0.2-evil`` and have it compare
    as "newer" by string ordering.
    """
    cleaned = tag.strip().lstrip("vV")
    m = _VERSION_RE.match(cleaned)
    if m is None:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def is_newer(candidate: str, baseline: str) -> bool:
    """Return True iff ``candidate`` is a strictly higher semver than
    ``baseline``.  Either malformed → False (refuses to update).

    This is the gate that prevents downgrade attacks.  Naive string
    comparison would treat "1.0.10" as older than "1.0.2".
    """
    a = _parse_version(candidate)
    b = _parse_version(baseline)
    if a is None or b is None:
        return False
    return a > b


# ---------------------------------------------------------------------------
#  URL validation
# ---------------------------------------------------------------------------


def _is_safe_download_url(url: str) -> bool:
    """Reject URLs that aren't HTTPS to a host we trust."""
    try:
        p = urlparse(url)
    except Exception:
        return False
    if p.scheme != "https":
        return False
    if not p.hostname:
        return False
    return p.hostname.lower() in _ALLOWED_DOWNLOAD_HOSTS


# ---------------------------------------------------------------------------
#  Release-notes sanitisation
# ---------------------------------------------------------------------------

# Strip C0 controls except newline / tab; cap length.  QML's Text
# component renders raw markdown safely (no script execution), but
# uncontrolled length or weird control chars can still wreck the layout.
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _sanitize_notes(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = _CONTROL_CHARS_RE.sub("", raw)
    if len(cleaned) > _MAX_NOTES_LENGTH:
        cleaned = cleaned[:_MAX_NOTES_LENGTH] + "…"
    return cleaned


# ---------------------------------------------------------------------------
#  Check
# ---------------------------------------------------------------------------


def _fetch_json(url: str, timeout: float, max_bytes: int) -> object:
    """GET *url* from the Releases API and parse it, or return None."""
    try:
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": _USER_AGENT,
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes + 1)
        if len(raw) > max_bytes:
            _logger.warning("API response exceeds %d bytes; ignoring it", max_bytes)
            return None
        return json.loads(raw)
    # HTTPException: a body cut off mid-read (IncompleteRead) is neither a
    # URLError nor an OSError, and escaping here would cost the other
    # request its answer.
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        ValueError,
        OSError,
    ) as e:
        _logger.info("Update check failed: %s", e)
        return None


def _upload_finished(asset: dict) -> bool:
    """False when the API says this file is not all there.

    A failed upload leaves an asset under the right name with state
    ``starter`` and no bytes, and one still in progress is ``open``.
    Taking either as the installer would download nothing, fail the
    signature check, and hide an older release that does install.

    Refused on what the record says, not on what it leaves out: GitHub
    sends both fields with every asset, and a build in the field cannot
    be repaired if a check here starts to depend on one that goes away.
    The website's download buttons apply the same rule
    (``isFinishedUpload`` in its ``scripts/alphaosk.js``).
    """
    state = asset.get("state")
    if state is not None and state != "uploaded":
        return False
    size = asset.get("size")
    if size is not None:
        if isinstance(size, bool) or not isinstance(size, (int, float)) or not size > 0:
            return False
    return True


def _vet_release(data: object, current_version: str) -> Optional[UpdateInfo]:
    """Turn one release record into an UpdateInfo, if it is a newer,
    published release that carries our installer, fully uploaded, under
    its exact name."""
    if not isinstance(data, dict):
        return None
    # "latest" is never a draft or a pre-release; a list entry can be.
    if data.get("draft") is True or data.get("prerelease") is True:
        return None
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not is_newer(tag, current_version):
        return None

    parsed = _parse_version(tag)
    if parsed is None:
        return None
    candidate_version = ".".join(str(x) for x in parsed)

    # Find the signed installer asset.  We deliberately match a strict
    # name pattern to avoid being fooled by a sneakily-named asset.
    expected_pattern = re.compile(rf"^Alpha-OSK-Setup-{re.escape(candidate_version)}\.exe$")
    assets = data.get("assets")
    for asset in assets if isinstance(assets, list) else []:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        url = asset.get("browser_download_url")
        if not isinstance(name, str) or not isinstance(url, str):
            continue
        if not expected_pattern.match(name):
            continue
        if not _is_safe_download_url(url):
            _logger.warning("Rejecting asset URL outside whitelist: %s", url)
            continue
        if not _upload_finished(asset):
            _logger.info("Skipping an installer asset whose upload did not finish")
            continue
        return UpdateInfo(
            version=candidate_version,
            download_url=url,
            asset_name=name,
            notes=_sanitize_notes(data.get("body", "")),
        )

    _logger.info("Newer release tagged but no matching signed installer asset")
    return None


def check_for_update(
    current_version: str = CURRENT_VERSION,
    *,
    api_url: str = GITHUB_API_URL,
    timeout: float = _HTTP_TIMEOUT_SECONDS,
) -> Optional[UpdateInfo]:
    """Hit the Releases API and return an UpdateInfo iff a newer
    properly-shaped release exists.  Returns None on any error - the
    updater path is best-effort and must never crash the app.

    Two requests: the repository's "latest" release, as every build has
    asked, and its newest releases (see ``GITHUB_RELEASES_URL`` for why).
    The highest version that passes vetting wins.  Either request may
    fail without costing the other's answer.
    """
    # Defensive - at runtime ``api_url`` is the constant above.  Tests
    # pass the constant explicitly; refusing anything else stops a
    # future careless override from pointing the updater at any other
    # endpoint, even within the same repo.  Exact equality is tighter
    # than a prefix match: it pins the path, not just the host+repo.
    if api_url != GITHUB_API_URL:
        _logger.error("Refusing non-pinned API URL: %s", api_url)
        return None

    records: list[object] = [_fetch_json(api_url, timeout, _MAX_API_RESPONSE_BYTES)]
    listed = _fetch_json(GITHUB_RELEASES_URL, timeout, _MAX_LIST_RESPONSE_BYTES)
    if isinstance(listed, list):
        records.extend(listed)

    best: Optional[UpdateInfo] = None
    for record in records:
        found = _vet_release(record, current_version)
        # is_newer is strict, so a tie keeps the "latest" record's answer.
        if found is not None and (best is None or is_newer(found.version, best.version)):
            best = found
    return best


# ---------------------------------------------------------------------------
#  Download + signature verification
# ---------------------------------------------------------------------------

# Progress callback receives (bytes_downloaded, total_bytes_or_None).
ProgressCb = Callable[[int, Optional[int]], None]

# Fires from the install worker thread immediately before the installer
# is launched (and ~1 s before the installer's taskkill arrives). The
# bridge uses this to flash a toast in the live OSK so the user knows
# why the keyboard is about to disappear. Receives the new version.
HandoffCb = Callable[[str], None]


def _download_with_cap(
    url: str,
    dest: Path,
    *,
    timeout: float,
    progress: Optional[ProgressCb],
) -> Optional[str]:
    """Stream the URL into ``dest`` with a hard byte cap.

    Returns the SHA-256 of the bytes actually written, or ``None`` if the
    download failed.  The caller re-checks that digest once the file is
    pinned, which is what closes the sliver between this function
    releasing its write handle and the pin being taken; see
    :func:`_pinned_for_execution` for the larger window either side of
    it.  Returning the digest rather than a bool is the whole point of
    the contract: only this function ever sees the bytes as they arrive.
    """
    if not _is_safe_download_url(url):
        _logger.error("Refusing download from disallowed URL: %s", url)
        return None

    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            # urlopen follows redirects; re-validate the *final* URL host.
            final_url = resp.geturl()
            if not _is_safe_download_url(final_url):
                _logger.error("Refusing post-redirect host: %s", final_url)
                return None

            length_hdr = resp.headers.get("Content-Length")
            total = int(length_hdr) if length_hdr and length_hdr.isdigit() else None
            if total is not None and total > _MAX_DOWNLOAD_BYTES:
                _logger.error(
                    "Refusing download - Content-Length %d > cap %d",
                    total,
                    _MAX_DOWNLOAD_BYTES,
                )
                return None

            written = 0
            chunk_size = 1 << 16  # 64 KB
            # Hashed as it streams rather than by re-reading afterwards:
            # a re-read is a second look at the file, and the gap between
            # the two looks is exactly the thing being closed.
            digest = hashlib.sha256()
            with open(dest, "wb") as fh:
                while True:
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > _MAX_DOWNLOAD_BYTES:
                        _logger.error(
                            "Aborting download - exceeded cap %d",
                            _MAX_DOWNLOAD_BYTES,
                        )
                        return None
                    digest.update(chunk)
                    fh.write(chunk)
                    if progress is not None:
                        progress(written, total)
        return digest.hexdigest()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        _logger.error("Download failed: %s", e)
        return None


def _ps_single_quote_escape(value: str) -> str:
    """Escape ``value`` for embedding inside a *single-quoted*
    PowerShell string literal.

    A single-quoted PowerShell string is literal except for an
    embedded apostrophe, which must be doubled (``'`` becomes ``''``).
    Without this, a path under a Windows username containing an
    apostrophe (``C:\\Users\\O'Brien\\...``; ``%TEMP%`` paths are
    exactly this shape) terminates the string early and PowerShell
    fails to parse. That fails closed (``_verify_signature`` returns
    False), so it isn't exploitable, but it silently and permanently
    disables auto-update for that user.

    This is a different escaping rule than ``platform/windows.py``'s
    ``_ps_escape``, which targets a *double*-quoted context (backtick,
    double-quote, dollar sign). Reusing that helper here would apply
    the wrong rules to a single-quoted string, so this module keeps
    its own copy rather than importing across that dependency
    direction.
    """
    return value.replace("'", "''")


def _file_version_matches(file_version: str, expected_version: str) -> bool:
    """Compare a Windows-embedded ``FileVersion`` against the semver we
    expect the installer to be.

    ``FileVersion`` is frequently four-part (``1.0.30.0``) while our
    release tags and ``info.version`` are three-part semver
    (``1.0.30``), so only the first three components are compared.
    Anything short of three numeric components on either side fails
    closed (returns False) rather than guessing.
    """
    fv_parts = file_version.strip().split(".")
    exp_parts = expected_version.strip().split(".")
    if len(fv_parts) < 3 or len(exp_parts) < 3:
        return False
    try:
        fv_head = tuple(int(p) for p in fv_parts[:3])
        exp_head = tuple(int(p) for p in exp_parts[:3])
    except ValueError:
        return False
    return fv_head == exp_head


def _is_renewed_certificate(subject_b64: str, policies_b64: str, machine_chain: str) -> bool:
    """True if the signer is a renewal of our certificate, not the pinned one.

    *machine_chain* says whether the certificate chains to a root trusted by
    the whole machine.  ``Status == Valid`` also accepts a root in the current
    user's own store, which any program that user runs can add to.  The
    thumbprint made that harmless; an identity does not, because whoever owns
    such a root can issue a certificate in any name.  Adding a machine root
    takes administrator rights.
    """
    if machine_chain != "True":
        return False
    try:
        subject = base64.b64decode(subject_b64, validate=True)
        policies = base64.b64decode(policies_b64, validate=True)
    except (binascii.Error, ValueError):
        return False
    return is_company_ev_certificate(subject, policies)


def _verify_signature(exe_path: Path, expected_version: str) -> bool:
    """Verify ``exe_path`` was signed by our EV cert AND embeds the
    version we asked to install.

    Uses PowerShell's ``Get-AuthenticodeSignature``, which is on every
    supported Windows version.  Status MUST be ``Valid``, the signer
    MUST be our pinned certificate or a renewal of it (see
    :func:`_is_renewed_certificate`), and the exe's own embedded
    ``FileVersion`` MUST match ``expected_version``.  Anything else, unsigned, hash-mismatched,
    untrusted root, wrong publisher, wrong embedded version, fails
    closed.

    The version check matters because the asset filename
    (``Alpha-OSK-Setup-{version}.exe``) is an asset *selector*, not a
    trust boundary: someone who can rename or re-upload a release
    asset (but cannot forge a signature, e.g. a compromised
    release-publish token) could otherwise re-attach an older,
    genuinely-signed installer under a newer version's name and
    silently roll every user back onto a build with known-fixed bugs.
    """
    if sys.platform != "win32":
        # No Authenticode outside Windows - refuse.  Linux/macOS aren't
        # the auto-update target anyway; release builds are Windows.
        _logger.error("Signature verification only supported on Windows")
        return False

    if not exe_path.is_file():
        _logger.error("Cannot verify missing file: %s", exe_path)
        return False

    # PowerShell expression - emit a single line:
    #     Status|Thumbprint|SubjectCN|FileVersion|Subject|Policies|MachineChain
    # Using ``|`` as separator since Windows Authenticode subjects
    # can contain commas but never pipes in our cert. The CN is asked
    # for by name (GetNameInfo), not cut out of the printed subject,
    # which quotes a CN that contains a comma. The last three fields
    # are only read for a renewed certificate, and are only collected
    # for one: the pinned certificate skips that block entirely, so
    # nothing in it (a chain build can go to the network for a missing
    # issuer) can slow down or fail an update signed with the pinned
    # certificate. Subject and Policies are base64 DER. The chain is
    # given the certificates inside the file, and ignores expiry
    # because Status already judged the timestamp. The path is
    # escaped for single-quoted-literal embedding (see
    # _ps_single_quote_escape) since %TEMP% paths embed the Windows
    # username, which can contain an apostrophe.
    escaped_path = _ps_single_quote_escape(str(exe_path))
    ps_script = (
        f"$ErrorActionPreference='Stop';"
        f"$s = Get-AuthenticodeSignature -FilePath '{escaped_path}';"
        f"$c = $s.SignerCertificate;"
        f"$cn = ''; $tp = '';"
        f"if ($c) {{"
        f"  $cn = $c.GetNameInfo('SimpleName', $false);"
        f"  $tp = $c.Thumbprint;"
        f"}}"
        f"$fv = (Get-Item -LiteralPath '{escaped_path}').VersionInfo.FileVersion;"
        f"$sub = ''; $pol = ''; $mach = 'False';"
        # -ne on strings ignores case, as the Python compare below does.
        f"if ($c -and $tp -ne '{EV_CERT_SHA1_THUMBPRINT}') {{ try {{"
        f"  $x = 'System.Security.Cryptography.X509Certificates';"
        f'  $certs = New-Object "$x.X509Certificate2Collection";'
        f"  $certs.Import('{escaped_path}');"
        f'  $chain = New-Object "$x.X509Chain" $true;'
        f"  $chain.ChainPolicy.RevocationMode = 'NoCheck';"
        f"  $chain.ChainPolicy.VerificationFlags = 'IgnoreNotTimeValid';"
        f"  $chain.ChainPolicy.ExtraStore.AddRange($certs);"
        f"  $mach = [string]$chain.Build($c);"
        f"  $sub = [Convert]::ToBase64String($c.SubjectName.RawData);"
        f"  $ext = $c.Extensions | Where-Object {{ $_.Oid.Value -eq '2.5.29.32' }};"
        f"  if ($ext) {{ $pol = [Convert]::ToBase64String($ext.RawData) }};"
        f"}} catch {{ $mach = 'False' }} }};"
        f'Write-Output ("{{0}}|{{1}}|{{2}}|{{3}}|{{4}}|{{5}}|{{6}}" -f '
        f"  $s.Status, $tp, $cn, $fv, $sub, $pol, $mach)"
    )

    try:
        result = subprocess.run(
            # Absolute path, never the bare name: CreateProcess searches
            # the CWD before System32, and this call *is* the signature
            # check.  See platform.powershell_path.
            [powershell_path(), "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=30,
            # Without PowerShell 7's module path, which breaks
            # Get-AuthenticodeSignature here.  See platform.powershell_env.
            env=powershell_env(),
            # Suppress the PowerShell console window. Without this,
            # auto-update sig verification briefly flashes (and on some
            # GUI-only hosts, leaves a stuck) cmd window the user has to
            # close manually.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
        _logger.error("PowerShell signature check failed: %s", e)
        return False

    if result.returncode != 0:
        _logger.error("PowerShell exited %d: %s", result.returncode, result.stderr)
        return False

    line = result.stdout.strip().splitlines()[-1] if result.stdout else ""
    parts = line.split("|")
    if len(parts) != 7:
        _logger.error("Unparseable signature output: %r", line)
        return False
    status, thumbprint, signer_cn, file_version, subject, policies, machine_chain = (
        part.strip() for part in parts
    )
    thumbprint = thumbprint.lower()

    if status != "Valid":
        _logger.error("Signature status is %r, not Valid", status)
        return False
    if thumbprint != EV_CERT_SHA1_THUMBPRINT.lower():
        if not _is_renewed_certificate(subject, policies, machine_chain):
            _logger.error(
                "Signer is neither the pinned certificate (%s) nor a renewal of it: "
                "thumbprint %s, CN %r, machine-trusted chain %s",
                EV_CERT_SHA1_THUMBPRINT,
                thumbprint,
                signer_cn,
                machine_chain,
            )
            return False
        _logger.info("Signed with a renewed certificate: %s", thumbprint)
    elif signer_cn != EXPECTED_SIGNER_CN:
        _logger.error(
            "Signer CN mismatch: got %r expected %r",
            signer_cn,
            EXPECTED_SIGNER_CN,
        )
        return False
    if not _file_version_matches(file_version, expected_version):
        _logger.error(
            "Embedded version mismatch: exe reports %r, expected %r",
            file_version,
            expected_version,
        )
        return False

    _logger.info("Signature verified: %s (CN=%s, version=%s)", thumbprint, signer_cn, file_version)
    return True


# ---------------------------------------------------------------------------
#  Install
# ---------------------------------------------------------------------------


_GENERIC_READ = 0x80000000
_FILE_SHARE_READ = 0x00000001
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def _open_denying_writes(path: Path) -> Optional[int]:
    """Open *path* for reading while denying every writer and deleter.

    ``FILE_SHARE_READ`` alone is the whole trick.  Other processes may
    still *read* the file, which is required (the signature check shells
    out to PowerShell, which opens it by path, and the image loader opens
    it again to execute it), but ``FILE_SHARE_WRITE`` and
    ``FILE_SHARE_DELETE`` are both withheld, so for as long as this
    handle lives nobody can overwrite the file, rename another file over
    it, or unlink it.

    Returns the raw handle, or ``None`` if it could not be opened.
    """
    if sys.platform != "win32":
        return None

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # Pin the signature: an undeclared restype is c_int, which truncates
    # a 64-bit handle and would make the close silently miss.
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    handle = kernel32.CreateFileW(
        str(path),
        _GENERIC_READ,
        _FILE_SHARE_READ,
        None,
        _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle == _INVALID_HANDLE_VALUE or handle is None:
        _logger.error(
            "Could not pin the installer for execution (error %d)",
            ctypes.get_last_error(),
        )
        return None
    return int(handle)


def _close_handle(handle: int) -> None:
    """Release a handle from :func:`_open_denying_writes`."""
    if sys.platform != "win32":
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle(ctypes.c_void_p(handle))


@contextlib.contextmanager
def _pinned_for_execution(path: Path) -> Iterator[bool]:
    """Hold *path* unswappable for the whole check-then-exec sequence.

    Signature verification and the elevated launch each open the
    installer by path, and between them sit a relauncher spawn and a
    callback that deliberately blocks for over a second so a toast can
    paint.  Without this, that gap is a TOCTOU window: a process running
    as the user can replace the verified installer with its own binary,
    and ``_launch_installer`` then hands it to ShellExecuteW with
    ``runas``, so it executes elevated under a UAC prompt the user is
    expecting.  The EV signature check, which is the one thing standing
    between a swapped payload and an elevated silent install, ran against
    bytes that are no longer there.

    Yields True when the file is pinned.  Off Windows it yields True
    without doing anything: the install path is ShellExecuteW-based and
    Windows-only, so there is nothing to defend there.
    """
    if sys.platform != "win32":
        yield True
        return

    handle = _open_denying_writes(path)
    if handle is None:
        # Fail closed.  We just wrote this file ourselves, so failing to
        # reopen it means something already has it locked or it is gone,
        # and neither is a state to hand to an elevated exec.
        yield False
        return
    try:
        yield True
    finally:
        _close_handle(handle)


def _file_digest(path: Path) -> Optional[str]:
    """SHA-256 of *path*, or ``None`` if it could not be read.

    Only meaningful once the file is pinned.  Reading by path is safe
    there precisely because the pin denies rename-over and delete, so the
    name cannot have come to mean a different file since; without the pin
    this would be one more racy look.
    """
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                digest.update(chunk)
    except OSError as e:
        _logger.error("Could not re-read the installer: %s", e)
        return None
    return digest.hexdigest()


def _make_private_tempdir() -> Path:
    """Create a tempdir only the current user can read/write."""
    d = Path(tempfile.mkdtemp(prefix="alpha-osk-update-"))
    # tempfile.mkdtemp already creates with mode 0o700 on POSIX; on
    # Windows the default ACL inherits from the user's TEMP dir, which
    # is per-user.  Belt-and-braces:
    try:
        os.chmod(d, 0o700)
    except OSError:
        # No-op on Windows (chmod has no NTFS effect there); the per-user
        # TEMP ACL already restricts access. POSIX mkdtemp also already
        # creates with 0o700, so this is belt-and-braces only.
        pass
    return d


def _default_install_dir() -> str:
    """Return the Program Files default install directory.

    Mirrors ``INSTALL_DIR`` in the generated NSIS script
    (``build/windows/build.py``): ``$PROGRAMFILES64\\Alpha-OSK``. Used
    only as a fallback when we can't resolve where the app is actually
    running from (a non-frozen dev or test invocation has no real
    install to preserve).

    Built with plain string concatenation rather than ``pathlib.Path``
    so the result is a deterministic backslash-joined Windows path no
    matter which OS this happens to run on (this function's tests run
    on both the Windows and Linux CI legs).
    """
    program_files = os.environ.get("ProgramW6432") or os.environ.get(
        "ProgramFiles", r"C:\Program Files"
    )
    return program_files.rstrip("\\/") + "\\Alpha-OSK"


def _install_target_dir() -> str:
    """Resolve the directory a silent update install should target.

    Prefers the directory containing the currently-running frozen
    executable, so a user who installed somewhere other than the
    Program Files default still gets updated in place instead of
    silently relocated. Falls back to the Program Files default when
    not running frozen (dev shells, tests): there is no real install
    to preserve in that case.
    """
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).parent)
    return _default_install_dir()


def _launch_installer(dest: Path) -> Tuple[bool, str]:
    """Spawn the signed installer with admin elevation.

    The NSIS installer needs admin to write to ``C:\\Program Files``.
    ``subprocess.Popen`` doesn't honour the manifest's
    ``RequestExecutionLevel admin``: Windows refuses with
    ``ERROR_ELEVATION_REQUIRED`` (WinError 740).  ``ShellExecuteW`` with
    the ``runas`` verb explicitly requests elevation, which surfaces
    the UAC consent prompt; if the user accepts, the installer
    launches elevated and ``/S`` runs it silently from there.

    ``/D=<dir>`` pins the install directory to a value we compute
    ourselves (``_install_target_dir``) rather than letting NSIS fall
    back to ``InstallDirRegKey`` (a user-writable HKCU value nothing in
    the build ever writes) or its compiled-in default. NSIS has two
    strict syntax rules for ``/D=``: it must be the LAST parameter on
    the command line, and the path must be UNQUOTED even when it
    contains spaces (quoting it would make NSIS treat the quote
    characters as part of the path). Do not reorder the parameters or
    add quotes around the directory.

    Returns ``(ok, error_msg)``.  Pulled out of ``download_and_install``
    so tests can monkey-patch a single seam without faking ctypes.
    """
    install_dir = _install_target_dir()

    if sys.platform == "win32":
        import ctypes

        SW_SHOWNORMAL = 1
        SE_ERR_ACCESSDENIED = 5  # User cancelled the UAC dialog.
        shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
        # NSIS silent-install switches: /S first, /D=<dir> LAST and
        # unquoted. See the docstring above; do not change this shape.
        params = f"/S /D={install_dir}"
        ret = shell32.ShellExecuteW(
            None,  # parent hwnd - not tied to a window
            "runas",  # verb: trigger UAC elevation
            str(dest),  # installer path
            params,  # silent flag + install dir (NSIS)
            None,  # working directory
            SW_SHOWNORMAL,
        )
        # ShellExecuteW returns >32 on success.
        if ret <= 32:
            if ret == SE_ERR_ACCESSDENIED:
                _logger.info("User declined UAC elevation prompt")
                return False, "Update cancelled at UAC prompt"
            _logger.error("ShellExecuteW failed with code %d", ret)
            return False, "Install launch failed (see log)"
        return True, ""

    # Non-Windows path - kept for tests/dev shells; production
    # release pipeline is Windows-only since Authenticode is.
    subprocess.Popen(
        [str(dest), "/S", f"/D={install_dir}"],
        close_fds=True,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
    )
    return True, ""


_RELAUNCHER_EXE_NAME = "alpha-osk-relauncher.exe"
_RELAUNCHER_STAGE_PREFIX = "alpha-osk-relauncher-"
_MAIN_EXE_NAME = "alpha-osk.exe"

# How long the installer's launch may wait for the helper's window to paint,
# and how often to look.  A cold start of the helper from a fresh stage is
# well under this; the ceiling only matters when something is wrong, and then
# the update goes ahead without the screen rather than not at all.
_HELPER_VISIBLE_WAIT_S = 3.0
_HELPER_VISIBLE_POLL_S = 0.05


def _purge_stale_relauncher_stages() -> None:
    """Best-effort removal of staging copies left by previous updates.

    Each spawn stages the helper's files under ``%TEMP%`` (see
    ``_spawn_relauncher`` for why), and a running helper cannot delete its
    own image, so every update leaves one stage behind.  Sweeping the
    previous ones at the next spawn bounds the litter at a single stage
    between updates.  The sweep leaves alone any stage whose helper may still
    be running (it holds a lock, and a young stage is never touched): see
    ``update_stage.purge_stale_stages``.
    """
    try:
        update_stage.purge_stale_stages(Path(tempfile.gettempdir()))
    except OSError:
        pass


def _stage_helper(target_exe: Path) -> Optional[Path]:
    """Stage the helper's files under %TEMP% and return the stage directory.

    None (logged, nothing left behind) when this install has no helper or the
    copy failed: the update goes ahead without an update screen and the
    installer's explorer fallback carries the relaunch.
    """
    if not (target_exe.parent / _RELAUNCHER_EXE_NAME).is_file():
        _logger.warning("This install has no %s; skipping the update screen", _RELAUNCHER_EXE_NAME)
        return None
    _purge_stale_relauncher_stages()
    stage = Path(tempfile.mkdtemp(prefix=_RELAUNCHER_STAGE_PREFIX))
    try:
        started = time.monotonic()
        mode = update_stage.stage_bundle(
            target_exe.parent,
            stage / "bundle",
            helper_exe=_RELAUNCHER_EXE_NAME,
            main_exe=_MAIN_EXE_NAME,
        )
        _logger.info("Staged the update helper (%s) in %.2fs", mode, time.monotonic() - started)
    except Exception as exc:  # noqa: BLE001
        _logger.warning("Failed to stage the update helper: %s", exc)
        shutil.rmtree(stage, ignore_errors=True)
        return None
    return stage


class _StagingJob:
    """The helper's stage, built on a worker thread while the installer downloads.

    The copy is on the critical path (it has to finish before the UAC prompt),
    and the download in front of it is minutes of waiting on the network, so
    it is started first and joined at the spawn.  A job nobody takes (the
    download failed, the signature did not verify) removes its stage.
    """

    def __init__(self, target_exe: Path) -> None:
        self._stage: Optional[Path] = None
        self._thread = threading.Thread(
            target=self._run, args=(target_exe,), name="alpha-osk-stage-helper", daemon=True
        )
        self._thread.start()

    def _run(self, target_exe: Path) -> None:
        try:
            self._stage = _stage_helper(target_exe)
        except Exception as exc:  # noqa: BLE001
            _logger.warning("Staging the update helper raised: %s", exc)

    def take(self) -> Optional[Path]:
        """Wait for the stage and hand it over (None if there is none)."""
        self._thread.join()
        stage, self._stage = self._stage, None
        return stage

    def discard(self) -> None:
        stage = self.take()
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)


def _begin_staging() -> Optional[_StagingJob]:
    """Start staging now if this is a frozen install; None for a dev run."""
    if not getattr(sys, "frozen", False):
        return None
    try:
        return _StagingJob(Path(sys.executable))
    except Exception as exc:  # noqa: BLE001
        _logger.warning("Could not start staging the update helper: %s", exc)
        return None


class _RelauncherHandle:
    """The updater's line to the helper it spawned.

    The helper's window is up from the moment it starts, but the UAC prompt
    comes after that, and the helper cannot tell "waiting on the prompt"
    from "the parent died". These two markers are how the updater says which:
    :meth:`installer_launched` starts the helper's timeouts, :meth:`cancel`
    tells it to leave (a declined prompt, a failed launch).  Both are files
    in the helper's stage directory, which survive this process being killed
    by the installer a moment later (see ``update_signals``).
    """

    def __init__(self, process: "subprocess.Popen[bytes]", signal_dir: Path) -> None:
        self.process = process
        self.signal_dir = signal_dir

    def installer_launched(self) -> None:
        update_signals.touch(self.signal_dir / update_signals.INSTALLER_LAUNCHED_FILE)

    def cancel(self) -> None:
        update_signals.touch(self.signal_dir / update_signals.CANCEL_FILE)

    def wait_until_visible(self, timeout_s: float) -> bool:
        """Block until the helper says its window has painted, or ``timeout_s`` passes.

        This replaces a fixed sleep before the installer launches: the point
        of the wait is that the update screen is on screen before the
        keyboard goes away, which on a machine that does not prompt for
        elevation can be a second after the launch.  Returns early (False)
        if the helper has already exited, since nothing is coming.
        """
        marker = self.signal_dir / update_signals.UI_SHOWN_FILE
        deadline = time.monotonic() + timeout_s
        while True:
            if marker.exists():
                return True
            poll = getattr(self.process, "poll", None)
            if callable(poll) and poll() is not None:
                return False
            if time.monotonic() >= deadline:
                return False
            time.sleep(_HELPER_VISIBLE_POLL_S)


def _spawn_relauncher(
    new_version: str,
    anchor_rect: Optional[Tuple[int, int, int, int]] = None,
    *,
    installer_name: str = "",
    staged: Optional[_StagingJob] = None,
) -> Optional[_RelauncherHandle]:
    """Spawn the update screen / relauncher helper before kicking off the installer.

    The installer's ``customInit`` will taskkill us, so anything that
    needs to outlive the install must be detached *before* we hand off
    to the elevated installer process. Spawning here, while the OSK
    is still running at the user's medium IL, guarantees the helper
    inherits a user-mode token. The helper shows the update screen at once,
    waits for the install to finish, and launches the freshly-installed
    ``alpha-osk.exe``. See ``src/_update_relauncher.py`` for the full
    flow + rationale.

    **The helper is its own exe, ``alpha-osk-relauncher.exe``, built without
    UIAccess, and it runs from a copy of the bundle in %TEMP%.** Each half
    is load-bearing:

    * *Not the main exe.* The main exe requests ``uiAccess="true"`` (since
      1.6.0) and Windows refuses to start such an image outside a secure
      location (``%TEMP%`` is not one) with WinError 740, so the helper
      this replaced, the main exe renamed and run from the stage, failed
      every spawn: no update screen, and the keyboard only came back
      through the installer's explorer fallback after a blank gap.
    * *Not named ``alpha-osk.exe``.* The installer closes the app with
      ``taskkill /IM "alpha-osk.exe"``, polls ``tasklist`` for that image
      name and force-kills whatever still matches, so a helper sharing the
      name was killed with it.
    * *Not run from the install dir.* A running process holds its exe and
      every loaded DLL mapped, Windows will neither delete nor overwrite a
      mapped image, and a silent NSIS install that cannot write a file
      aborts. So the whole bundle (the exe cannot start without its
      ``_internal`` directory) is staged, and swept at the next spawn
      (``_purge_stale_relauncher_stages``). Only the files the helper uses are
      staged (``update_stage``), a list the build derives from the helper's own
      analysis and proves by running the staged copy, so the stage is a third
      of the bundle; ``alpha-osk.exe`` is never in it.

    ``staged`` is a stage already being built (``_begin_staging``, started when
    the download began); without one the copy is made here.  ``installer_name``
    is the installer's image name, which lets the helper tell whether the
    installer is still running.

    An install made before the helper existed has no
    ``alpha-osk-relauncher.exe``; that is logged and nothing is spawned.

    The spawn also snapshots the installed exe's mtime and hands it to
    the helper (``--old-exe-mtime``): NSIS restores build-time
    timestamps on extracted files, so "the mtime changed" is the signal
    that the install finished, where "the mtime is newer than the kill"
    never fires.  See ``_new_exe_looks_fresh``.  ``anchor_rect`` is the
    keyboard window's physical-pixel rectangle, so the update screen opens
    where the keyboard was.

    Dev runs (not frozen) spawn nothing and return None: there is no
    installed bundle to copy and no installer will replace the target.

    Returns a handle on a successful spawn (not "relaunch succeeded": we'll
    be dead before we could observe that), None otherwise. None is logged
    but the install proceeds anyway: the in-installer ``Exec explorer.exe``
    fallback in ``installer.nsh::customInstall`` is still wired, so we'd
    rather try-and-maybe-fail than abort the update.
    """
    if not getattr(sys, "frozen", False):
        _logger.info("Not a frozen install; skipping the relauncher spawn")
        return None
    try:
        # Lazy import: keeps the module load cost off normal startup.
        try:
            from src.platform import get_config_dir
        except ImportError:
            from .platform import get_config_dir  # type: ignore
        try:
            from src.__version__ import __version__ as current_version
        except ImportError:
            from .__version__ import __version__ as current_version  # type: ignore

        target_exe = Path(sys.executable)
        stage = staged.take() if staged is not None else _stage_helper(target_exe)
        if stage is None:
            return None
        helper_dir = stage / "bundle"
        helper_exe = helper_dir / _RELAUNCHER_EXE_NAME

        try:
            old_exe_mtime = target_exe.stat().st_mtime
        except OSError:
            # No snapshot: the helper falls back to its weaker
            # existence check rather than not spawning at all.
            old_exe_mtime = 0.0

        cmd = [
            str(helper_exe),
            "--parent-pid",
            str(os.getpid()),
            "--new-version",
            new_version,
            "--previous-version",
            current_version,
            "--target-exe",
            str(target_exe),
            "--old-exe-mtime",
            str(old_exe_mtime),
            "--config-dir",
            str(get_config_dir()),
            "--signal-dir",
            str(stage),
            "--show-splash",
        ]
        if anchor_rect is not None:
            cmd += ["--anchor-rect", ",".join(str(int(v)) for v in anchor_rect)]
        if installer_name:
            cmd += ["--installer-image", installer_name]

        flags = 0
        if sys.platform == "win32":
            # CREATE_NO_WINDOW *instead of* DETACHED_PROCESS, not
            # alongside it.  Windows documents the two as mutually
            # exclusive -- "CREATE_NO_WINDOW ... is ignored if it is used
            # with either CREATE_NEW_CONSOLE or DETACHED_PROCESS" -- so
            # OR-ing them, which is what this did first, silently left
            # DETACHED_PROCESS winning and the console suppression inert.
            # (The helper exe is a windowed build and allocates no console
            # of its own, but the flag is kept so a console-subsystem dev
            # build of the bundle cannot regress this quietly.)
            #
            # Detachment needs no flag: Windows has no parent-death
            # signal, so the child already outlives us.
            # CREATE_NEW_PROCESS_GROUP keeps it out of our Ctrl-event
            # group; surviving the installer's taskkill is the job of the
            # helper's image name, not of any creation flag (taskkill
            # matches by name, and the helper no longer shares ours).
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
                subprocess, "CREATE_NO_WINDOW", 0
            )
        process = subprocess.Popen(
            cmd,
            creationflags=flags,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _logger.info("Spawned update relauncher (parent pid=%d)", os.getpid())
        return _RelauncherHandle(process, stage)
    except Exception as exc:  # noqa: BLE001
        _logger.warning("Failed to spawn update relauncher: %s", exc)
        return None


def download_and_install(
    info: UpdateInfo,
    *,
    progress: Optional[ProgressCb] = None,
    on_installer_launching: Optional[HandoffCb] = None,
    anchor_rect: Optional[Tuple[int, int, int, int]] = None,
    timeout: float = _HTTP_TIMEOUT_SECONDS * 4,  # downloads are slower than API
) -> Tuple[bool, str]:
    """Download the installer, verify its signature, and exec it silently.

    Returns a ``(ok, error)`` pair.  ``ok`` is True iff the installer
    was successfully launched (not whether it succeeded - the installer
    kills us mid-run, so we never observe its exit code).  On failure,
    ``error`` is a short user-facing string identifying which step blew
    up; the full details land in the log at ERROR level.  On success,
    ``error`` is the empty string.
    """
    if not isinstance(info, UpdateInfo):
        return False, "Internal error: invalid update info"

    work_dir = _make_private_tempdir()
    dest = work_dir / info.asset_name
    # Set once the helper is up. Any way out of here other than a launched
    # installer must tell it to leave (the `finally` below), or its window
    # would sit there saying "waiting for you to approve" for a prompt that
    # was declined, or never shown.
    relauncher: Optional[_RelauncherHandle] = None
    installer_launched = False
    # The helper's stage is copied while the download runs (see _StagingJob).
    staging = _begin_staging()

    try:
        downloaded_digest = _download_with_cap(
            info.download_url,
            dest,
            timeout=timeout,
            progress=progress,
        )
        if downloaded_digest is None:
            return False, "Download failed (see log)"

        # Everything from here to the launch runs with the installer
        # pinned: no other process can overwrite it, rename over it or
        # delete it. The signature check and the elevated launch each
        # open it by path, and between them sit the relauncher spawn and
        # a callback that deliberately blocks for over a second, so
        # without the pin that gap is a window in which the verified
        # bytes and the executed bytes can differ. See
        # _pinned_for_execution.
        with _pinned_for_execution(dest) as pinned:
            if not pinned:
                _logger.error("Aborting install: could not pin the installer")
                return False, "Could not secure the installer (see log)"

            # The pin closes the window around the check-then-exec
            # sequence, but it is taken a moment after the download let
            # go of its own write handle, and that sliver is still a
            # window. Nothing can prevent a swap inside it, so detect one
            # instead: the download reported the digest of the bytes it
            # actually wrote, and the file is immutable from here, so
            # this comparison cannot itself be raced. A mismatch means
            # either something replaced the file or the write was
            # corrupted, and neither is a thing to hand to an elevated
            # exec.
            pinned_digest = _file_digest(dest)
            if pinned_digest != downloaded_digest:
                _logger.error(
                    "Aborting install: installer changed after download (expected %s, found %s)",
                    downloaded_digest,
                    pinned_digest,
                )
                return False, "Installer changed after download (see log)"

            if not _verify_signature(dest, info.version):
                _logger.error("Aborting install - signature verification failed")
                return False, "Signature check failed (see log)"

            # Spawn the detached user-IL relauncher BEFORE elevation. This
            # is the primary mechanism for restarting the OSK after the
            # install completes; the in-installer Exec explorer.exe trick
            # is now a fallback (it silently fails on some Windows configs
            # because of integrity-level rules around elevated parents
            # spawning user-mode children). See _spawn_relauncher.
            relauncher = _spawn_relauncher(
                info.version,
                anchor_rect,
                installer_name=info.asset_name,
                staged=staging,
            )

            # Notify the live OSK that the installer is about to launch so
            # it can flash a toast warning the user. The callback is
            # expected to block briefly (~1.5 s) so the toast actually
            # paints before the installer's taskkill arrives. A callback
            # raise is never fatal - falling through to the install is
            # better than aborting because a UI signal misfired.
            if on_installer_launching is not None:
                try:
                    on_installer_launching(info.version)
                except Exception as exc:  # noqa: BLE001
                    _logger.warning(
                        "on_installer_launching callback raised: %s",
                        exc,
                    )

            # The update screen has to be on screen before the keyboard goes
            # away, and the keyboard goes away a moment after the installer
            # starts (at once, on a machine that does not prompt for
            # elevation).  Wait for the helper's own "I have painted" rather
            # than for a fixed time: usually shorter, and it holds as long
            # as the helper actually needs, up to a ceiling.
            if relauncher is not None and not relauncher.wait_until_visible(_HELPER_VISIBLE_WAIT_S):
                _logger.warning(
                    "The update screen did not report in %.1fs; continuing", _HELPER_VISIBLE_WAIT_S
                )

            # /S = NSIS silent install; the installer kills the running
            # alpha-osk.exe, runs the old uninstaller, and installs the
            # new build. The relauncher we just spawned will pick up the
            # new exe and launch it once the install completes.
            _logger.info("Launching signed installer: %s", dest)
            ok, err = _launch_installer(dest)
            if not ok:
                return False, err
            installer_launched = True
            # From here the helper's timeouts run. Written the instant the
            # launch returns because the installer's taskkill follows within
            # moments and ends this process; the helper also treats a parent
            # that vanished without a marker as launched.
            if relauncher is not None:
                relauncher.installer_launched()
            return True, ""
    except Exception as e:  # noqa: BLE001
        _logger.error("Install failed: %s", e)
        return False, f"Install failed: {e}"
    finally:
        if relauncher is not None and not installer_launched:
            relauncher.cancel()
        # A stage nobody took (the download or the signature failed).
        if staging is not None:
            staging.discard()
    # NB: we deliberately don't rmtree work_dir - the installer process
    # is still reading from it.  Windows cleans %TEMP% on its own
    # cadence; leaving the file is fine.
