# Auto-Update Strategy

## Current State

**Implemented in v1.0.3; updater endpoint corrected in v1.0.5.** Alpha-OSK checks GitHub Releases on startup (3 s after launch) and shows an in-app banner when a newer signed installer is available. Click *Install* and the app downloads the installer, verifies its Authenticode signature against our pinned EV-cert thumbprint, and runs it silently, the NSIS installer kills the running app, runs the previous uninstaller, and installs the new build.

Code lives in `src/updater.py` (network + signature verification), `src/keyboard_bridge.py` (`checkForUpdate` / `installUpdate` / `dismissUpdate` slots, `updateAvailable` / `updateUnavailable` / `updateInstallStarted` / `updateInstallFailed` signals), `qml/Main.qml` (banner + Connections), `qml/components/UnifiedSettingsPanel.qml` (Updates section). Tests in `tests/test_updater.py`.

### Source-vs-releases repo split

Source code lives at `owenpkent/alpha-osk`; release binaries live in a separate repo at `owenpkent/alpha-osk-releases`. Both are public as of 2026-05-16. The split is preserved for two reasons: (1) the auto-updater's API URL is hard-pinned to the releases repo (`src/updater.py::GITHUB_API_URL`), so flipping which repo holds releases would break every existing user's updater, and (2) keeping binaries out of the source repo keeps clone time small. **Historical note:** the source repo used to be private. v1.0.3 and v1.0.4 shipped with the wrong endpoint hard-coded (pointing at the then-private source repo), so their updater always saw "no update available". v1.0.5 fixed the endpoint; v1.0.3 / v1.0.4 users needed one final manual install of v1.0.5 to get on the working updater path.

### The 2026-08-17 owner move, and the redirect it now depends on

The releases repo moved from the `okstudio1` organisation to `owenpkent`. Because the endpoint is pinned per build, **every install through v1.2.2 still requests the `okstudio1` path and always will**. They keep working on GitHub's transfer redirect: a transferred repo's old REST path answers `301 Moved Permanently` with `Location: https://api.github.com/repositories/<id>/releases/latest`, and `urllib.request.urlopen` (what `check_for_update` uses) follows it transparently on a GET. Verified before the move against `facebook/jest`, which was transferred to `jestjs/jest`: the old path returns the new owner's release JSON, status 200.

Three things follow, and each is a way to break it:

- **Never create a repo named `alpha-osk-releases` under `okstudio1` again.** Reclaiming the name takes the redirect down and strands every pre-v1.3.0 install with no in-app path forward.
- **`_is_safe_download_url` must stay host-scoped.** It checks `github.com` plus the two release CDN hostnames and deliberately ignores the path, which is what lets an asset URL carrying the *new* owner satisfy a client pinned to the *old* one. Adding a path or owner check here would reject exactly the installs this redirect exists to serve.
- **Ordering on any future move is transfer first, constant second.** Flipping `GITHUB_API_URL` before the repo exists at the new location ships a build whose updater 404s silently, which looks identical to "no update available".

A move that cannot be done as a GitHub transfer (collapsing releases into the source repo, say) gets no redirect, and needs the old repo kept alive with duplicate uploads until the old install base has aged out.

## Threat model

The updater is the highest-value MITM target in the app, a successful attacker gets to ship arbitrary signed code on every user's machine. Defences are layered so no single layer compromise unlocks code execution:

| Threat                                                  | Defence                                                                                                |
|---------------------------------------------------------|--------------------------------------------------------------------------------------------------------|
| TLS strip / MITM                                        | `urllib` cert validation + scheme whitelist (https only)                                              |
| DNS hijack to attacker host                             | Authenticode pin, attacker can't sign with our key                                                   |
| Compromised GitHub asset                                | Authenticode pin: `Status == Valid` AND the signer is the pinned certificate (thumbprint `fc22b522…`, CN `OK Studio Inc.`) or a renewal of it (see *When the certificate is renewed*) |
| Asset URL points off-host                               | Host whitelist: `github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com` (only)                                             |
| Post-redirect host swap                                 | Re-validate `resp.geturl()` after `urlopen` follows redirects                                          |
| Disk-fill                                               | `_MAX_DOWNLOAD_BYTES = 500 MB` aborts runaway downloads                                                |
| Downgrade attack                                        | Strict semver compare (`is_newer`); equal/older silently refused                                       |
| Downgrade via a re-signed / relabeled older installer   | `_verify_signature` also checks the exe's embedded `FileVersion` against the claimed version, so a validly-signed old installer renamed to a newer-looking filename still fails verification |
| Pre-release/garbage tag confusion (`v1.0.3-evil`)       | Regex `^\d+\.\d+\.\d+$` only, pre-release/+build refused                                              |
| Misnamed asset                                          | Filename pattern locked to `Alpha-OSK-Setup-{version}.exe`                                             |
| Attacker-writable install directory                     | `InstallDirRegKey HKCU` removed (it was a dangling read of a key nothing in the build ever wrote); `_install_target_dir()` computes the target explicitly and the install runs with `/S /D=<dir>` |
| Tag confusion across repos                              | Both endpoints hard-pinned to `https://api.github.com/repos/owenpkent/alpha-osk-releases/releases` (`/latest`, and the list `?per_page=10`), and the `api_url` is checked at call time |
| QML-side URL injection                                  | QML never sees the URL, it only triggers `installUpdate()`; the bridge holds `self._update_info`     |
| Release-notes injection                                 | `_sanitize_notes` strips C0 controls and caps length to 4 KB                                          |

What's **not** covered: compromise of the EV signing key. That's a build-pipeline / cert-rotation response, not a client-side fix.

### When the certificate is renewed

The pinned certificate expires on 2026-12-31. A renewed one has a different thumbprint, and **every build up to and including 2.0.0 accepts the thumbprint alone**, so those installs refuse any release signed with the renewed certificate, permanently.

Later builds also accept a signature that passes all of these (`updater.py::_is_renewed_certificate`, `src/signer_identity.py`):

- The signature is `Valid`, and the certificate chains to a root trusted by the whole **machine**. `Valid` alone also accepts a root in the current user's store, which any program that user runs can add to. The chain is given the certificates embedded in the installer, which normally completes it offline, but Windows may still go to the network for an issuer or a root it does not have. That lookup shares the check's 30 second budget, and a check that runs out of time refuses the update until the next try. It is only ever started for a certificate that is not the pinned one, so it cannot slow or fail an update signed with the pinned certificate.
- The certificate carries the EV code signing policy (`2.23.140.1.3`), the one that obliges a CA to verify the fields below.
- It names OK Studio Inc., registration number `7464649`, in Delaware, US. These belong to the company, so they are the same on every EV certificate issued to it. They are read from the certificate's DER, never from the text Windows prints. Only these four fields (CN, serialNumber, jurisdiction state and country) are read: one of them appearing twice is refused, and nothing else in the subject, repeated or not, can refuse a certificate.
- The embedded version matches, as for any update.

What this gives up: a CA that wrongly issued an EV certificate in the company's name would now be trusted, where the thumbprint alone would have refused it.

