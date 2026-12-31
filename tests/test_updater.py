"""Tests for the auto-updater — focused on the security boundary.

The updater's job is to refuse to install anything that isn't a real,
signed Alpha-OSK release.  These tests pin the refusal paths: anything
that lets a downgrade, off-host download, or unsigned installer through
is a regression that ships arbitrary code on every user's machine.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import json
import os
import subprocess
import sys
import time
import urllib.error
from pathlib import Path
from unittest import mock

import pytest

from src import updater
from src.updater import (
    EV_CERT_SHA1_THUMBPRINT,
    GITHUB_API_URL,
    UpdateInfo,
    _file_version_matches,
    _install_target_dir,
    _is_safe_download_url,
    _parse_version,
    _ps_single_quote_escape,
    _sanitize_notes,
    check_for_update,
    is_newer,
)
from tests.test_signer_identity import EV_OID, OUR_POLICIES, OUR_SUBJECT, OV_OID, _ours

# Captured before the autouse guard in conftest.py replaces it, so the
# flag assertions below can inspect what would really be launched.
_REAL_SPAWN_RELAUNCHER = updater._spawn_relauncher


class TestVersionComparison:
    """Strict semver — string compare would let 1.0.10 lose to 1.0.2."""

    def test_basic_newer(self):
        assert is_newer("1.0.3", "1.0.2")

    def test_basic_older(self):
        assert not is_newer("1.0.1", "1.0.2")

    def test_equal_is_not_newer(self):
        assert not is_newer("1.0.2", "1.0.2")

    def test_double_digit_patch_beats_single_digit(self):
        # The classic string-sort bug — "1.0.10" sorts before "1.0.2"
        # lexicographically.  Must compare numerically.
        assert is_newer("1.0.10", "1.0.2")

    def test_major_bump(self):
        assert is_newer("2.0.0", "1.99.99")

    def test_v_prefix_accepted(self):
        assert is_newer("v1.0.3", "1.0.2")
        assert is_newer("V1.0.3", "1.0.2")

    def test_prerelease_tag_refused(self):
        # Refusing pre-release tags blocks attackers from publishing
        # "1.0.3-evil" and having it satisfy a "newer than 1.0.2" check.
        assert not is_newer("1.0.3-rc1", "1.0.2")
        assert not is_newer("1.0.3+meta", "1.0.2")

    def test_garbage_tag_refused(self):
        assert not is_newer("definitely-not-a-version", "1.0.2")
        assert not is_newer("", "1.0.2")
        assert not is_newer("../../etc/passwd", "1.0.2")

    def test_garbage_baseline_refused(self):
        # A corrupted current-version string must not be treated as 0.0.0
        # (which would let any release "upgrade" us).  Refuse instead.
        assert not is_newer("1.0.3", "garbage")

    def test_parse_strips_only_leading_v(self):
        assert _parse_version("v1.2.3") == (1, 2, 3)
        assert _parse_version("1.2.3") == (1, 2, 3)
        assert _parse_version("1.2") is None
        assert _parse_version("1.2.3.4") is None


class TestDownloadUrlWhitelist:
    """Off-whitelist URLs must be rejected, even with valid HTTPS."""

    def test_github_com_allowed(self):
        assert _is_safe_download_url(
            "https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe"
        )

    def test_github_cdn_allowed(self):
        # Both historical and current CDN hostnames are accepted —
        # GitHub redirects release-asset downloads to the latter today
        # but older URLs / mirrors still use the former.
        assert _is_safe_download_url("https://objects.githubusercontent.com/foo/bar.exe")
        assert _is_safe_download_url(
            "https://release-assets.githubusercontent.com/github-production-release-asset/foo?sig=abc"
        )

    def test_attacker_host_rejected(self):
        assert not _is_safe_download_url("https://evil.example.com/setup.exe")

    def test_subdomain_attack_rejected(self):
        # An attacker registers github.com.evil.example to fool a naive
        # endswith check.  Hostname comparison is exact.
        assert not _is_safe_download_url("https://github.com.evil.example/setup.exe")
        assert not _is_safe_download_url("https://evil-github.com/setup.exe")

    def test_http_rejected(self):
        # No plaintext, even to GitHub.
        assert not _is_safe_download_url(
            "http://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe"
        )

    def test_other_schemes_rejected(self):
        assert not _is_safe_download_url("file:///C:/Windows/System32/calc.exe")
        assert not _is_safe_download_url("ftp://github.com/setup.exe")

    def test_garbage_url_rejected(self):
        assert not _is_safe_download_url("not a url at all")
        assert not _is_safe_download_url("")


class TestTheReleasesRepoOwnerMove:
    """The releases repo moved from the ``okstudio1`` org to ``owenpkent``
    on 2026-08-17, and every build through v1.2.2 is pinned to the old
    URL for good.  Those installs survive on GitHub's transfer redirect,
    which lands them on release JSON whose asset URLs carry the *new*
    owner.  Both halves of that are asserted here because both are easy
    to break while looking like a tightening.
    """

    def test_an_asset_under_a_different_owner_is_still_accepted(self):
        # The property that keeps pre-v1.2.3 installs updating: the
        # whitelist is host-scoped, so a client pinned to the okstudio1
        # endpoint accepts the owenpkent asset it is redirected to.
        # Growing a path or owner check here would reject exactly the
        # installs the redirect exists to serve.
        assert _is_safe_download_url(
            "https://github.com/okstudio1/alpha-osk-releases/releases/download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe"
        )
        assert _is_safe_download_url(
            "https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.2.3/Alpha-OSK-Setup-1.2.3.exe"
        )

    def test_the_host_check_is_what_does_the_rejecting(self):
        # The inverse, so "accept any path" can't pass as the fix above:
        # an attacker-owned path on an attacker-owned host is still out.
        assert not _is_safe_download_url(
            "https://evil.example.com/owenpkent/alpha-osk-releases/releases/download/v9.9.9/Alpha-OSK-Setup-9.9.9.exe"
        )

    def test_new_builds_point_at_the_current_owner(self):
        # A revert to the org URL would still work (via the redirect)
        # right up until the name is reclaimed, so nothing else in the
        # suite would notice it.
        assert GITHUB_API_URL == (
            "https://api.github.com/repos/owenpkent/alpha-osk-releases/releases/latest"
        )


class TestNotesSanitisation:
    """Release notes flow into QML; control chars and excess length out."""

    def test_strips_control_chars(self):
        assert _sanitize_notes("hello\x00world\x01") == "helloworld"

    def test_preserves_newlines_and_tabs(self):
        assert _sanitize_notes("line1\nline2\tcol") == "line1\nline2\tcol"

    def test_caps_length(self):
        big = "x" * 5000
        out = _sanitize_notes(big)
        assert len(out) <= updater._MAX_NOTES_LENGTH + 1  # +1 for ellipsis

    def test_non_string_safe(self):
        assert _sanitize_notes(None) == ""
        assert _sanitize_notes(123) == ""


# ---------------------------------------------------------------------------
#  check_for_update
# ---------------------------------------------------------------------------


def _api_response(tag: str, asset_name: str, asset_url: str, notes: str = "release notes") -> bytes:
    return json.dumps(
        {
            "tag_name": tag,
            "body": notes,
            "assets": [
                {"name": asset_name, "browser_download_url": asset_url},
            ],
        }
    ).encode()


@pytest.fixture
def mock_urlopen():
    with mock.patch("src.updater.urllib.request.urlopen") as m:
        yield m


def _stub_response(body: bytes, headers: dict | None = None):
    """Build a context-manager mock that mimics urlopen()'s return."""
    cm = mock.MagicMock()
    cm.__enter__.return_value.read.return_value = body
    cm.__enter__.return_value.headers = headers or {}
    return cm


class TestCheckForUpdate:
    def test_returns_info_for_genuine_newer_release(self, mock_urlopen):
        mock_urlopen.return_value = _stub_response(
            _api_response(
                tag="v1.0.3",
                asset_name="Alpha-OSK-Setup-1.0.3.exe",
                asset_url="https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe",
            )
        )
        info = check_for_update(current_version="1.0.2")
        assert info is not None
        assert info.version == "1.0.3"
        assert info.asset_name == "Alpha-OSK-Setup-1.0.3.exe"

    def test_returns_none_when_already_latest(self, mock_urlopen):
        mock_urlopen.return_value = _stub_response(
            _api_response(
                tag="v1.0.2",
                asset_name="Alpha-OSK-Setup-1.0.2.exe",
                asset_url="https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.2/Alpha-OSK-Setup-1.0.2.exe",
            )
        )
        assert check_for_update(current_version="1.0.2") is None

    def test_returns_none_on_downgrade_attempt(self, mock_urlopen):
        # Server claims latest is older than us.  Do not "update" backwards.
        mock_urlopen.return_value = _stub_response(
            _api_response(
                tag="v1.0.0",
                asset_name="Alpha-OSK-Setup-1.0.0.exe",
                asset_url="https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.0/Alpha-OSK-Setup-1.0.0.exe",
            )
        )
        assert check_for_update(current_version="1.0.2") is None

    def test_rejects_off_host_asset(self, mock_urlopen):
        # Newer version, but the download URL points off-whitelist.
        mock_urlopen.return_value = _stub_response(
            _api_response(
                tag="v1.0.3",
                asset_name="Alpha-OSK-Setup-1.0.3.exe",
                asset_url="https://evil.example.com/Alpha-OSK-Setup-1.0.3.exe",
            )
        )
        assert check_for_update(current_version="1.0.2") is None

    def test_rejects_misnamed_asset(self, mock_urlopen):
        # Right tag, wrong filename — could be a sneaky asset upload.
        mock_urlopen.return_value = _stub_response(
            _api_response(
                tag="v1.0.3",
                asset_name="totally-legit.exe",
                asset_url="https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.3/totally-legit.exe",
            )
        )
        assert check_for_update(current_version="1.0.2") is None

    def test_rejects_pre_release_tag(self, mock_urlopen):
        mock_urlopen.return_value = _stub_response(
            _api_response(
                tag="v1.0.3-evil",
                asset_name="Alpha-OSK-Setup-1.0.3.exe",
                asset_url="https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe",
            )
        )
        assert check_for_update(current_version="1.0.2") is None

    def test_network_error_returns_none(self, mock_urlopen):
        import urllib.error

        mock_urlopen.side_effect = urllib.error.URLError("nope")
        assert check_for_update(current_version="1.0.2") is None

    def test_malformed_json_returns_none(self, mock_urlopen):
        mock_urlopen.return_value = _stub_response(b"not json {{{{")
        assert check_for_update(current_version="1.0.2") is None

    def test_oversized_response_refused(self, mock_urlopen):
        # API responses larger than 1 MB are dropped — defensive cap so
        # a poisoned response can't burn memory parsing JSON.
        big = b"{" + (b'"x":"y",' * 200_000) + b'"end":1}'
        assert len(big) > updater._MAX_API_RESPONSE_BYTES
        mock_urlopen.return_value = _stub_response(big)
        assert check_for_update(current_version="1.0.2") is None

    def test_refuses_non_github_api_url(self, mock_urlopen):
        # The api_url itself is checked — passing in an attacker URL
        # short-circuits before we even touch the network.
        result = check_for_update(
            current_version="1.0.2",
            api_url="https://evil.example.com/releases/latest",
        )
        assert result is None
        mock_urlopen.assert_not_called()

    def test_refuses_other_github_repo(self, mock_urlopen):
        # The api_url prefix is pinned to our specific releases repo.
        # An attacker who could substitute the URL but only to another
        # *github.com* repo would otherwise be able to swap the upgrade
        # source for one they control.
        result = check_for_update(
            current_version="1.0.2",
            api_url="https://api.github.com/repos/attacker/alpha-osk-releases/releases/latest",
        )
        assert result is None
        mock_urlopen.assert_not_called()