**The pin does not move to the renewed certificate.** `EV_CERT_SHA1_THUMBPRINT` names the 2026 certificate for good, and every later certificate is judged by the rule above, in the release before the renewal and in all the ones after it. Re-pinning would put the same certificate under two rules: the exact CN `OK Studio Inc.` in new builds, the company registration in the build before. A renewal the CA spelled `OK STUDIO INC` would then pass the pre-release check and be refused by every copy of the new build (`tests/test_updater.py::TestThePinStaysOnThe2026Certificate`).

**The renewed certificate must therefore be an EV one issued to the same company.** An organisation-validated certificate, or a cloud signing service that issues them, is refused by every installed copy.

**2.0.1 is the release that knows this rule, signed while the old certificate still worked, and it stays `latest` for good.** Builds through 2.0.0 ask `releases/latest` and nothing else, and trust only the 2026 certificate, so `latest` has to keep naming the last release signed with it: the day `latest` names a release signed with the renewal, every one of those installs is refused its update, permanently. From 2.0.1 on, the updater also reads the release list and takes the higher version of the two answers (`check_for_update`, `GITHUB_RELEASES_URL`), so later releases do not need the `latest` mark to be found. An old install updates to 2.0.1, and 2.0.1 finds everything after it.

**So 2.0.1 itself is published with `--latest`, and every release after it with `--latest=false`.** The flag is never left to the default, and the pointer is read back after every publish (`gh api repos/owenpkent/alpha-osk-releases/releases/latest --jq '.tag_name, .assets[].name'` must name `v2.0.1` and its installer). If a release took the mark, or 2.0.1 never got it, put it right at once: `gh release edit v2.0.1 --repo owenpkent/alpha-osk-releases --latest`. Nothing is lost in between except that old installs were refused an update while it lasted. A list that cannot be read (offline, rate limit, an oversized or malformed answer) leaves the check exactly what it was before 2.0.1, and drafts and pre-releases in the list are never offered. Nor is a release whose installer did not finish uploading (`_upload_finished`: GitHub leaves a failed upload listed under the right name with state `starter` and size 0): it is skipped, so the next newest complete release is offered and a botched publish never hides a working update. The website's download buttons choose by the same rules, pinned for both by `tests/data/release_selection_cases.json` (see `WEBSITE.md`).

**That release cannot be replaced once the old certificate has expired**, because nothing signed later can reach an install that knows the thumbprint alone. An installed copy can only discover a release that is already public, so the test has two halves. **Before publishing:** build and sign it with time to spare, run `_verify_signature` on the installer from a checkout of the previous release's tag (the command is under *Renewing the certificate* in [WINDOWS.md](WINDOWS.md); it must print `True`), then install it over a real copy of the previous release the way the updater does (`Alpha-OSK-Setup-X.Y.Z.exe /S /D=<install dir>`), launch the result and type with it. **Straight after publishing:** read the `latest` pointer back, then open a copy still on the previous release and confirm it offers the update, installs it and types after the restart. A bridge release that fails on launch strands every older install for good.

### Install directory and signature hardening (August 2026)

Three related fixes landed together because they all touch how much the updater trusts, versus verifies, about where and what it installs.

**Install directory is now pinned, not read from the registry.** `installer.nsh` used to declare `InstallDirRegKey HKCU "Software\OK Studio Inc.\Alpha-OSK" "InstallDir"`, so NSIS would prefer whatever that registry value said over its own default whenever the value existed. Nothing in the build ever wrote that value, so the read was pure liability: unprivileged local malware could create it first and redirect the next silent auto-update into a directory the attacker controls, after which the attacker can replace the EV-signed exe and DLLs the user trusts. The key is removed. `src/updater.py::_install_target_dir()` now computes the target directory itself, and `download_and_install` invokes the installer as `/S /D=<dir>`. NSIS has a strict, easy-to-get-wrong rule for `/D=`: it must be the **last** parameter on the command line and must **not** be quoted, or NSIS silently ignores it and falls back to its own compiled-in default. Get either of those wrong and the pin quietly does nothing.

**Signature verification now binds to the claimed version.** `_verify_signature` already checked Authenticode `Status == Valid`, the thumbprint, and the signer CN. It did not check that the signed file's own embedded `FileVersion` matched the version the update claimed to be. That gap meant a validly-signed **older** installer, renamed to a newer version's filename, would pass every existing check, a downgrade path back to a fixed vulnerability using our own signature as cover. `_verify_signature` now also compares the exe's embedded `FileVersion` against the expected version and rejects a mismatch.

**PowerShell single-quote escaping fix.** `_ps_single_quote_escape`, used when building the PowerShell command that invokes `_verify_signature`, had a bug that broke escaping for any Windows username containing an apostrophe (`%TEMP%` paths embed the username). The practical effect was silent, permanent auto-update failure for those users, not a vulnerability, just a real-world reliability bug living in the same function this pass was already touching. Fixed alongside the version-binding change.

## Original design

## Implemented: Option A: GitHub Releases + Silent Installer (with hardening)

The simplest path that leverages existing infrastructure.

### How It Works

1. On startup (3 s after launch, on a background thread), the app calls the GitHub Releases API, twice:
   ```
   GET https://api.github.com/repos/owenpkent/alpha-osk-releases/releases/latest
   GET https://api.github.com/repos/owenpkent/alpha-osk-releases/releases?per_page=10
   ```
   The first is what every build has asked. The second is there because `latest` is parked on 2.0.1 (see *When the certificate is renewed*). Each record is vetted the same way and the highest version wins.
   This is the **public release-binaries** repo. The source repo (`owenpkent/alpha-osk`) is also public as of 2026-05-16, but the split is preserved because every shipped client is hard-pinned to the releases-repo URL.