def _release(version: str, **extra: object) -> dict:
    """One release record, as the Releases API lists it."""
    name = f"Alpha-OSK-Setup-{version}.exe"
    record: dict = {
        "tag_name": f"v{version}",
        "body": f"notes for {version}",
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "name": name,
                "browser_download_url": "https://github.com/owenpkent/alpha-osk-releases"
                f"/releases/download/v{version}/{name}",
            }
        ],
    }
    record.update(extra)
    return record


class TestTheReleaseListIsReadToo:
    """``releases/latest`` is parked on 2.0.1 for good: builds through 2.0.0
    read it alone and trust only the 2026 certificate, so it has to keep
    naming the last release signed with that. Every later release is
    published without the "latest" mark, and is found through the release
    list. The higher version of the two answers wins, and a list that
    cannot be read leaves the check exactly what it was."""

    @pytest.fixture
    def api(self, mock_urlopen):
        """Serve *latest* and *listed* at their own URLs; an exception is raised."""

        def _serve(latest: object, listed: object) -> list[str]:
            asked: list[str] = []

            def _open(request, timeout=None):
                asked.append(request.full_url)
                answer = latest if request.full_url == updater.GITHUB_API_URL else listed
                if isinstance(answer, Exception):
                    raise answer
                body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                return _stub_response(body)

            mock_urlopen.side_effect = _open
            return asked

        return _serve

    def test_both_urls_are_pinned_to_the_releases_repo(self):
        repo = "https://api.github.com/repos/owenpkent/alpha-osk-releases/releases"
        assert updater.GITHUB_API_URL == repo + "/latest"
        assert updater.GITHUB_RELEASES_URL == repo + "?per_page=10"

    def test_a_release_newer_than_latest_is_found_in_the_list(self, api):
        asked = api(_release("2.0.1"), [_release("2.0.3"), _release("2.0.2"), _release("2.0.1")])
        info = check_for_update(current_version="2.0.1")
        assert info is not None
        assert (info.version, info.asset_name) == ("2.0.3", "Alpha-OSK-Setup-2.0.3.exe")
        assert info.notes == "notes for 2.0.3"
        assert asked == [updater.GITHUB_API_URL, updater.GITHUB_RELEASES_URL]

    def test_the_list_order_does_not_decide(self, api):
        api(_release("2.0.1"), [_release("2.0.2"), _release("2.1.0"), _release("2.0.10")])
        assert check_for_update(current_version="2.0.1").version == "2.1.0"

    def test_an_older_build_still_takes_the_newest(self, api):
        """A 2.0.1 or later install that skipped releases goes straight to the top."""
        api(_release("2.0.1"), [_release("2.0.3"), _release("2.0.1")])
        assert check_for_update(current_version="2.0.0").version == "2.0.3"

    def test_nothing_newer_anywhere_is_no_update(self, api):
        api(_release("2.0.1"), [_release("2.0.1"), _release("2.0.0")])
        assert check_for_update(current_version="2.0.1") is None

    @pytest.mark.parametrize(
        "listed",
        [
            urllib.error.URLError("no route"),
            TimeoutError(),
            b"not json {{{{",
            {"message": "API rate limit exceeded"},
            ["v9.9.9", 7, None],
            [],
        ],
    )
    def test_a_list_that_cannot_be_used_leaves_latest_as_the_answer(self, api, listed):
        api(_release("2.0.1"), listed)
        assert check_for_update(current_version="2.0.0").version == "2.0.1"
        assert check_for_update(current_version="2.0.1") is None

    def test_an_oversized_list_is_ignored(self, api):
        big = json.dumps([_release("9.9.9", body="x" * updater._MAX_LIST_RESPONSE_BYTES)])
        api(_release("2.0.1"), big.encode())
        assert check_for_update(current_version="2.0.0").version == "2.0.1"

    def test_a_response_cut_off_mid_body_is_one_more_failure(self, api):
        """``IncompleteRead`` is an HTTPException, not a URLError or an OSError.
        Either request may end that way without costing the other's answer."""
        cut = http.client.IncompleteRead(b"[{")
        api(_release("2.0.1"), cut)
        assert check_for_update(current_version="2.0.0").version == "2.0.1"
        asked = api(cut, [_release("2.0.2")])
        assert check_for_update(current_version="2.0.1").version == "2.0.2"
        assert asked == [updater.GITHUB_API_URL, updater.GITHUB_RELEASES_URL]
        api(cut, cut)
        assert check_for_update(current_version="2.0.0") is None

    def test_latest_failing_does_not_cost_the_list_its_answer(self, api):
        api(urllib.error.URLError("no route"), [_release("2.0.2")])
        assert check_for_update(current_version="2.0.1").version == "2.0.2"

    @pytest.mark.parametrize("flag", ["draft", "prerelease"])
    def test_a_draft_or_a_pre_release_is_never_offered(self, api, flag):
        api(_release("2.0.1"), [_release("2.0.3", **{flag: True}), _release("2.0.2")])
        assert check_for_update(current_version="2.0.1").version == "2.0.2"

    def test_a_listed_release_is_vetted_like_latest(self, api):
        evil = _release("2.0.5")
        evil["assets"][0]["browser_download_url"] = "https://evil.example.com/x.exe"
        misnamed = _release("2.0.4")
        misnamed["assets"][0]["name"] = "Alpha-OSK-Setup-2.0.4-evil.exe"
        odd_tag = _release("2.0.2", tag_name="v2.0.6-rc1")
        api(_release("2.0.1"), [evil, misnamed, odd_tag, _release("2.0.2")])
        assert check_for_update(current_version="2.0.1").version == "2.0.2"

    def test_a_tie_keeps_the_latest_record(self, api):
        api(_release("2.0.2", body="from latest"), [_release("2.0.2", body="from the list")])
        assert check_for_update(current_version="2.0.1").notes == "from latest"


# ---------------------------------------------------------------------------
#  Signature verification
# ---------------------------------------------------------------------------


class TestAnUnfinishedUploadIsNotAnUpdate:
    """A failed upload leaves the installer's name on the release with no
    bytes behind it (GitHub: state ``starter``, size 0). Taken as the
    update it would fail its signature check on every launch and hide
    the older release that does install."""

    @staticmethod
    def _with_installer(version: str, **fields: object) -> dict:
        record = _release(version)
        record["assets"][0].update({"state": "uploaded", "size": 95420416})
        record["assets"][0].update(fields)
        return record

    @pytest.mark.parametrize(
        "unfinished",
        [
            {"state": "starter", "size": 0},
            {"state": "open"},
            {"size": 0},
            {"size": -1},
            {"size": "95420416"},
            {"size": True},
        ],
    )
    def test_the_next_release_down_is_offered_instead(self, unfinished):
        records = [self._with_installer("2.0.3", **unfinished), self._with_installer("2.0.2")]
        found = [updater._vet_release(record, "2.0.1") for record in records]
        assert found[0] is None
        assert found[1] is not None and found[1].version == "2.0.2"

    def test_the_same_release_is_offered_once_its_upload_has_finished(self):
        found = updater._vet_release(self._with_installer("2.0.3"), "2.0.1")
        assert found is not None and found.version == "2.0.3"

    def test_an_asset_that_does_not_say_is_not_refused_for_it(self):
        # No state and no size, which is how every earlier fixture here
        # was written. Absence is not evidence of a failed upload.
        found = updater._vet_release(_release("2.0.3"), "2.0.1")
        assert found is not None and found.version == "2.0.3"


def _shared_cases() -> list:
    path = Path(__file__).parent / "data" / "release_selection_cases.json"
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


class TestTheSiteAndTheUpdaterChooseTheSameRelease:
    """Two programs choose a release by the same rules: this updater and
    the website's download buttons. ``tests/data/release_selection_cases.json``
    is those rules as cases, and the same file, byte for byte, runs
    against the site's script in ``owenpkent/alpha-osk-website``
    (``tests/release-selection-cases.json``). A case that has to change
    here has to change there in the same sitting."""

    @pytest.mark.parametrize("case", _shared_cases(), ids=lambda case: case["name"])
    def test_the_case(self, case, mock_urlopen):
        def _open(request, timeout=None):
            answer = case["latest"] if request.full_url == updater.GITHUB_API_URL else case["list"]
            if answer is None:
                raise urllib.error.URLError("this request failed")
            return _stub_response(json.dumps(answer).encode())

        mock_urlopen.side_effect = _open
        # Asked as 1.0.0, so "newer than the one asking" never decides a case.
        info = check_for_update(current_version="1.0.0")
        assert (info.version if info is not None else None) == case["offered"]

    def test_the_file_says_where_its_twin_lives(self):
        path = Path(__file__).parent / "data" / "release_selection_cases.json"
        about = " ".join(json.loads(path.read_text(encoding="utf-8"))["about"])
        assert "tests/release-selection-cases.json" in about
        assert "owenpkent/alpha-osk-website" in about


class TestSignatureVerification:
    """The Authenticode pin is the last line of defence, so pin
    Status==Valid AND the exact thumbprint AND the publisher CN AND
    (see TestEmbeddedVersionPin below) the exe's own embedded
    version."""

    EXPECTED_VERSION = "1.0.3"

    def _ps_output(
        self, status: str, thumbprint: str, cn: str, file_version: str = "1.0.3.0"
    ) -> str:
        return f"{status}|{thumbprint}|{cn}|{file_version}|||False\n"

    @pytest.fixture
    def fake_exe(self, tmp_path):
        p = tmp_path / "installer.exe"
        p.write_bytes(b"MZ\x90\x00")  # bare PE-ish header; content irrelevant
        return p

    def _patch_run(self, monkeypatch, stdout: str, returncode: int = 0):
        def _fake_run(*args, **kwargs):
            return mock.Mock(stdout=stdout, stderr="", returncode=returncode)

        monkeypatch.setattr(updater.subprocess, "run", _fake_run)

    def test_accepts_valid_pinned_signature(self, monkeypatch, fake_exe):
        monkeypatch.setattr(updater.sys, "platform", "win32")
        self._patch_run(
            monkeypatch, self._ps_output("Valid", EV_CERT_SHA1_THUMBPRINT.upper(), "OK Studio Inc.")
        )
        assert updater._verify_signature(fake_exe, self.EXPECTED_VERSION) is True

    def test_rejects_wrong_thumbprint(self, monkeypatch, fake_exe):
        monkeypatch.setattr(updater.sys, "platform", "win32")
        self._patch_run(
            monkeypatch,
            self._ps_output(
                "Valid",
                "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
                "OK Studio Inc.",
            ),
        )
        assert updater._verify_signature(fake_exe, self.EXPECTED_VERSION) is False

    def test_rejects_wrong_signer_cn(self, monkeypatch, fake_exe):
        monkeypatch.setattr(updater.sys, "platform", "win32")
        self._patch_run(monkeypatch, self._ps_output("Valid", EV_CERT_SHA1_THUMBPRINT, "Evil Inc."))
        assert updater._verify_signature(fake_exe, self.EXPECTED_VERSION) is False

    def test_rejects_invalid_status(self, monkeypatch, fake_exe):
        monkeypatch.setattr(updater.sys, "platform", "win32")
        self._patch_run(
            monkeypatch, self._ps_output("HashMismatch", EV_CERT_SHA1_THUMBPRINT, "OK Studio Inc.")
        )
        assert updater._verify_signature(fake_exe, self.EXPECTED_VERSION) is False

    def test_rejects_unsigned(self, monkeypatch, fake_exe):
        monkeypatch.setattr(updater.sys, "platform", "win32")
        self._patch_run(monkeypatch, self._ps_output("NotSigned", "", "", ""))
        assert updater._verify_signature(fake_exe, self.EXPECTED_VERSION) is False

    def test_rejects_powershell_failure(self, monkeypatch, fake_exe):
        monkeypatch.setattr(updater.sys, "platform", "win32")
        self._patch_run(monkeypatch, "", returncode=1)
        assert updater._verify_signature(fake_exe, self.EXPECTED_VERSION) is False

    def test_rejects_on_non_windows(self, monkeypatch, fake_exe):
        monkeypatch.setattr(updater.sys, "platform", "linux")
        # Authenticode isn't a thing here — fail closed instead of
        # blindly running the .exe.
        assert updater._verify_signature(fake_exe, self.EXPECTED_VERSION) is False

    def test_rejects_missing_file(self, monkeypatch, tmp_path):
        monkeypatch.setattr(updater.sys, "platform", "win32")
        assert updater._verify_signature(tmp_path / "nope.exe", self.EXPECTED_VERSION) is False


class TestARenewedCertificateIsAccepted:
    """The pinned certificate expires on 2026-12-31. A build that accepts
    only its thumbprint refuses every update signed after the renewal, so a
    different thumbprint passes when the certificate is an EV one issued to
    the same registered company and chains to a machine-trusted root."""

    RENEWED = "ab" * 20

    @pytest.fixture
    def verify(self, monkeypatch, tmp_path):
        exe = tmp_path / "installer.exe"
        exe.write_bytes(b"MZ\x90\x00")
        monkeypatch.setattr(updater.sys, "platform", "win32")

        def _verify(
            *,
            status="Valid",
            subject=OUR_SUBJECT,
            policies=OUR_POLICIES,
            chain="True",
            version="1.0.3.0",
            cn="OK Studio Inc.",
        ):
            fields = [
                status,
                self.RENEWED.upper(),
                cn,
                version,
                base64.b64encode(subject).decode(),
                base64.b64encode(policies).decode(),
                chain,
            ]
            result = mock.Mock(stdout="|".join(fields) + "\n", stderr="", returncode=0)
            monkeypatch.setattr(updater.subprocess, "run", lambda *a, **k: result)
            return updater._verify_signature(exe, "1.0.3")

        return _verify

    def test_same_company_new_thumbprint(self, verify):
        assert verify() is True

    def test_another_company_is_refused(self, verify):
        assert verify(subject=OUR_SUBJECT.replace(b"7464649", b"7464648")) is False

    def test_a_certificate_that_is_not_ev_is_refused(self, verify):
        assert verify(policies=OUR_POLICIES.replace(EV_OID, OV_OID)) is False

    def test_a_root_only_this_user_trusts_is_refused(self, verify):
        assert verify(chain="False") is False

    def test_an_invalid_signature_is_refused(self, verify):
        assert verify(status="HashMismatch") is False

    def test_an_older_installer_is_still_refused(self, verify):
        assert verify(version="1.0.2.0") is False

    def test_garbage_fields_are_refused(self, verify):
        assert verify(subject=b"", policies=b"") is False
        assert verify(subject=b"\x30\x84\xff\xff\xff\xff") is False

    @pytest.mark.parametrize("name", ["OK Studio, Inc.", "OK STUDIO INC"])
    def test_a_ca_may_spell_the_name_its_own_way(self, verify, name):
        """The exact CN belongs to the pinned 2026 certificate only. A renewal
        is judged by the company registration, whatever build is judging."""
        assert verify(subject=_ours(cn=name), cn=name) is True


class TestThePinStaysOnThe2026Certificate:
    """A renewed certificate is recognised by ``_is_renewed_certificate``, in
    the release before the renewal and in every one after it. Moving the pin
    to the renewal would put it under the exact-CN rule in new builds only:
    a certificate the CA spelled "OK STUDIO INC" passed the release check
    from the previous build, and was then refused by every copy of the new
    one, which could never install the update after it."""

    def test_the_pin_is_not_moved_to_a_renewal(self):
        assert EV_CERT_SHA1_THUMBPRINT == "fc22b5221318f3f3f6b3eb2d969d7f99091557bf", (
            "EV_CERT_SHA1_THUMBPRINT names the 2026 certificate and does not rotate. "
            "A renewed certificate's thumbprint goes in build/windows/sign.py only: "
            "see 'Renewing the certificate' in docs/build/WINDOWS.md."
        )
        assert updater.EXPECTED_SIGNER_CN == "OK Studio Inc."


class TestPowerShellIsStartedWithItsOwnModules:
    """Started under PowerShell 7, the keyboard inherits a ``PSModulePath``
    that makes Windows PowerShell fail to load ``Get-AuthenticodeSignature``,
    and every update was refused."""

    def test_the_inherited_module_path_is_not_passed_on(self, monkeypatch, tmp_path):
        exe = tmp_path / "installer.exe"
        exe.write_bytes(b"MZ\x90\x00")
        monkeypatch.setattr(updater.sys, "platform", "win32")
        monkeypatch.setenv("PSModulePath", r"C:\Program Files\PowerShell\7\Modules")
        seen = {}

        def _fake_run(cmd, **kwargs):
            seen.update(kwargs["env"])
            return mock.Mock(
                stdout=f"Valid|{EV_CERT_SHA1_THUMBPRINT}|OK Studio Inc.|1.0.3.0|||False\n",
                stderr="",
                returncode=0,
            )

        monkeypatch.setattr(updater.subprocess, "run", _fake_run)
        assert updater._verify_signature(exe, "1.0.3") is True
        assert "PSMODULEPATH" not in {name.upper() for name in seen}
        # Everything else PowerShell needs to start is still there.
        assert "PATH" in {name.upper() for name in seen}