2. Compare the release tag (e.g., `v1.0.2`) against the running version.
3. If newer, show an in-app banner in the keyboard window offering Install or Later.
4. User clicks → app downloads the installer `.exe` from the release assets to `%TEMP%`.
5. App launches the installer silently: `Alpha-OSK-Setup-1.0.2.exe /S /D=<install dir>` (the directory comes from `_install_target_dir()`)
6. The NSIS installer kills the running instance (`taskkill /F /IM alpha-osk.exe` in `customInit`), uninstalls the old version, installs the new one, and **relaunches the new app** via `explorer.exe` (drops admin IL → user IL, see `build/windows/installer.nsh`'s `customInstall`). The `IfSilent` gate scopes auto-relaunch to the auto-update path only; an interactive install does not auto-launch the app on completion.

**The helper launches the new keyboard through `explorer.exe`, never with `CreateProcess` directly** (`_update_relauncher._launch_command`). A UIAccess application started by a process that has no UIAccess itself, whether by `CreateProcess` or `ShellExecuteEx`, comes up with `TokenUIAccess=0`; started by Explorer it comes up with 1 (measured 2026-10-04 against `osk.exe`). The helper runs from `%TEMP%`, outside every secure location, so it has none to pass on. This is the same relay `installer.nsh` uses for its own launch, and it is safe here because the helper and Explorer both run at the user's integrity level; the relay only failed when the elevated installer tried it, which is what the helper was created to replace. With Explorer in between, a successful `Popen` only proves Explorer started, so both paths then wait up to `_NEW_OSK_APPEAR_TIMEOUT_S` (15 s) for an `alpha-osk.exe` process, matched on the exact image name so the helper's own `alpha-osk-relauncher.exe` never counts, and report a failed launch (exit 4, the splash's Start-menu message, no handoff) when none appears. The helper is a copy taken from the version that *started* the update, so this only governs upgrades started by a build that carries it: the first upgrade from 1.5.0 (or earlier) into such a build is relaunched by 1.5.0's helper, which still calls `Popen([exe])` directly, and that keyboard has no UIAccess until its next start from the Start menu (a one-time instruction, carried in the 1.6.0 release notes).

### Implementation Plan

This section used to hold the original pre-implementation design sketch (a bare `urlretrieve` plus `/S`, a system-tray entry). It was superseded by the shipped implementation in `src/updater.py` (`check_for_update`, `is_newer`, `_download_with_cap`, `_HTTP_TIMEOUT_SECONDS`), which is the reference.

### Pros
- Zero new infrastructure: uses GitHub Releases you already have
- Installer is already EV-signed: no SmartScreen issues
- NSIS silent upgrade already works (tested)
- Simple code (~50 lines)

### Cons
- Downloads the full ~164MB installer every time (no delta updates)
- Requires internet access on startup
- GitHub API rate limit: 60 requests/hour unauthenticated (plenty for this)

### Security
- Download over HTTPS (GitHub CDN)
- Installer is EV-signed: Windows verifies Authenticode before executing
- No code execution from the update check itself (just JSON parsing)
- User must explicitly click to install (no silent background installs)

---

## Alternative Options (for future consideration)

### Option B: Delta Updates

Ship a small updater binary alongside the app. Maintain a version manifest on S3/CloudFront. Compute binary diffs between releases. Updater downloads only changed files.

- **Pros**: Much smaller downloads (~5-20MB vs 164MB)
- **Cons**: Complex, need diff computation, manifest hosting, rollback logic, a separate updater exe that survives the update process
- **When**: If user base grows large enough that bandwidth matters

### Option C: WinGet

Publish to [WinGet](https://github.com/microsoft/winget-pkgs) (Microsoft's package manager). Users update via `winget upgrade alpha-osk`.

- **Pros**: OS-integrated, familiar to developers, free hosting
- **Cons**: Requires submitting a manifest PR to microsoft/winget-pkgs for each release (or setting up a WinGet REST source). Not discoverable for non-technical users.
- **When**: Good to add alongside Option A, it's just a YAML manifest per release

**WinGet manifest example** (`manifests/o/OKStudio/AlphaOSK/1.0.1/`):
```yaml
PackageIdentifier: OKStudio.AlphaOSK
PackageVersion: 1.0.1
InstallerType: nsis
Installers:
  - Architecture: x64
    InstallerUrl: https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.1/Alpha-OSK-Setup-1.0.1.exe
    InstallerSha256: <sha256>
    InstallerSwitches:
      Silent: /S
      SilentWithProgress: /S
DefaultLocale: en-US
PackageName: Alpha-OSK
Publisher: OK Studio Inc.
ShortDescription: AI-powered on-screen keyboard for accessibility
License: Proprietary
PackageUrl: https://github.com/owenpkent/alpha-osk
```

### Option D: Microsoft Store

Publish as an MSIX package to the Microsoft Store.

- **Pros**: Auto-updates handled by Windows, trusted distribution channel, discoverable
- **Cons**: MSIX packaging is different from NSIS, Store review process, 15% revenue cut on paid apps, UIAccess may not work in MSIX sandbox
- **When**: If targeting mainstream non-technical users. UIAccess compatibility needs testing first.

---

## Recommendation

Start with **Option A** (GitHub Releases check). Add **Option C** (WinGet) as a low-effort bonus. Defer B and D until the user base warrants it.

---

## Update progress indicator (T40, shipped)

### Problem

Reported after a 1.0.15 → 1.0.17 update: the new keyboard does come back (the relauncher fix from 1.0.17 works), but there's a ~15-60 s gap between the installer's `taskkill /F /IM alpha-osk.exe` and the relauncher launching the new exe. During that gap **no UI was alive at all** (intentional per `_update_relauncher.py`'s original docstring: "Failures are deliberately silent. There is no UI surface to report into."). For an accessibility audience that just lost their primary input method, that silence read as "the update broke the keyboard." The user reported thinking it was broken until it eventually came back.

The on-startup ✓ Updated toast added in 1.0.17 fires *after* the gap and helps confirm "yes, that worked", but it can't bridge the silence during the gap itself.

### Where the gap comes from

`_update_relauncher.run_relauncher` has three sequential waits, all silent in the original implementation:
1. `_wait_for_parent_exit`: up to 60 s for the installer's taskkill to land (usually < 1 s).
2. `time.sleep(_INSTALLER_GRACE_S)`: fixed 5 s for the installer to finish file copies.
3. `_wait_for_new_exe`: up to 180 s polling for `$INSTDIR\alpha-osk.exe` to look freshly installed (originally "mtime past parent-death", which could never fire in production; since 1.5.1 it is "mtime differs from the pre-install snapshot", see *The helper is a renamed copy in %TEMP%* below).

So the floor is ~5 s and the ceiling is ~245 s. Real installs land at ~15-30 s on a healthy machine; AV scanning of the freshly-extracted DLLs can push it higher.

### Implementation (two layers, both shipping together)

**Layer 1: pre-update expectation-setting in the live OSK.** Before `updater.download_and_install` spawns the installer (after download + signature verify succeed), it invokes a new optional `on_installer_launching` callback. The bridge wires this to emit `updateInstallHandoffPending(version)` and then sleep in the worker thread for `_PRE_INSTALL_TOAST_DWELL_S` (originally 1.8 s, now 0.3 s), so the toast paints and is legible before the installer's taskkill arrives. The QML side adds an `updateStartingToast` Popup ("Installing v1.0.X. The keyboard will disappear briefly and come back.") modeled on the existing `updateAppliedToast`. Worth noting: the toast deliberately has no auto-close timer, because the installer's taskkill closes the whole process within ~1-2 s anyway, and a timer that fires just before the taskkill would leave the user with the same silence we're trying to avoid.

**Layer 2: visible relauncher splash during the gap.** *(The phases, the dwell, the close
button and the failure message described in this layer and the next few paragraphs are
superseded by *The helper is its own exe, and the update screen never goes away* at the
end of this file; the splash is now a state machine that opens at the UAC prompt, ends
when the new keyboard window is visible, and never auto-closes a failure.)* `_update_relauncher` grew a `--show-splash` flag that the production caller (`updater._spawn_relauncher`) always passes. When the flag is set, `run_relauncher` dispatches to `_run_with_splash` instead of the original `_run_headless`. The splash is a frameless `WindowStaysOnTopHint` `QWidget` (not `QSplashScreen`, the latter's image-background model didn't fit the text-and-progress display we wanted). The polling logic was refactored into a `QTimer` state machine driven by `_poll_parent` → `_start_new_exe_phase` → `_poll_new_exe` → `_launch`, with a new `_new_exe_ready` single-shot helper replacing the blocking `_wait_for_new_exe` poll loop so the event loop can repaint between checks. Phase-aware messages: "Waiting for the installer to finish…" → "Installing files…" → "Launching the new keyboard…" → "Done!" (800 ms dwell so the splash doesn't vanish a frame before the new OSK draws its first window). Failure paths surface a "Find Alpha-OSK in your Start Menu" message for 6 s instead of vanishing silently. Splash colours match the in-app toast (`#1e3354` background, `#4a8eff` border, `#7ec8ff` title, `#cfe0ff` body) so it visually belongs to Alpha-OSK rather than looking like a stray system dialog.

If the splash path raises (PySide6 import error, no display server), `run_relauncher` logs and falls back to `_run_headless` rather than aborting the relaunch, better to silently relaunch than to leave the user with nothing.

**Headless path preserved.** `_run_headless` is the original blocking-poll implementation, kept intact. Tests target it (so they don't have to stand up a `QApplication`), and it serves as the splash-failure fallback. Production never reaches it on a healthy machine because `--show-splash` is always passed.

**Dismiss button (removed).** The splash used to have a small ✕ in the top-right corner that *hides* the splash without aborting the relaunch, the user is dismissing the visual, not the work. Polling continues invisibly so the new OSK still launches when ready. A real-world test session left a splash stuck at "Installing files…" for the full `_NEW_EXE_TIMEOUT_S` window because dev mode (see below) had no escape; the dismiss button is the user-facing safety valve.

**Dev-mode short-circuit.** `updater._spawn_relauncher` passes `--target-exe sys.executable` in dev mode (since there's no real install dir to poll). The splash's `_new_exe_ready` check then waits for `python.exe`'s mtime to advance past parent-death, which never happens, so the splash would sit at "Installing files…" until the 180 s timeout. New `_is_dev_target()` helper detects target paths whose basename starts with `python` / `pythonw` and routes those straight to headless. The check is gated only on the target-exe basename, so a real production install (which always points at `alpha-osk.exe`) is unaffected. This was the original cause of the stuck-splash incident, discovered immediately after the initial commit and patched the same session.

### Why not just make the installer non-silent?

The interactive NSIS UI would solve the visibility problem trivially, but at the cost of a UAC prompt + a Next/Next/Next dialog the user has to drive *without a keyboard*. Silent install is the right default for our audience; the fix has to live around it, not replace it.

### Files

- `src/updater.py`: `download_and_install` accepts `on_installer_launching: Optional[HandoffCb]`; `_spawn_relauncher` adds `--show-splash` to the relauncher cmd (frozen installs only since 1.5.1; dev runs no longer spawn a helper at all).
- `src/keyboard_bridge.py`: `updateInstallHandoffPending = Signal(str)`; `installUpdate` worker passes a callback that emits the signal then sleeps `_PRE_INSTALL_TOAST_DWELL_S` (originally 1.8 s, now 0.3 s; see item 8 below).
- `src/_update_relauncher.py`: `run_relauncher` dispatch, `_run_headless` (legacy + fallback), `_run_with_splash` (Qt path), `_build_splash_widget`, `_new_exe_ready`, `_is_dev_target`.
- `qml/Main.qml`: `updateStartingToast` Popup + the `Connections.onUpdateInstallHandoffPending` handler that flashes it.
- Tests: `tests/test_updater.py::TestInstallerLaunchingCallback` (4), `tests/test_update_relauncher.py::TestNewExeReady` (5), `TestShowSplashFlag` (4 incl. dev-mode skip), `TestIsDevTarget` (4).

### Download progress + splash progress bar (v1.0.19 follow-up)

The T40 work covered the gap *after* the user clicked Install. Two more silent surfaces remained: the download phase before the splash spawns (silent on the in-app side), and the install phase inside the splash (silent on the splash side because NSIS `/S` suppresses its own UI). v1.0.19 fills both.

**Live download progress in the in-app update popup.** A new `KeyboardBridge.updateDownloadProgress(bytes, total)` Signal is emitted from the install worker thread; `installUpdate` passes a throttled callback into `download_and_install(progress=...)`. The throttle is the load-bearing detail: the downloader's 64 KB chunk size would fire ~1300 signals on an 85 MB installer, so the callback coalesces to one emit per 256 KB and always forces the final chunk (so the bar lands at 100 % rather than at 99.4 %). QML wires `onUpdateDownloadProgress` into two new properties on the root (`updateDownloadBytes`, `updateDownloadTotal`) and the existing update popup now shows `Downloading X.X / Y.Y MB (N%)` plus a determinate `ProgressBar`. When the server omits `Content-Length` (`total` is `-1`) the popup falls back to an indeterminate bar and shows only the byte count. `onUpdateInstallStarted` zeros both properties so a retry doesn't briefly show the previous attempt's numbers. **The download URL still never reaches QML**, the bridge only ever emits primitive ints, the URL stays behind `self._update_info`.

**Indeterminate progress bar on the relauncher splash.** `_build_splash_widget` grew a `QProgressBar` under the message label, sized to 10 px tall, range `(0, 0)` (Qt's marquee mode). The splash window's fixed height bumped from 140 to 170 px to fit it without overlapping. A new closure `_settle_progress(full)` is wired into the terminal phases, `_launch`'s success path calls `_settle_progress(full=True)` to pin the bar full on Done, and both failure paths in `_poll_new_exe` and `_launch` call `_settle_progress(full=False)` to empty it. Without that, the bar would still be sliding the instant the splash vanished, which reads as "still working". The stylesheet matches the existing splash palette (`#4a8eff` chunk on `#14233a` track with a `#2a4570` border) so it visually belongs to Alpha-OSK.

**Why a marquee, not real %?** NSIS `/S` suppresses the installer's own UI, so we have no real percentage to report from outside. Reading installer state from the splash would require either parsing NSIS's log output (not stable across NSIS versions and the silent installer doesn't log to a known path anyway) or shelling a sidecar that watches `$INSTDIR\alpha-osk.exe` for mtime + size growth, which is already approximately what `_new_exe_ready` does. The marquee is the same trade-off every commercial installer makes for the silent phase: constant motion signals liveness without lying about progress.

**Files added/changed in v1.0.19:**
- `src/keyboard_bridge.py`: `updateDownloadProgress = Signal(int, int)`; throttled `_on_progress` callback in `installUpdate`'s worker (256 KB cadence + always-final-chunk).
- `src/_update_relauncher.py`: `QProgressBar` import + insert into splash; `_settle_progress(full)` helper wired into all three terminal-phase branches; splash height 140 → 170 px.
- `qml/Main.qml`: `updateDownloadBytes` / `updateDownloadTotal` root properties; `onUpdateDownloadProgress` handler; `Connections.onUpdateInstallStarted` zeros the counters; popup text computes MB/% from the two properties; new `ProgressBar` inside the popup `contentItem`, indeterminate when `updateDownloadTotal <= 0`.

## The relauncher spawn: no console, and no strays

The relauncher is spawned *detached*, on purpose, because its entire job is
to outlive the process that spawned it. Two consequences of that design bit
back, and both are easy to reintroduce.

### `DETACHED_PROCESS` does not mean "no console"

`_spawn_relauncher` used to pass `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`
under a comment reading "Detach: the helper survives our taskkill. No new
console." The first half is right and the second is not, because
`DETACHED_PROCESS` applies only to the process that call creates and does
not propagate to anything that process goes on to launch.

In dev mode the command begins with `venv\Scripts\python.exe`. That
interpreter re-executes as the base interpreter, and the re-exec is a fresh
`CreateProcess` carrying none of the parent's flags, so it allocates a
console. Observed as a live `venv python -> base python -> conhost.exe`
tree: one empty terminal window per relauncher, titled with the working
directory, because the helper writes nothing to it.

The spawn now passes `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` and
**drops `DETACHED_PROCESS` entirely**. OR-ing `CREATE_NO_WINDOW` in alongside
the detach flags was the first attempt and it did nothing: Windows documents
`CREATE_NO_WINDOW` as *ignored* when combined with `CREATE_NEW_CONSOLE` or
`DETACHED_PROCESS`, so the detach flag kept winning and the suppression never
applied.

The distinction is what the console *is*, not whether there is one.
`DETACHED_PROCESS` leaves the helper with no console, so the re-exec allocates
a fresh one and draws it. `CREATE_NO_WINDOW` leaves it with a console that is
merely invisible, which the re-exec inherits and never draws.

Detachment is not lost along with the flag. Windows has no parent-death
signal, so the child outlives us whether or not it is formally detached.
(This section's original text claimed `CREATE_NEW_PROCESS_GROUP` "keeps it
clear of the installer's taskkill", and that was wrong in the way the next
section documents: `taskkill /IM` matches by image name, which no creation
flag can hide. Surviving the taskkill is the job of the helper's *name*.)

Pinned by `tests/test_updater.py::TestRelauncherSpawn`, which
asserts `DETACHED_PROCESS` is **absent** as well as that `CREATE_NO_WINDOW` is
present. The absence assertion is the load-bearing one: a test that only
checked the `CREATE_NO_WINDOW` bit was set passed just as happily against the
version where Windows ignored it.

The general lesson, also recorded in `docs/architecture/GOTCHAS.md`: when
auditing a spawn on Windows, check the whole process tree it produces, not
the immediate child.

### The test suite was spawning real ones

`download_and_install` ends by calling `_spawn_relauncher`. Several tests in
`tests/test_updater.py` drive that function far enough to reach it while
stubbing only `_launch_installer`, so each run launched four real detached
processes.

They did not clean up after themselves, and could not: the helper waits on a
`--parent-pid` that is gone the moment the pytest worker exits, and it has no
exit path for a parent that is already dead. So they accumulated across runs,
each holding a console window.

`tests/conftest.py` has an autouse guard that stubs `_spawn_relauncher` for
every test. Autouse rather than per-test because the property wanted is "no
test spawns a real OS process", which has to hold for tests nobody has
written yet; it is the same shape, and the same reasoning, as the
`_unplug_the_live_desktop` fixture beside it. A test that wants the real
function patches the same name and wins, since its own monkeypatch applies
afterwards. `TestRelauncherSpawn` does exactly that, via a
module-level `_REAL_SPAWN_RELAUNCHER` captured at import time.

**Worth knowing for the next one of these.** These windows were misread for
some time as the build tooling misbehaving: they appeared around the time of
a `git push`, were titled with the repo path, and were empty, so they looked
like a lint or test step opening a console. Two unrelated real defects were
found and fixed while chasing them. A blank console is close to anonymous
from the outside, so enumerate `conhost.exe` and walk up to its parent's
command line before believing whichever of your own tools you last ran.

### Closed: the stray-helper class (see TODO.md's post-mortem)

An earlier revision of this section claimed the helper "never exits when its
parent is already gone"; measured, `_wait_for_parent_exit` returns in 0.00 s
for a dead pid. The real waste was the dev-mode new-exe wait (fixed by
`_is_dev_target` and then made moot when dev spawns were removed entirely)
plus the `_MAX_TOTAL_RUNTIME_S` ceiling. TODO.md carries the corrected
diagnosis.

## The helper is a renamed copy in %TEMP% (1.5.1)

> **Superseded in part.** The *rename* stopped working in 1.6.0, when the main exe began
> requesting UIAccess and `CreateProcess` started refusing to run it from `%TEMP%`
> (WinError 740). The helper is now its own exe; see the last section. The image-name
> and install-dir reasoning below still holds and still governs where it runs.

Two production defects were found together on 2026-09-18, from one machine's
evidence: `relauncher.log` had **no production entry ever** (only dev runs),
and the installed `alpha-osk.exe` carried an mtime two days *older* than the
install that had just written it.

### The installer was killing its own relauncher

The helper was spawned as the installed exe re-invoked in place
(`alpha-osk.exe --update-relauncher`), so it shared the app's image name.
The installer closes the app with `taskkill /IM "alpha-osk.exe"`
(`installer.nsh::customCloseAlphaOsk`), then polls `tasklist` for that image
name to disappear, and force-kills whatever still matches. The helper kept
matching, so every update first burned the full ~6-8 s wait budget (the loop
was staring at the helper) and then force-killed it. The splash and the
relaunch died before extraction began; the keyboard only ever came back via
the `Exec explorer.exe` fallback the helper was built to replace.

**Do not fix this by exempting the helper's PID from the taskkill.** That was
the first design and it is worse than the bug: a process running from the
install dir holds its own exe and every loaded DLL mapped, Windows will
neither delete nor overwrite a mapped image, and a silent NSIS install that
cannot write a file **aborts**, leaving the user with no keyboard at all.
The accidental kill was the only reason updates succeeded.

`updater._spawn_relauncher` therefore stages a full copy of the onedir
bundle under `%TEMP%` (`alpha-osk-relauncher-*`), renames the exe to
`alpha-osk-relauncher.exe`, and spawns that. Different image name: the
taskkill and the wait loop never see it (updates also get ~8 s faster). Different
location: the install dir stays unlocked. The copied exe keeps its
Authenticode signature (same bytes), and a PyInstaller onedir exe runs from
any directory as long as `_internal` sits beside it, which is why the whole
bundle is copied rather than the bare exe. A running helper cannot delete
its own image, so each update leaves one stage behind;
`_purge_stale_relauncher_stages` sweeps the previous ones at the next spawn.
Dev runs spawn nothing at all now: there is no installed bundle to copy and
no installer to wait for.

### The "new exe is ready" gate could never fire

`_wait_for_new_exe` required the exe's mtime to be *newer than the parent's
death*, and NSIS restores each extracted file's build-machine timestamp
(`SetDateSave` defaults on), so the fresh exe's mtime predates the install
by however old the build is. Even a helper that survived the taskkill would
have polled the full 180 s and then claimed the update failed: a
three-minute "Updating Alpha-OSK…" splash for a ~30 s install.

The updater now snapshots the installed exe's mtime immediately before the
install and passes it as `--old-exe-mtime`; the helper waits for the mtime
to **differ** (`_new_exe_looks_fresh`, shared by the blocking wait and the
splash's single-shot check). Two builds never share a timestamp, so
inequality is exact; the one blind spot is reinstalling the *same* build,
which the auto-updater never does. Without a snapshot the helper falls back
to the legacy comparison, so a helper spawned by an older updater keeps its
old behaviour.

Both sides of each fix ship in the same release, so, like the
settings-preserving uninstall, **the fix cannot protect the upgrade that
delivers it**: the update *to* the first release carrying this still runs
the old spawn and dies as before. Every update after that gets the splash,
the fast close, and the prompt relaunch.

Pinned by `tests/test_updater.py::TestRelauncherSpawn` (image name, staging
location, snapshot in the argv, sweep, non-fatal staging failure) and
`tests/test_update_relauncher.py::TestAFreshInstallIsSeenThroughItsBuildTimestamp`
(the build-stamped-mtime case end to end, plus the no-snapshot fallback in
both directions).

## The helper is its own exe, and the update screen never goes away (1.8.0)

**Owner's requirement: an update screen on screen from the moment the keyboard
goes away until the new keyboard window is actually visible, so it never looks
like it is not coming back.** Four defects stood between the 1.5.1 design and
that, found from the production log of 2026-10-05 (13:18:53, "Failed to spawn
update relauncher: [WinError 740] The requested operation requires
elevation") and a read of the splash code.

### 1. The helper could not start (WinError 740)

Since 1.6.0 (#159) the main exe's manifest requests `uiAccess="true"`. The
1.5.1 helper was that exe renamed and run from `%TEMP%`, and `CreateProcess`
refuses a UIAccess image outside a secure location (Program Files, System32;
`%TEMP%` is neither) with WinError 740. So from 1.6.0 **no update screen ever
appeared**: the spawn failed, was logged and swallowed (the install is not
worth aborting for it), and the keyboard returned only through
`installer.nsh`'s `Exec explorer.exe` fallback after a 20-30 s blank gap.

The helper is now a **second exe, `alpha-osk-relauncher.exe`, in the same
PyInstaller bundle** (`build/windows/alpha-osk.spec`: a second `Analysis` /
`EXE` with `uac_uiaccess=False`, both in the one `COLLECT`, so they share
`_internal`). Entry script `build/relauncher_entry.py`, which calls
`run_relauncher` and nothing else of the launcher's startup. PyInstaller 6
writes `requestedExecutionLevel` from the flags, not from the manifest file,
so `build.py::verify_helper_does_not_request_uiaccess` reads the built
helper's manifest back (the same `manifest_check.py` reader the keyboard's
guard uses) and fails the build unless it says `uiAccess="false"`; it runs
beside `verify_exe_requests_uiaccess` before anything is signed, and again in
`verify_build`. `sign_directory` signs every `.exe` under `dist/`, so the
helper is signed with no list to forget; `verify_build` now verifies its
signature too.

What did **not** change, because each half is still load-bearing:

* the helper's image name is not `alpha-osk.exe` (the installer's taskkill and
  `tasklist` poll match that name exactly; the NSIS tests now pin that no
  image name it matches carries a wildcard or prefix), and
* it runs from the `%TEMP%` stage, never the install dir.

The stage is now `copytree` of the install **minus `alpha-osk.exe`** (nothing
runs it) with the helper exe already in place: no rename. An install made
before the helper existed has no `alpha-osk-relauncher.exe`; the spawn logs
that and returns None, and the installer's explorer fallback carries the
relaunch as before. The installer's file list is generated from `dist/`, so
the helper is installed beside the main exe and `Delete`d by the uninstaller
with no special case.

**The update *to* this version still runs the old broken helper**, as did
every update before it since 1.6.0 (it is a copy taken from the version that
*starts* the update). The fix is first visible on the update *from* the release that
ships it to the one after.

### 2. The timeouts started at spawn, before the UAC prompt

The helper's 60 s parent-exit wait began when it was spawned, which is before
the elevation prompt appears. A slow approval ran it out (exit 2), and a
declined prompt left a splash that silently expired.

The updater now keeps a handle on the helper (`updater._RelauncherHandle`) and
talks to it through **marker files in the helper's stage directory**
(`update_signals`), because a file outlives the keyboard, which the installer
kills moments after launching:

* `installer-launched`, written the instant `_launch_installer` returns
  success. **Every timeout starts counting from this mark**, including the
  300 s whole-run ceiling. Until it, the screen says "Waiting for you to
  approve the update" for up to `_APPROVAL_TIMEOUT_S` (10 minutes, which only
  bounds a parent that died; the updater's own `ShellExecuteW` blocks until
  the prompt is answered).
* `cancel`, written by `download_and_install`'s `finally` on any exit that is
  not a launched installer (declined prompt, failed launch, a raise). The
  helper leaves without a word; the keyboard's own toast reports the failure.

A parent that vanished without a marker counts as launched: the installer's
taskkill can land in the microseconds between the installer starting and the
marker being written, and a real crash costs only a pass through the later
waits, which end in a failure screen.

### 3. "Done" fired when the process existed, not when the window did

The helper called the launch done once an `alpha-osk.exe` process showed in the
process list, before its window was drawn. It now waits for the new keyboard to
say so: after `_apply_window_flags` has styled the window,
`keyboard_app._announce_when_painted` sets the named event
`Local\AlphaOSK.KeyboardShown` on the **first frame swap** (with a 3 s fallback
timer for a window restored minimized, which renders none). The keyboard
*creates* the event (manual-reset, handle kept for the process's life); the
helper only *opens* it for `SYNCHRONIZE` each tick until it exists. Reversed,
the helper would ask for write access to an object the keyboard may have
created with a higher integrity label, and a lower-integrity opener is refused
write. This also covers the installer's own explorer fallback: whichever
keyboard comes up first, the event fires. If the event is already set when the
helper reaches *Starting*, it launches nothing.

The headless fallback (Qt unavailable) still confirms by process existence: it
has no screen for "visible" to be about.

### 4. The screen itself

`UpdateFlow` is the state machine, pure and Qt-free (the clock and every probe
are injected, so the tests drive it with a fake clock): *Approve* -> *Closing
the keyboard* -> *Installing Alpha-OSK x.y.z* -> *Starting the keyboard* ->
*Done* (800 ms), with an indeterminate bar. The window:

* **opens at once**, centred on the keyboard it replaces: the parent passes
  `--anchor-rect x,y,w,h` (physical pixels from `GetWindowRect`, read on the Qt
  thread in `KeyboardBridge.installUpdate`), and the helper centres on that
  rectangle's own monitor work area, clamped inside it
  (`centred_position`, `windows_window.monitor_work_area_at`). It is in physical
  pixels on both ends because both processes are per-monitor DPI aware and Qt's
  logical coordinates disagree across mixed-scale monitors. No anchor (a
  minimized keyboard) means the primary screen.
* has **no close or hide control while working**, and ignores `WM_CLOSE`;
* is a frameless tool window that **never takes focus** (`WS_EX_NOACTIVATE` via
  `windows_window.apply_extended_styles`) and, from the installer's launch on
  (not while the UAC prompt is up, see section 6), re-asserts the topmost band
  every second (`set_window_band`), so the installer's windows cannot bury it;
* ends the event loop with `app.exit(0)`, **not `quit()`**: Qt 6's `quit()`
  first sends a close event to every window and is abandoned if one ignores it,
  and this window ignores them all on purpose. (This is why the first offscreen
  test hung: the old splash survived because its `closeEvent` hid the window
  instead.)
* **a failure stays up until the user acts.** The message names what went wrong
  and the buttons are large (64 and 56 px tall): **Start Alpha-OSK** (launched
  through `explorer.exe`, as `_launch_command` does, so UIAccess works),
  **Open log folder** (`CREATE_NO_WINDOW`; it holds `alpha-osk.log` and
  `relauncher.log`) and **Close**. The 300 s ceiling ends on this screen, never
  a silent exit. An exception inside a probe is shown the same way rather than
  freezing the screen. **The one thing that clears it is the keyboard turning
  up anyway**: once the old keyboard is known to be gone, a failure screen keeps
  looking for the new keyboard's event and finishes with Done when it is set
  (the installer's own explorer fallback, a slow first start), so it never sits
  topmost over a working keyboard saying it did not start. Before the old
  keyboard is gone its own announcement is still set, so a failure from the
  approval or closing phase is never cleared this way.
* **a changed mtime is not a finished exe.** While NSIS writes `alpha-osk.exe`
  its mtime is already the write time and its size non-zero; the build stamp
  lands only when the data is in. A 4 Hz poll inside that write would launch a
  half-written image through Explorer, which answers with a modal error box. So
  `_new_exe_looks_fresh` also refuses a file another handle still holds open for
  writing (`_file_is_open_for_writing`: a `CreateFileW` that shares only reading
  fails with a sharing violation exactly then). `alpha-osk.exe` is the last file
  the generated script extracts (`sorted(rglob)` puts `_internal\` first, and
  `alpha-osk-relauncher.exe` sorts before it), so a closed, changed exe means
  the whole bundle is in place.

Exit codes: 2 parent never closed, 3 new exe never appeared, 4 launch failed or
no window within `_KEYBOARD_SHOWN_TIMEOUT_S` (60 s), 5 cancelled, 6 never
approved.

### 5. The window can be moved

For a user who cannot hold a precise drag, the update window has the
keyboard's two ways to move, both in physical pixels
(`src/update_window_move.py` is the pure half: `WindowMover`, `clamp_to_desktop`).

* **Drag**: press on the body, move, release.
* **Carry**: the always-visible **Move this window** button (48 px tall) picks
  the window up; it then follows the pointer with no button held (a 16 ms timer
  reads `GetCursorPos`), a **left click puts it down**, a **right click puts it
  back** where it was. A child overlay covers the window while it is carried, so
  the putting-down click cannot land on a button. This is `qml/Main.qml`'s
  `windowMoveOverlay` semantics, with one difference: the window goes to
  `grab_window + (cursor - grab_cursor)` computed from the absolute cursor, so
  there is nothing to drift, and the pointer always stays on the window (the
  click that puts it down always lands on it). The clamp is applied to that
  unclamped position for display only and never fed back, the same rule the
  keyboard states for its snapped value.
* The clamp is the **whole virtual desktop** (every monitor, so a monitor left
  of the primary is reachable), and a window whose centre fell in a gap of an
  L-shaped arrangement is pulled onto the nearest monitor.
* Once moved, the failure screen (which is taller) grows in place and is only
  kept on the desktop, rather than being re-centred over the user's choice.
* It still never takes focus and still has no close control while working.

### 6. Not topmost while the UAC prompt is up

`UpdateFlow.wants_topmost` is false in *Approve* and true from *Closing* on (and
on a failure). With the consent UI on the secure desktop nothing of ours is
visible anyway; without it a topmost window could sit over the dialog the user
has to answer. The band is managed through Win32 only (`apply_extended_styles`
at start, `set_window_band` on the phase change); the window carries no
`WindowStaysOnTopHint`, since the band changes with the phase. In *Approve* the
window is therefore behind the keyboard (which is in the UIAccess band), so it
is first seen when the installer launches. It is the price of not covering a
consent prompt.

### 7. Start Alpha-OSK waits for a running installer

The failure timeout can be shorter than a slow install, and the screen then
offers **Start Alpha-OSK**. Pressing it while the installer is still going would
launch the old exe, or a half-written new one, mid-install. The helper is told
the installer's image name (`--installer-image`, `Alpha-OSK-Setup-<ver>.exe`,
the asset name) and `installer_busy` is true while that process is alive *or*
the target exe is still open for writing. `UpdateFlow.request_start()` then
refuses, says "The installer is still running. The keyboard starts when it
finishes.", remembers the press, and `step()` raises `launch_requested` once the
installer is gone. An unreadable process list counts as not busy: this probe
only ever holds something back, and must never block the user for good.

### 8. Staging, the sweep, and the cost of an update

**Staging copies only what the helper needs.** The whole bundle (250 MB, 2,968
files) used to be copied to `%TEMP%` before the UAC prompt: 1.5 s warm, 6.8 s
cold (the verifier's figure). `alpha-osk.spec` now writes
`_internal/relauncher-files.txt` from the **helper's own PyInstaller
analysis** (its binaries and data, the complete answer to "what does this exe
need to start"), minus the Qt families it provably does not use (QML and Quick,
Pdf, the on-screen-keyboard module, Network and its plugins, software OpenGL,
touch input): 191 files, 81 MB. `update_stage.stage_bundle` copies that list;
no list, an entry that could leave the bundle, a listed file that is missing or
a list without the helper exe all fall back to the whole bundle, so the worst a
bad list costs is the old speed. The copy starts on a worker thread when the
download starts (`updater._begin_staging` / `_StagingJob`, joined at the spawn,
removed if the download or the signature fails), so it is off the critical path
altogether.

**The list is proved at build time, never trusted.**
`build.py::verify_helper_stage_runs` stages the list into a scratch directory
with the production code and runs the staged helper with `--self-test`
(`run_self_test`: forces Qt's offscreen platform, builds and paints the real
widget, loads the `qwindows` and Windows-style plugins the offscreen platform
cannot reach, touches the ctypes helpers, reports through a file), with the
environment scrubbed to the system directory so a DLL on the builder's PATH
cannot make an incomplete stage pass. It fails the build on a missing list, a
failing self-test or a timeout. Removing `Qt6Widgets.dll` or `qwindows.dll`
from a stage makes it fail with a named reason.

**Never launch a frozen bundle on the interactive desktop to test it.** A stage
that cannot start does not fail quietly: PyInstaller's bootloader raises a modal
"Failed to load Python DLL" `MessageBox`, offscreen Qt cannot prevent it (it is
the bootloader's, before Python exists), and it waits for a click. The build
check therefore runs the staged helper on a **desktop created for it**
(`build/windows/hidden_desktop.py`: `CreateDesktopW`, `CreateProcessW` with
`lpDesktop`, kill by the pid it started on timeout, `CloseDesktop`); it raises
rather than falling back to the visible desktop. `tests/test_hidden_desktop.py`
pins that the child really is on the private desktop, and that nothing in
`verify_helper_stage_runs` uses `subprocess`.

**The sweep never touches a live helper.** `update_stage.purge_stale_stages`
skips a stage whose `helper.lock` is still held (the helper holds it open
exclusively for as long as it runs, and the OS drops it however the process
dies, which a pid in a file cannot offer) and any stage changed in the last 15
minutes (the gap before the helper takes its lock, and a quick retry). Before,
`rmtree(ignore_errors=True)` deleted every unmapped file of a still-running
helper, including its `installer-launched` marker.

**The fixed waits.** The pre-install toast no longer sleeps 1.8 s; it gets 0.3 s
to paint and the launch then waits for the helper to write `ui-shown` after its
first paint (ceiling 3 s, `_RelauncherHandle.wait_until_visible`), so the update
screen is on screen before the keyboard goes away without a fixed delay. The
helper's 5 s pause after the keyboard closes is gone whenever it has the exe
mtime snapshot (the readiness rule is exact and `alpha-osk.exe` is extracted
last), and the "Done" dwell is 400 ms (the new keyboard is already painted and
this screen is topmost over part of it).

| Phase, click Install to keyboard up | Before | After | Basis |
|---|---|---|---|
| Download (about 85 MB) | link speed | link speed | unchanged |
| Stage copy | 1.5 s warm / 6.8 s cold, after the download | 0.13 s warm, overlapped with the download | measured warm (0.12-0.13 s subset vs 1.47-1.48 s full, 81 MB vs 249 MB); cold subset estimated at a third of 6.8 s; the cold figure before is the verifier's |
| Signature check (PowerShell) | not measured | unchanged | not measured |
| Toast dwell, then wait for the helper window | 1.8 s fixed | about 0.3-0.5 s (0.3 s toast, helper first paint 0.12 s warm / 0.41 s cold from spawn) | first paint measured on the offscreen platform, so a real window is estimated a little slower |
| UAC | the user | the user | unchanged |
| Installer closes the keyboard (`taskkill`, 200 ms polls) | under 1 s to a few seconds | unchanged | estimated; PR #180 makes the keyboard quit at once |
| Helper pause after the keyboard closes | 5 s, overlapping the install | 0 | read from the code; it only cost time when the install ended inside 5 s of the kill |
| Uninstall old, extract 250 MB, write exe last | dominates | unchanged | not measured (no installer was run) |
| Readiness poll | 250 ms ticks | unchanged | read from the code |
| Launch via Explorer, keyboard startup to `KeyboardShown` | seconds | unchanged | not measured |
| "Done" dwell | 800 ms | 400 ms | read from the code |

### Not verified without a real signed build

Checked on 2026-10-06 against a real **unsigned** PyInstaller build of this
spec, with the helper staged and spawned by the real `_spawn_relauncher` from a
throwaway parent process: both exes land beside one `_internal` (2,968 files,
byte-for-byte the same file set as a single-exe build of the old spec; the
bundle grows by the helper's 1.8 MB exe and nothing else); the embedded
manifests read back `uiAccess="true"` for `alpha-osk.exe` and `"false"` for the
helper; the version blocks read `Alpha-OSK` and `Alpha-OSK Updater`. The staged
helper starts from `%TEMP%` (no WinError 740), its window is up about half a
second after spawn with `WS_EX_NOACTIVATE`, `WS_EX_TOPMOST` and
`WS_EX_TOOLWINDOW`, never takes the foreground, and lands exactly where
`centred_position` puts it on a 150% display; the cancel marker ends it with
code 5 in 0.2 s; installer-launched, parent killed, an exe held open for writing
(stays on Installing), then the event set and the file closed ends in Done,
code 0 and the handoff written; a parent left alive ends on the failure screen
after 60 s; and a failure after the parent died is cleared by the event (code
0). Copying the bundle into the stage took 6.8 s cold and 1.5 s warm, before the
UAC prompt appears.

Still open after that pass, each needing one run of a signed installer: the
signed helper starting from `%TEMP%` (the signature is not expected to matter,
since it requests no UIAccess); the cross-process event when the setter is the
real UIAccess keyboard rather than a medium-integrity test process; placement
on a mixed-DPI multi-monitor setup; the failure screen's buttons; and that the
screen survives the installer's taskkill, its silent install and the old
uninstaller. Also unverified for the 2026-10-06 changes (sections 5 to 8): the
window's real (non-offscreen) first-paint time, the carry and drag on a real
window server (the offscreen tests drive the pointer and the Win32 calls through
fakes), the band change at the installer's launch, Start refusing during a real
install, and the whole-update wall clock, since no installer was run. The
staged helper itself was run only on the offscreen platform and on a hidden
desktop. The spec's executable shape, the manifest guards, the marker and
event protocol, the state machine and the window (offscreen,
in a child process) are covered by tests.

Pinned by `tests/test_update_relauncher.py` (`UpdateFlow`, placement, the
headless approval wait, the window offscreen), `tests/test_updater.py`
(`TestRelauncherSpawn`, `TestTheHelperIsToldWhatHappened`),
`tests/test_update_signals.py`, `tests/test_update_stage.py`,
`tests/test_update_window_move.py`, `tests/test_update_relauncher_window.py`,
`tests/test_hidden_desktop.py`, `tests/test_helper_stage_build.py`,
`tests/test_keyboard_app.py`
(`TestTheKeyboardAnnouncesItsWindow`), `tests/test_windows_uiaccess_manifest.py`
(the spec's two EXEs, both manifest guards, signing coverage) and
`tests/test_windows_installer.py` (the helper is installed and removed, and no
image name the installer matches can reach it).

## Auto-Update (moved from CLAUDE.md)

Items moved from the CLAUDE.md *Auto-Update* section that the sections above did not already carry.

- The source repo `owenpkent/alpha-osk` was private until 2026-05-16. The releases-repo split was originally a private/public boundary, and is now preserved because the pinned updater URL relies on the releases repo being its own canonical source of truth.
- Version source of truth is `src/__version__.py`. The release-asset filename must match `Alpha-OSK-Setup-{version}.exe` exactly; the updater rejects anything else.
- User-facing toggle: *Settings -> Data & Privacy -> Updates -> "Check for updates on startup"*, persisted as `appSettings.savedAutoCheckUpdates`.
- `_ps_single_quote_escape` fixed a real bug: a Windows username containing an apostrophe (`%TEMP%` paths embed it) broke the single-quoted PowerShell literal built from the exe path. It failed closed, so it was not exploitable, but it silently and permanently disabled auto-update for that user.
- The install directory is the currently-running frozen exe's own parent directory, or the `%ProgramFiles%\Alpha-OSK` default when not frozen. NSIS requires `/D=` last on the command line and unquoted even when the path has spaces; do not reorder or requote.