@pytest.mark.skipif(sys.platform != "win32", reason="runs the real PowerShell check")
class TestTheRealPowerShellCheck:
    """Runs the script itself, which every other test here replaces."""

    @pytest.fixture
    def run_on_explorer(self, monkeypatch):
        """Check explorer.exe for real; return the verdict and the script's fields."""
        real_run = subprocess.run

        def _run():
            fields = []

            def _spy(*args, **kwargs):
                result = real_run(*args, **kwargs)
                fields.extend(part.strip() for part in result.stdout.strip().split("|"))
                return result

            monkeypatch.setattr(updater.subprocess, "run", _spy)
            exe = Path(os.environ["SystemRoot"]) / "explorer.exe"
            return updater._verify_signature(exe, "1.0.3"), fields

        return _run

    def test_a_validly_signed_file_from_someone_else_is_refused(self, caplog):
        exe = Path(os.environ["SystemRoot"]) / "explorer.exe"
        with caplog.at_level("ERROR", logger="Updater"):
            assert updater._verify_signature(exe, "1.0.3") is False
        # Refused for who signed it: the script ran and the signature is good.
        assert "nor a renewal of it" in caplog.text
        assert "machine-trusted chain True" in caplog.text

    def test_the_pinned_certificate_skips_the_renewal_probe(
        self, run_on_explorer, monkeypatch, caplog
    ):
        """Building a chain can go to the network for a missing issuer, inside
        the one 30 second budget. That must never cost an update signed with
        the pinned certificate, so the script does not start it for one."""
        verdict, probed = run_on_explorer()
        assert verdict is False
        assert probed[0] == "Valid" and probed[4] and probed[6] == "True"

        # Now explorer's own signer is "the pinned certificate".
        monkeypatch.setattr(updater, "EV_CERT_SHA1_THUMBPRINT", probed[1].lower())
        with caplog.at_level("ERROR", logger="Updater"):
            verdict, pinned = run_on_explorer()
        assert verdict is False
        assert "Signer CN mismatch" in caplog.text
        assert pinned[:2] == probed[:2]
        assert pinned[4:] == ["", "", "False"]


class TestEmbeddedVersionPin:
    """FIX: the asset filename (`Alpha-OSK-Setup-{version}.exe`) is an
    asset *selector*, not a trust boundary. A genuinely-signed but
    OLDER installer re-served under a NEWER version's filename must be
    rejected even though its Authenticode signature is perfectly
    valid, or a compromised release-publish token (without any
    signing capability) could downgrade every user silently."""

    def _ps_output(self, status: str, thumbprint: str, cn: str, file_version: str) -> str:
        return f"{status}|{thumbprint}|{cn}|{file_version}|||False\n"

    @pytest.fixture
    def fake_exe(self, tmp_path):
        p = tmp_path / "installer.exe"
        p.write_bytes(b"MZ\x90\x00")
        return p

    def _patch_run(self, monkeypatch, stdout: str):
        monkeypatch.setattr(
            updater.subprocess,
            "run",
            lambda *a, **kw: mock.Mock(stdout=stdout, stderr="", returncode=0),
        )

    def test_rejects_genuinely_signed_older_installer(self, monkeypatch, fake_exe):
        # Valid signature, correct thumbprint, correct CN, but the exe
        # itself reports an older FileVersion than the release we asked
        # to install. Must fail closed even though everything else checks out.
        monkeypatch.setattr(updater.sys, "platform", "win32")
        self._patch_run(
            monkeypatch,
            self._ps_output("Valid", EV_CERT_SHA1_THUMBPRINT, "OK Studio Inc.", "1.0.2.0"),
        )
        assert updater._verify_signature(fake_exe, "1.0.3") is False

    def test_accepts_four_part_file_version_matching_first_three(self, monkeypatch, fake_exe):
        # Windows FileVersion is commonly four-part; our semver is three.
        # A matching build/revision suffix must not cause a false reject.
        monkeypatch.setattr(updater.sys, "platform", "win32")
        self._patch_run(
            monkeypatch,
            self._ps_output("Valid", EV_CERT_SHA1_THUMBPRINT, "OK Studio Inc.", "1.0.3.42"),
        )
        assert updater._verify_signature(fake_exe, "1.0.3") is True

    def test_rejects_unparseable_embedded_version(self, monkeypatch, fake_exe):
        monkeypatch.setattr(updater.sys, "platform", "win32")
        self._patch_run(
            monkeypatch,
            self._ps_output("Valid", EV_CERT_SHA1_THUMBPRINT, "OK Studio Inc.", ""),
        )
        assert updater._verify_signature(fake_exe, "1.0.3") is False


class TestFileVersionMatches:
    """Unit coverage for the three-vs-four-part comparison in isolation
    from the PowerShell plumbing."""

    def test_exact_three_part_match(self):
        assert _file_version_matches("1.0.3", "1.0.3") is True

    def test_four_part_matches_three_part_expected(self):
        assert _file_version_matches("1.0.3.0", "1.0.3") is True
        assert _file_version_matches("1.0.3.42", "1.0.3") is True

    def test_mismatched_version_rejected(self):
        assert _file_version_matches("1.0.2.0", "1.0.3") is False

    def test_garbage_file_version_rejected(self):
        assert _file_version_matches("not.a.version", "1.0.3") is False
        assert _file_version_matches("", "1.0.3") is False
        assert _file_version_matches("1.0", "1.0.3") is False


class TestPowerShellSingleQuoteEscaping:
    """FIX: a Windows username containing an apostrophe (O'Brien,
    D'Angelo) produces a %TEMP% path that terminates the single-quoted
    PowerShell literal `_verify_signature` builds early, which fails
    closed but permanently and silently disables auto-update for that
    user. The fix doubles embedded apostrophes."""

    def test_escape_doubles_embedded_apostrophe(self):
        assert _ps_single_quote_escape("O'Brien") == "O''Brien"
        assert _ps_single_quote_escape("plain/path") == "plain/path"
        assert _ps_single_quote_escape("a''b") == "a''''b"

    def test_verify_signature_escapes_apostrophe_in_path(self, monkeypatch, tmp_path):
        tricky_dir = tmp_path / "O'Brien"
        tricky_dir.mkdir()
        exe = tricky_dir / "installer.exe"
        exe.write_bytes(b"MZ\x90\x00")
        monkeypatch.setattr(updater.sys, "platform", "win32")

        captured: dict[str, str] = {}

        def _fake_run(cmd, **kwargs):
            captured["script"] = cmd[-1]
            return mock.Mock(
                stdout=f"Valid|{EV_CERT_SHA1_THUMBPRINT}|OK Studio Inc.|1.0.3.0|||False\n",
                stderr="",
                returncode=0,
            )

        monkeypatch.setattr(updater.subprocess, "run", _fake_run)
        assert updater._verify_signature(exe, "1.0.3") is True
        # The apostrophe must be doubled, not left to terminate the
        # single-quoted literal early. "O'Brien" (single apostrophe) is
        # not a substring of the correctly-escaped "O''Brien", so this
        # also catches a regression back to the unescaped form.
        assert "O''Brien" in captured["script"]
        assert "O'Brien" not in captured["script"]

    @pytest.mark.skipif(sys.platform != "win32", reason="requires real powershell.exe")
    def test_real_powershell_round_trips_apostrophe_path(self, tmp_path):
        # Prove the escaping is actually valid PowerShell syntax, not
        # just "looks right" in a Python f-string: round-trip through
        # the real interpreter the production code shells out to.
        tricky = str(tmp_path / "O'Brien's Files" / "installer.exe")
        escaped = _ps_single_quote_escape(tricky)
        script = f"Write-Output '{escaped}'"
        # The timeout guards a hang, not speed. A cold Windows PowerShell
        # start on a CI runner shared by four xdist workers has taken more
        # than 30 s, and that timeout once stranded a Dependabot security
        # fix whose auto-merge waited on this shard.
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == tricky


# ---------------------------------------------------------------------------
#  download_and_install
# ---------------------------------------------------------------------------


def _fake_download(url, dest, **kwargs):
    """Stand in for a successful download by creating the file.

    ``download_and_install`` pins the installer open across the whole
    check-then-exec sequence, so a stub that reports success without
    producing a file leaves nothing to pin and the install correctly
    refuses.  Producing the file is what a real download does anyway.

    Returns the SHA-256 of what it wrote, matching the real function's
    contract: the caller re-checks that digest once the file is pinned,
    so a stub returning a bool (or the wrong digest) aborts the install.
    """
    payload = b"MZ not a real installer"
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    Path(dest).write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


class TestDownloadAndInstall:
    def test_aborts_when_signature_check_fails(self, monkeypatch, tmp_path):
        # Stand up a successful download but a failing signature — the
        # installer must NOT be launched.
        info = UpdateInfo(
            version="1.0.3",
            download_url="https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe",
            asset_name="Alpha-OSK-Setup-1.0.3.exe",
            notes="",
        )
        monkeypatch.setattr(
            updater,
            "_download_with_cap",
            _fake_download,
        )
        monkeypatch.setattr(updater, "_verify_signature", lambda p, v: False)
        popen_calls = []
        monkeypatch.setattr(
            updater.subprocess,
            "Popen",
            lambda *a, **kw: popen_calls.append((a, kw)),
        )

        ok, err = updater.download_and_install(info)
        assert ok is False
        assert "signature" in err.lower(), f"error should name the failed step, got {err!r}"
        assert popen_calls == [], "installer must NOT launch on bad signature"

    def test_launches_only_after_signature_passes(self, monkeypatch, tmp_path):
        info = UpdateInfo(
            version="1.0.3",
            download_url="https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe",
            asset_name="Alpha-OSK-Setup-1.0.3.exe",
            notes="",
        )
        monkeypatch.setattr(
            updater,
            "_download_with_cap",
            _fake_download,
        )
        monkeypatch.setattr(updater, "_verify_signature", lambda p, v: True)
        launch_calls = []

        def fake_launch(dest):
            launch_calls.append(dest)
            return True, ""

        monkeypatch.setattr(updater, "_launch_installer", fake_launch)

        ok, err = updater.download_and_install(info)
        assert ok is True
        assert err == ""
        assert len(launch_calls) == 1
        # The launch helper receives the path to the downloaded asset.
        assert str(launch_calls[0]).endswith(info.asset_name)

    def test_propagates_launch_failure(self, monkeypatch):
        info = UpdateInfo(
            version="1.0.3",
            download_url="https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe",
            asset_name="Alpha-OSK-Setup-1.0.3.exe",
            notes="",
        )
        monkeypatch.setattr(updater, "_download_with_cap", _fake_download)
        monkeypatch.setattr(updater, "_verify_signature", lambda p, v: True)
        # Simulate the user declining the UAC prompt.
        monkeypatch.setattr(
            updater,
            "_launch_installer",
            lambda dest: (False, "Update cancelled at UAC prompt"),
        )

        ok, err = updater.download_and_install(info)
        assert ok is False
        assert "UAC" in err

    def test_aborts_when_download_fails(self, monkeypatch):
        info = UpdateInfo(
            version="1.0.3",
            download_url="https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe",
            asset_name="Alpha-OSK-Setup-1.0.3.exe",
            notes="",
        )
        monkeypatch.setattr(
            updater,
            "_download_with_cap",
            lambda *a, **kw: None,
        )
        verify_calls = []
        monkeypatch.setattr(
            updater,
            "_verify_signature",
            lambda p, v: verify_calls.append(p) or True,
        )
        ok, err = updater.download_and_install(info)
        assert ok is False
        assert "download" in err.lower(), f"error should name the failed step, got {err!r}"
        assert verify_calls == [], "must not verify a failed download"


class TestInstallerLaunchingCallback:
    """``on_installer_launching`` is the hook the bridge uses to fire
    the pre-update toast in the live OSK so the user knows why the
    keyboard is about to disappear. See docs/build/AUTO_UPDATE.md § Update
    progress indicator."""

    def _info(self) -> UpdateInfo:
        return UpdateInfo(
            version="1.2.3",
            download_url="https://github.com/owenpkent/alpha-osk-releases/releases/download/v1.2.3/Alpha-OSK-Setup-1.2.3.exe",
            asset_name="Alpha-OSK-Setup-1.2.3.exe",
            notes="",
        )

    def _stub_happy_path(self, monkeypatch):
        monkeypatch.setattr(updater, "_download_with_cap", _fake_download)
        monkeypatch.setattr(updater, "_verify_signature", lambda p, v: True)
        monkeypatch.setattr(updater, "_spawn_relauncher", lambda *a, **k: None)
        monkeypatch.setattr(updater, "_launch_installer", lambda dest: (True, ""))

    def test_callback_fires_with_version_before_installer_launch(
        self,
        monkeypatch,
    ):
        self._stub_happy_path(monkeypatch)
        events: list[tuple[str, object]] = []

        monkeypatch.setattr(
            updater,
            "_launch_installer",
            lambda dest: events.append(("launch", dest)) or (True, ""),
        )

        def cb(version: str) -> None:
            events.append(("callback", version))

        ok, err = updater.download_and_install(
            self._info(),
            on_installer_launching=cb,
        )
        assert ok is True
        # Callback must run BEFORE the installer launches — otherwise
        # the installer's taskkill can land before the toast paints.
        kinds = [e[0] for e in events]
        assert kinds == ["callback", "launch"], (
            f"callback must precede installer launch, got {kinds}"
        )
        assert events[0][1] == "1.2.3"

    def test_callback_does_not_fire_when_signature_fails(self, monkeypatch):
        monkeypatch.setattr(updater, "_download_with_cap", _fake_download)
        monkeypatch.setattr(updater, "_verify_signature", lambda p, v: False)
        called: list[str] = []
        monkeypatch.setattr(updater, "_spawn_relauncher", lambda *a, **k: None)
        monkeypatch.setattr(updater, "_launch_installer", lambda dest: (True, ""))

        ok, err = updater.download_and_install(
            self._info(),
            on_installer_launching=lambda v: called.append(v),
        )
        assert ok is False
        assert called == [], "no toast should fire on a rejected signature"

    def test_callback_raise_does_not_abort_install(self, monkeypatch):
        # A misbehaving UI signal must never block an install — better
        # to silently miss the toast than to leave the user without an
        # update they accepted.
        self._stub_happy_path(monkeypatch)

        def bad_cb(version: str) -> None:
            raise RuntimeError("UI signal exploded")

        ok, err = updater.download_and_install(
            self._info(),
            on_installer_launching=bad_cb,
        )
        assert ok is True
        assert err == ""

    def test_callback_is_optional(self, monkeypatch):
        # Existing callers that don't pass the kwarg keep working.
        self._stub_happy_path(monkeypatch)
        ok, err = updater.download_and_install(self._info())
        assert ok is True


# ---------------------------------------------------------------------------
#  Install directory resolution + the /D= installer parameter
# ---------------------------------------------------------------------------


class TestInstallTargetDir:
    """FIX: the installer must never resolve $INSTDIR from a
    user-writable registry value (HKCU\\Software\\Alpha-OSK, nothing
    in the build ever writes it). ``_install_target_dir`` is the
    trusted value we compute ourselves and pass via ``/D=`` instead."""

    def test_prefers_frozen_executable_directory(self, monkeypatch, tmp_path):
        # A user who installed somewhere other than Program Files must
        # still be updated in place, not silently relocated.
        fake_exe = tmp_path / "CustomLocation" / "alpha-osk.exe"
        monkeypatch.setattr(updater.sys, "frozen", True, raising=False)
        monkeypatch.setattr(updater.sys, "executable", str(fake_exe))
        assert _install_target_dir() == str(fake_exe.parent)

    def test_falls_back_to_program_files_when_not_frozen(self, monkeypatch):
        # Dev/test invocations aren't frozen and have no real install
        # to preserve, so the Program Files default is correct there.
        monkeypatch.setattr(updater.sys, "frozen", False, raising=False)
        monkeypatch.delenv("ProgramW6432", raising=False)
        monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
        assert _install_target_dir() == r"C:\Program Files\Alpha-OSK"

    def test_prefers_programw6432_over_programfiles(self, monkeypatch):
        # On 64-bit Windows, a 32-bit process would see %ProgramFiles%
        # pointing at the (x86) tree; %ProgramW6432% is the real one.
        monkeypatch.setattr(updater.sys, "frozen", False, raising=False)
        monkeypatch.setenv("ProgramW6432", r"D:\Apps")
        monkeypatch.setenv("ProgramFiles", r"C:\Program Files (x86)")
        assert _install_target_dir() == r"D:\Apps\Alpha-OSK"


class TestLaunchInstaller:
    """NSIS's ``/D=`` switch has two strict rules: it must be the LAST
    parameter on the command line, and the path must be UNQUOTED even
    when it contains spaces. Quoting it, or putting it before ``/S``,
    makes NSIS treat the literal quote characters as part of the path
    and silently breaks the install. These tests pin the exact
    parameter string ``_launch_installer`` builds."""

    @pytest.mark.skipif(sys.platform != "win32", reason="ShellExecuteW is Windows-only")
    def test_windows_launch_passes_unquoted_d_flag_as_last_param(self, monkeypatch, tmp_path):
        import ctypes

        dest = tmp_path / "Alpha-OSK-Setup-1.2.3.exe"
        dest.write_bytes(b"MZ")
        monkeypatch.setattr(updater.sys, "platform", "win32")
        monkeypatch.setattr(updater, "_install_target_dir", lambda: r"C:\Program Files\Alpha-OSK")

        calls = []

        def fake_shell_execute(hwnd, verb, file, params, directory, show):
            calls.append((hwnd, verb, file, params, directory, show))
            return 42  # ShellExecuteW: > 32 means success

        monkeypatch.setattr(ctypes.windll.shell32, "ShellExecuteW", fake_shell_execute)

        ok, err = updater._launch_installer(dest)

        assert ok is True
        assert len(calls) == 1
        _, verb, file, params, _, _ = calls[0]
        assert verb == "runas"
        assert file == str(dest)
        # The exact NSIS parameter string: /S first, /D=<dir> last,
        # unquoted, even though the directory contains a space.
        assert params == r"/S /D=C:\Program Files\Alpha-OSK"
        assert '"' not in params
        assert params.index("/D=") > params.index("/S")

    @pytest.mark.skipif(sys.platform != "win32", reason="ShellExecuteW is Windows-only")
    def test_windows_launch_reports_uac_decline(self, monkeypatch, tmp_path):
        import ctypes

        dest = tmp_path / "Alpha-OSK-Setup-1.2.3.exe"
        dest.write_bytes(b"MZ")
        monkeypatch.setattr(updater.sys, "platform", "win32")
        monkeypatch.setattr(updater, "_install_target_dir", lambda: r"C:\Program Files\Alpha-OSK")
        SE_ERR_ACCESSDENIED = 5
        monkeypatch.setattr(ctypes.windll.shell32, "ShellExecuteW", lambda *a: SE_ERR_ACCESSDENIED)

        ok, err = updater._launch_installer(dest)
        assert ok is False
        assert "UAC" in err

    def test_non_windows_fallback_includes_d_flag(self, monkeypatch, tmp_path):
        dest = tmp_path / "Alpha-OSK-Setup-1.2.3.exe"
        dest.write_bytes(b"MZ")
        monkeypatch.setattr(updater.sys, "platform", "linux")
        monkeypatch.setattr(updater, "_install_target_dir", lambda: "/opt/alpha-osk")
        popen_calls = []
        monkeypatch.setattr(
            updater.subprocess,
            "Popen",
            lambda *a, **kw: popen_calls.append((a, kw)),
        )

        ok, err = updater._launch_installer(dest)

        assert ok is True
        assert len(popen_calls) == 1
        args = popen_calls[0][0][0]
        assert args == [str(dest), "/S", "/D=/opt/alpha-osk"]


class TestRelauncherSpawn:
    """_spawn_relauncher stages the update helper's bundle in %TEMP%.

    The helper is its own exe, ``alpha-osk-relauncher.exe``, built without
    UIAccess.  That is the first half of what is pinned here: the main exe
    requests UIAccess and Windows refuses to start such an image from
    %TEMP% (WinError 740), so the previous design, the main exe renamed and
    run from the stage, failed every spawn since 1.6.0 and no update screen
    ever appeared.

    The other halves are unchanged and still load-bearing.  The helper must
    NOT be named alpha-osk.exe: the installer closes the app with
    `taskkill /IM "alpha-osk.exe"`, polls tasklist for that image name to
    disappear, and force-kills whatever still matches.  And it must NOT run
    from the install dir: a running process holds its exe and DLLs mapped,
    Windows will neither delete nor overwrite a mapped image, and a silent
    NSIS install that cannot write a file aborts.
    """

    def _frozen_world(self, monkeypatch, tmp_path, *, with_helper=True):
        """Fake a frozen install plus an isolated temp root.

        Returns (installed_exe, temp_root, popen_calls).
        """
        import tempfile as _tempfile

        install_dir = tmp_path / "install"
        (install_dir / "_internal").mkdir(parents=True)
        exe = install_dir / "alpha-osk.exe"
        exe.write_bytes(b"old build")
        if with_helper:
            (install_dir / "alpha-osk-relauncher.exe").write_bytes(b"helper")
        (install_dir / "_internal" / "python3.dll").write_bytes(b"dll")

        temp_root = tmp_path / "temp"
        temp_root.mkdir()
        real_mkdtemp = _tempfile.mkdtemp
        monkeypatch.setattr(updater.tempfile, "gettempdir", lambda: str(temp_root))
        monkeypatch.setattr(
            updater.tempfile,
            "mkdtemp",
            lambda prefix: real_mkdtemp(prefix=prefix, dir=str(temp_root)),
        )

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", str(exe))
        # The autouse guard in conftest stubs the spawn out for every
        # test, so restore the real one to inspect what it launches.
        monkeypatch.setattr(updater, "_spawn_relauncher", _REAL_SPAWN_RELAUNCHER)

        calls = []

        def fake_popen(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return object()

        monkeypatch.setattr(updater.subprocess, "Popen", fake_popen)
        return exe, temp_root, calls

    def _spawned_cmd(self, calls):
        assert len(calls) == 1
        return calls[0][0]

    def test_a_dev_run_spawns_nothing(self, monkeypatch):
        # Not frozen: there is no bundle to stage and no installer will
        # ever replace the target, so the old dev spawn's only
        # observable behaviour was a detached process waiting out its
        # timeout (the stranded processes TODO.md recorded).
        monkeypatch.setattr(updater, "_spawn_relauncher", _REAL_SPAWN_RELAUNCHER)
        monkeypatch.delattr(sys, "frozen", raising=False)
        popened = []
        monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **k: popened.append(a))
        assert updater._spawn_relauncher("1.0.3") is None
        assert popened == []

    def test_the_helper_is_its_own_exe_not_a_renamed_alpha_osk_exe(self, monkeypatch, tmp_path):
        exe, temp_root, calls = self._frozen_world(monkeypatch, tmp_path)
        assert updater._spawn_relauncher("1.0.3") is not None
        helper = Path(self._spawned_cmd(calls)[0])
        assert helper.name == "alpha-osk-relauncher.exe"
        # It is the bundle's own helper bytes, not the main exe renamed:
        # the renamed main exe requests UIAccess and cannot start from %TEMP%.
        assert helper.read_bytes() == b"helper"
        assert not (helper.parent / "alpha-osk.exe").exists(), (
            "the staged bundle must not carry alpha-osk.exe: nothing runs it, and "
            "an image of that name in a stage is one more thing the installer's "
            "image-name matching could meet"
        )

    def test_an_install_without_the_helper_spawns_nothing(self, monkeypatch, tmp_path):
        # An older install layout: no helper to run, so say so and let the
        # installer's explorer fallback carry the relaunch.
        exe, temp_root, calls = self._frozen_world(monkeypatch, tmp_path, with_helper=False)
        assert updater._spawn_relauncher("1.0.3") is None
        assert calls == []
        assert list(temp_root.iterdir()) == [], "no stage may be left behind"

    def test_the_helper_runs_from_outside_the_install_dir(self, monkeypatch, tmp_path):
        exe, temp_root, calls = self._frozen_world(monkeypatch, tmp_path)
        assert updater._spawn_relauncher("1.0.3") is not None
        helper = Path(self._spawned_cmd(calls)[0])
        assert exe.parent not in helper.parents, (
            "a helper running from the install dir holds its own image and "
            "DLLs mapped there, and the install cannot overwrite a mapped file"
        )
        assert temp_root in helper.parents
        # The copy is the whole bundle, not the bare exe: a PyInstaller
        # onedir exe cannot start without its _internal directory.
        assert (helper.parent / "_internal" / "python3.dll").is_file()

    def test_the_cmd_names_the_real_target_and_the_mtime_snapshot(self, monkeypatch, tmp_path):
        exe, temp_root, calls = self._frozen_world(monkeypatch, tmp_path)
        assert updater._spawn_relauncher("1.0.3") is not None
        cmd = self._spawned_cmd(calls)
        # The helper polls and relaunches the INSTALLED exe, never its
        # own staged copy.
        assert cmd[cmd.index("--target-exe") + 1] == str(exe)
        # The snapshot is what lets the helper see a build-stamped mtime
        # as fresh (NSIS restores build-time timestamps, so "newer than
        # the kill" never fires; see _new_exe_looks_fresh).
        assert cmd[cmd.index("--old-exe-mtime") + 1] == str(exe.stat().st_mtime)
        assert cmd[cmd.index("--parent-pid") + 1] == str(os.getpid())
        assert "--show-splash" in cmd

    def test_the_cmd_carries_the_signal_dir_and_the_anchor(self, monkeypatch, tmp_path):
        exe, temp_root, calls = self._frozen_world(monkeypatch, tmp_path)
        handle = updater._spawn_relauncher("1.0.3", (10, 20, 900, 300))
        assert handle is not None
        cmd = self._spawned_cmd(calls)
        assert cmd[cmd.index("--anchor-rect") + 1] == "10,20,900,300"
        signal_dir = Path(cmd[cmd.index("--signal-dir") + 1])
        assert signal_dir == handle.signal_dir
        assert temp_root in signal_dir.parents

    def test_no_anchor_means_no_anchor_flag(self, monkeypatch, tmp_path):
        exe, temp_root, calls = self._frozen_world(monkeypatch, tmp_path)
        updater._spawn_relauncher("1.0.3")
        assert "--anchor-rect" not in self._spawned_cmd(calls)

    def test_stale_stages_are_swept_at_the_next_spawn(self, monkeypatch, tmp_path):
        exe, temp_root, calls = self._frozen_world(monkeypatch, tmp_path)
        stale = temp_root / "alpha-osk-relauncher-old"
        stale.mkdir()
        (stale / "leftover.bin").write_bytes(b"x")
        long_ago = time.time() - 3600
        os.utime(stale, (long_ago, long_ago))
        unrelated = temp_root / "something-else"
        unrelated.mkdir()
        assert updater._spawn_relauncher("1.0.3") is not None
        assert not stale.exists(), (
            "a helper cannot delete its own image, so each update leaves one "
            "stage behind; the next spawn owns the sweep"
        )
        assert unrelated.exists(), "the sweep must match only our own prefix"

    def test_a_staging_failure_is_not_fatal(self, monkeypatch, tmp_path):
        # None, not an exception: the install proceeds and the
        # installer's explorer fallback carries the relaunch, which
        # beats aborting an update over a full temp disk.
        self._frozen_world(monkeypatch, tmp_path)

        def boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(updater.shutil, "copytree", boom)
        assert updater._spawn_relauncher("1.0.3") is None

    def test_create_no_window_is_set_on_windows(self, monkeypatch, tmp_path):
        import subprocess as sp

        if not hasattr(sp, "CREATE_NO_WINDOW"):
            pytest.skip("CREATE_NO_WINDOW is Windows-only")

        _, _, calls = self._frozen_world(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "platform", "win32")
        assert updater._spawn_relauncher("1.0.3") is not None
        flags = calls[0][1]["creationflags"]
        assert flags & sp.CREATE_NO_WINDOW
        # Windows documents CREATE_NO_WINDOW as *ignored* when combined
        # with DETACHED_PROCESS, so a test that only checked the bit was
        # present passed just as happily against the version where it
        # did nothing at all.
        assert not flags & sp.DETACHED_PROCESS, (
            "DETACHED_PROCESS makes Windows ignore CREATE_NO_WINDOW, so the "
            "console suppression above would be inert"
        )
        assert flags & sp.CREATE_NEW_PROCESS_GROUP


class TestTheHelperIsToldWhatHappened:
    """The helper's window is up before the UAC prompt, so it has to be told.

    ``installer_launched`` starts its timeouts (the prompt can take as long as
    the user does); ``cancel`` sends it away when there is no installer
    coming.  A cancel that did not happen would leave "waiting for you to
    approve" on screen for a prompt that was declined.
    """

    class _Handle:
        def __init__(self):
            self.events = []

        def installer_launched(self):
            self.events.append("launched")

        def wait_until_visible(self, timeout_s):
            self.events.append("waited")
            return True

        def cancel(self):
            self.events.append("cancel")

    @pytest.fixture
    def world(self, monkeypatch, tmp_path):
        handle = self._Handle()
        seen = {}

        def fake_spawn(version, anchor_rect=None, **kwargs):
            seen["anchor"] = anchor_rect
            seen.update(kwargs)
            return handle

        monkeypatch.setattr(updater, "_spawn_relauncher", fake_spawn)
        monkeypatch.setattr(updater, "_download_with_cap", _fake_download)
        monkeypatch.setattr(updater, "_verify_signature", lambda p, v: True)
        return handle, seen

    def _info(self):
        return updater.UpdateInfo(
            version="9.9.9",
            asset_name="Alpha-OSK-Setup-9.9.9.exe",
            download_url="https://github.com/x/y",
            notes="",
        )

    def test_a_launched_installer_is_announced_and_not_cancelled(self, monkeypatch, world):
        handle, seen = world
        monkeypatch.setattr(updater, "_launch_installer", lambda dest: (True, ""))
        ok, _ = updater.download_and_install(self._info(), anchor_rect=(1, 2, 3, 4))
        assert ok is True
        # The helper is waited for before the installer is launched, then told it was.
        assert handle.events == ["waited", "launched"]
        assert seen["anchor"] == (1, 2, 3, 4)
        assert seen["installer_name"] == "Alpha-OSK-Setup-9.9.9.exe"

    def test_a_declined_prompt_cancels_the_helper(self, monkeypatch, world):
        handle, _ = world
        monkeypatch.setattr(
            updater, "_launch_installer", lambda dest: (False, "Update cancelled at UAC prompt")
        )
        ok, err = updater.download_and_install(self._info())
        assert ok is False
        assert err == "Update cancelled at UAC prompt"
        assert handle.events == ["waited", "cancel"]

    def test_a_launch_that_raises_cancels_the_helper(self, monkeypatch, world):
        handle, _ = world

        def boom(dest):
            raise RuntimeError("shell exploded")

        monkeypatch.setattr(updater, "_launch_installer", boom)
        ok, _ = updater.download_and_install(self._info())
        assert ok is False
        assert handle.events == ["waited", "cancel"]

    def test_no_helper_is_not_an_error(self, monkeypatch, world):
        # A dev run or an old layout spawns nothing: the install proceeds.
        monkeypatch.setattr(updater, "_spawn_relauncher", lambda v, a=None, **k: None)
        monkeypatch.setattr(updater, "_launch_installer", lambda dest: (True, ""))
        ok, _ = updater.download_and_install(self._info())
        assert ok is True

    def test_the_markers_are_files_in_the_stage(self, tmp_path):
        handle = updater._RelauncherHandle(object(), tmp_path)  # type: ignore[arg-type]
        handle.installer_launched()
        assert (tmp_path / "installer-launched").is_file()
        assert not (tmp_path / "cancel").exists()
        handle.cancel()
        assert (tmp_path / "cancel").is_file()


def _swap_succeeds(target: Path) -> bool:
    """Attempt the swap an attacker running as the user would attempt.

    Writes a payload beside *target* and renames it over the top, which
    is the realistic vector: it is atomic, needs no write access to the
    existing file, and leaves the path pointing at different bytes.
    Returns True if the swap landed.
    """
    evil = target.parent / "evil.bin"
    evil.write_bytes(b"MZ swapped payload")
    try:
        os.replace(evil, target)
        return True
    except OSError:
        evil.unlink()
        return False


class TestTheInstallerCannotBeSwappedBetweenCheckAndUse:
    """The verified bytes must be the executed bytes.

    ``_verify_signature`` and ``_launch_installer`` each open the
    installer by path, and between them sit ``_spawn_relauncher`` and a
    callback documented to block for over a second so a toast can paint.
    Without a pin that gap is a TOCTOU window: a process running as the
    user replaces the verified installer, and ShellExecuteW hands the
    replacement to ``runas``, so it runs elevated under a UAC prompt the
    user is expecting.

    The precondition is same-user code execution, which is why this is
    escalation rather than initial access -- but escalation is exactly
    what the EV signature check exists to deny.
    """

    def _info(self):
        return UpdateInfo(
            version="1.0.3",
            download_url=(
                "https://github.com/owenpkent/alpha-osk-releases/releases/"
                "download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe"
            ),
            asset_name="Alpha-OSK-Setup-1.0.3.exe",
            notes="",
        )

    @pytest.mark.skipif(sys.platform != "win32", reason="pin is a Win32 share-mode")
    def test_an_unpinned_file_can_be_swapped(self, tmp_path):
        """The inverse half: without the pin the attack works.

        Without this the blocked-swap assertions below could pass on a
        filesystem that refuses the rename for some unrelated reason, and
        would prove nothing about the pin.
        """
        target = tmp_path / "Alpha-OSK-Setup-1.0.3.exe"
        target.write_bytes(b"MZ genuine signed installer")

        assert _swap_succeeds(target) is True
        assert target.read_bytes() == b"MZ swapped payload"

    @pytest.mark.skipif(sys.platform != "win32", reason="pin is a Win32 share-mode")
    def test_the_swap_is_blocked_at_both_the_check_and_the_use(self, monkeypatch, tmp_path):
        """Pinned across the whole sequence, not merely around one call."""
        monkeypatch.setattr(updater, "_make_private_tempdir", lambda: tmp_path)
        monkeypatch.setattr(updater, "_download_with_cap", _fake_download)
        monkeypatch.setattr(updater, "_spawn_relauncher", lambda *a, **k: None)

        dest = tmp_path / "Alpha-OSK-Setup-1.0.3.exe"
        swapped_at = {}

        def fake_verify(path, version):
            swapped_at["verify"] = _swap_succeeds(dest)
            return True

        def fake_launch(path):
            swapped_at["launch"] = _swap_succeeds(dest)
            return True, ""

        monkeypatch.setattr(updater, "_verify_signature", fake_verify)
        monkeypatch.setattr(updater, "_launch_installer", fake_launch)

        ok, err = updater.download_and_install(self._info())

        assert ok is True, err
        assert swapped_at["verify"] is False, "installer was swappable during the check"
        assert swapped_at["launch"] is False, "installer was swappable at the launch"

    @pytest.mark.skipif(sys.platform != "win32", reason="pin is a Win32 share-mode")
    def test_the_pin_still_allows_readers(self, tmp_path):
        """The pin must not break the two things that need the file.

        Signature verification shells out to PowerShell, which opens the
        installer by path, and the image loader opens it again to execute
        it.  Denying FILE_SHARE_READ as well would close the window and
        break the update.
        """
        target = tmp_path / "installer.exe"
        target.write_bytes(b"MZ genuine")

        with updater._pinned_for_execution(target) as pinned:
            assert pinned is True
            assert target.read_bytes() == b"MZ genuine"

    @pytest.mark.skipif(sys.platform != "win32", reason="pin is a Win32 share-mode")
    def test_the_pin_is_released_afterwards(self, tmp_path):
        """A leaked handle would make the file undeletable for the session."""
        target = tmp_path / "installer.exe"
        target.write_bytes(b"MZ genuine")

        with updater._pinned_for_execution(target) as pinned:
            assert pinned is True

        assert _swap_succeeds(target) is True

    def test_a_file_that_cannot_be_pinned_is_never_launched(self, monkeypatch, tmp_path):
        """Fail closed.

        We wrote the file ourselves moments earlier, so failing to reopen
        it means something else holds it or it is gone.  Neither is a
        state to hand to an elevated exec, so the install aborts rather
        than proceeding unprotected.
        """
        monkeypatch.setattr(updater, "_make_private_tempdir", lambda: tmp_path)
        monkeypatch.setattr(updater, "_download_with_cap", _fake_download)
        monkeypatch.setattr(updater, "_verify_signature", lambda p, v: True)
        monkeypatch.setattr(updater, "_open_denying_writes", lambda p: None)
        monkeypatch.setattr(sys, "platform", "win32")

        launched = []
        monkeypatch.setattr(
            updater, "_launch_installer", lambda d: (launched.append(d), (True, ""))[1]
        )

        ok, err = updater.download_and_install(self._info())

        assert ok is False
        assert launched == [], "installer launched despite an unpinnable file"
        assert "secure" in err.lower(), f"error should name the failed step, got {err!r}"


class TestTheDownloadedBytesAreTheBytesThatRun:
    """The pin has an edge, and the digest covers it.

    ``_pinned_for_execution`` makes the installer unswappable from before
    the signature check until after the launch.  But it is taken a moment
    after ``_download_with_cap`` releases its own write handle, and that
    sliver is still a window.  Nothing can *prevent* a swap inside it, so
    it is detected instead: the download reports the SHA-256 of the bytes
    it actually wrote, and the comparison happens once the file is
    pinned, which is what makes the comparison itself unraceable.

    Unlike the pin, this half is not Windows-specific, so these run
    everywhere.
    """

    def _info(self):
        return UpdateInfo(
            version="1.0.3",
            download_url=(
                "https://github.com/owenpkent/alpha-osk-releases/releases/"
                "download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe"
            ),
            asset_name="Alpha-OSK-Setup-1.0.3.exe",
            notes="",
        )

    def _install(self, monkeypatch, tmp_path, launched):
        monkeypatch.setattr(updater, "_make_private_tempdir", lambda: tmp_path)
        monkeypatch.setattr(updater, "_download_with_cap", _fake_download)
        monkeypatch.setattr(updater, "_verify_signature", lambda p, v: True)
        monkeypatch.setattr(updater, "_spawn_relauncher", lambda *a, **k: None)

        def fake_launch(dest):
            launched.append(dest)
            return True, ""

        monkeypatch.setattr(updater, "_launch_installer", fake_launch)
        return updater.download_and_install(self._info())

    def test_a_swap_inside_the_gap_aborts_the_install(self, monkeypatch, tmp_path):
        """An attacker who wins the race still does not get executed."""
        real_pin = updater._pinned_for_execution

        @contextlib.contextmanager
        def swap_then_pin(path):
            # Exactly the sliver: after the download let go of its write
            # handle, before the pin is taken.
            Path(path).write_bytes(b"MZ swapped payload")
            with real_pin(path) as pinned:
                yield pinned

        monkeypatch.setattr(updater, "_pinned_for_execution", swap_then_pin)

        launched: list = []
        ok, err = self._install(monkeypatch, tmp_path, launched)

        assert ok is False
        assert launched == [], "a swapped installer was launched"
        assert "changed" in err.lower(), f"error should name the failed step, got {err!r}"

    def test_an_untampered_download_still_installs(self, monkeypatch, tmp_path):
        """The inverse half.

        A digest check that rejected everything would satisfy the test
        above and silently break auto-update for everyone.
        """
        launched: list = []
        ok, err = self._install(monkeypatch, tmp_path, launched)

        assert ok is True, err
        assert len(launched) == 1

    def test_a_truncated_file_is_caught_too(self, monkeypatch, tmp_path):
        """The same check catches a bad write, not only a hostile one."""
        real_pin = updater._pinned_for_execution

        @contextlib.contextmanager
        def truncate_then_pin(path):
            Path(path).write_bytes(b"MZ not a real install")  # a byte short
            with real_pin(path) as pinned:
                yield pinned

        monkeypatch.setattr(updater, "_pinned_for_execution", truncate_then_pin)

        launched: list = []
        ok, _ = self._install(monkeypatch, tmp_path, launched)

        assert ok is False
        assert launched == []

    def test_the_digest_is_of_the_bytes_actually_written(self, monkeypatch, tmp_path):
        """The contract the whole defence rests on.

        Exercises the real ``_download_with_cap`` rather than the stub, so
        a digest computed over the wrong thing (or a stale re-read) fails
        here rather than passing everywhere by agreement with the stub.
        """
        payload = b"MZ" + bytes(5000) + b"tail"
        url = (
            "https://github.com/owenpkent/alpha-osk-releases/releases/"
            "download/v1.0.3/Alpha-OSK-Setup-1.0.3.exe"
        )

        resp = mock.MagicMock()
        resp.__enter__.return_value.read.side_effect = [
            payload[:1000],
            payload[1000:],
            b"",
        ]
        resp.__enter__.return_value.geturl.return_value = url
        resp.__enter__.return_value.headers = {"Content-Length": str(len(payload))}

        monkeypatch.setattr(updater.urllib.request, "urlopen", lambda *a, **kw: resp)

        dest = tmp_path / "Alpha-OSK-Setup-1.0.3.exe"
        returned = updater._download_with_cap(url, dest, timeout=5, progress=None)

        assert returned == hashlib.sha256(payload).hexdigest()
        assert returned == hashlib.sha256(dest.read_bytes()).hexdigest()

    def test_a_failed_download_reports_none(self, tmp_path):
        """None, not False: the contract changed and callers branch on it."""
        returned = updater._download_with_cap(
            "https://evil.example.com/Alpha-OSK-Setup-1.0.3.exe",
            tmp_path / "out.exe",
            timeout=5,
            progress=None,
        )
        assert returned is None


def _frozen(monkeypatch, tmp_path, **kwargs):
    return TestRelauncherSpawn._frozen_world(None, monkeypatch, tmp_path, **kwargs)


class TestTheStageIsOnlyWhatTheHelperNeeds:
    """The copy used to be the whole 250 MB bundle, on the critical path."""

    def _list(self, exe: Path, entries: list[str]) -> None:
        manifest = exe.parent / "_internal" / "relauncher-files.txt"
        manifest.write_text("\n".join(entries) + "\n", encoding="utf-8")

    def test_a_listed_install_stages_only_the_list(self, monkeypatch, tmp_path):
        exe, temp_root, calls = _frozen(monkeypatch, tmp_path)
        (exe.parent / "_internal" / "qml-runtime.dll").write_bytes(b"big")
        self._list(exe, ["alpha-osk-relauncher.exe", "_internal/python3.dll"])
        assert updater._spawn_relauncher("1.0.3") is not None
        helper = Path(calls[0][0][0])
        assert (helper.parent / "_internal" / "python3.dll").is_file()
        assert not (helper.parent / "_internal" / "qml-runtime.dll").exists()

    def test_an_install_with_no_list_still_stages_everything(self, monkeypatch, tmp_path):
        exe, temp_root, calls = _frozen(monkeypatch, tmp_path)
        (exe.parent / "_internal" / "qml-runtime.dll").write_bytes(b"big")
        assert updater._spawn_relauncher("1.0.3") is not None
        helper = Path(calls[0][0][0])
        assert (helper.parent / "_internal" / "qml-runtime.dll").is_file()

    def test_the_installer_name_reaches_the_helper(self, monkeypatch, tmp_path):
        _, _, calls = _frozen(monkeypatch, tmp_path)
        updater._spawn_relauncher("1.0.3", installer_name="Alpha-OSK-Setup-1.0.3.exe")
        cmd = calls[0][0]
        assert cmd[cmd.index("--installer-image") + 1] == "Alpha-OSK-Setup-1.0.3.exe"

    def test_no_installer_name_means_no_flag(self, monkeypatch, tmp_path):
        _, _, calls = _frozen(monkeypatch, tmp_path)
        updater._spawn_relauncher("1.0.3")
        assert "--installer-image" not in calls[0][0]


class TestTheSweepSparesALiveHelper:
    """Found by the verifier: the sweep could delete a running helper's files."""

    def test_a_stage_whose_helper_holds_its_lock_survives_the_next_spawn(
        self, monkeypatch, tmp_path
    ):
        from src import update_signals

        exe, temp_root, calls = _frozen(monkeypatch, tmp_path)
        live = temp_root / "alpha-osk-relauncher-live"
        live.mkdir()
        (live / "installer-launched").write_bytes(b"")
        lock = live / update_signals.HELPER_LOCK_FILE
        assert update_signals.hold_lock(lock)
        try:
            long_ago = time.time() - 86400
            os.utime(live, (long_ago, long_ago))
            assert updater._spawn_relauncher("1.0.3") is not None
            assert (live / "installer-launched").exists(), (
                "the sweep deleted the marker a still-running helper is waiting on"
            )
        finally:
            update_signals.release_held_locks()

    def test_a_stage_from_a_moment_ago_survives_too(self, monkeypatch, tmp_path):
        exe, temp_root, calls = _frozen(monkeypatch, tmp_path)
        recent = temp_root / "alpha-osk-relauncher-recent"
        recent.mkdir()
        updater._spawn_relauncher("1.0.3")
        assert recent.exists()


class TestTheHelperIsWaitedFor:
    def test_a_marker_that_is_there_ends_the_wait_at_once(self, tmp_path):
        (tmp_path / "ui-shown").write_bytes(b"")
        handle = updater._RelauncherHandle(object(), tmp_path)  # type: ignore[arg-type]
        started = time.monotonic()
        assert handle.wait_until_visible(5.0) is True
        assert time.monotonic() - started < 1.0

    def test_a_marker_that_arrives_late_is_seen(self, tmp_path):
        import threading

        handle = updater._RelauncherHandle(object(), tmp_path)  # type: ignore[arg-type]
        timer = threading.Timer(0.2, lambda: (tmp_path / "ui-shown").write_bytes(b""))
        timer.start()
        try:
            assert handle.wait_until_visible(5.0) is True
        finally:
            timer.join()

    def test_a_helper_that_never_reports_costs_only_the_ceiling(self, tmp_path):
        handle = updater._RelauncherHandle(object(), tmp_path)  # type: ignore[arg-type]
        started = time.monotonic()
        assert handle.wait_until_visible(0.3) is False
        assert time.monotonic() - started < 3.0

    def test_a_helper_that_has_already_exited_is_not_waited_for(self, tmp_path):
        class Dead:
            def poll(self):
                return 1

        handle = updater._RelauncherHandle(Dead(), tmp_path)  # type: ignore[arg-type]
        started = time.monotonic()
        assert handle.wait_until_visible(30.0) is False
        assert time.monotonic() - started < 2.0, "nothing is coming, so do not wait for it"

    def test_the_fixed_toast_dwell_is_gone(self):
        # 1.8 s of sleeping before the UAC prompt bought nothing: the prompt
        # sits between the toast and the installer's taskkill, and the
        # helper's own first paint is waited for instead.
        from src import keyboard_bridge

        assert keyboard_bridge._PRE_INSTALL_TOAST_DWELL_S <= 0.5


class TestAStagingJobThatIsNotUsedCleansUp:
    def test_take_hands_over_the_stage_once(self, monkeypatch, tmp_path):
        stage = tmp_path / "alpha-osk-relauncher-x"
        stage.mkdir()
        monkeypatch.setattr(updater, "_stage_helper", lambda exe: stage)
        job = updater._StagingJob(Path("whatever.exe"))
        assert job.take() == stage
        assert job.take() is None

    def test_discard_removes_an_untaken_stage(self, monkeypatch, tmp_path):
        stage = tmp_path / "alpha-osk-relauncher-x"
        (stage / "bundle").mkdir(parents=True)
        monkeypatch.setattr(updater, "_stage_helper", lambda exe: stage)
        job = updater._StagingJob(Path("whatever.exe"))
        job.discard()
        assert not stage.exists()

    def test_discard_after_take_leaves_the_taken_stage_alone(self, monkeypatch, tmp_path):
        stage = tmp_path / "alpha-osk-relauncher-x"
        stage.mkdir()
        monkeypatch.setattr(updater, "_stage_helper", lambda exe: stage)
        job = updater._StagingJob(Path("whatever.exe"))
        job.take()
        job.discard()
        assert stage.exists(), "a stage the spawn took belongs to the helper"

    def test_a_failed_download_discards_the_stage(self, monkeypatch, tmp_path):
        stage = tmp_path / "alpha-osk-relauncher-x"
        stage.mkdir()
        monkeypatch.setattr(updater, "_stage_helper", lambda exe: stage)
        monkeypatch.setattr(updater, "_begin_staging", lambda: updater._StagingJob(Path("x")))
        monkeypatch.setattr(updater, "_download_with_cap", lambda *a, **k: None)
        info = updater.UpdateInfo(
            version="9.9.9",
            asset_name="Alpha-OSK-Setup-9.9.9.exe",
            download_url="https://github.com/x/y",
            notes="",
        )
        ok, _ = updater.download_and_install(info)
        assert ok is False
        assert not stage.exists(), "a download that failed must not leave a stage behind"

    def test_a_dev_run_starts_no_staging(self, monkeypatch):
        monkeypatch.delattr(sys, "frozen", raising=False)
        assert updater._begin_staging() is None
