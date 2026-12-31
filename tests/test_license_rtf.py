"""The licence the repository states and the one the installer shows.

``LICENSE`` is what GitHub and a reader of the source see; the installer
shows ``build/windows/LICENSE.rtf``. A user who accepts one set of terms
on the installer page while the repository states another has been told
two different things, so the RTF is generated and these tests fail when
either file moves without the other.
"""

from __future__ import annotations

import hashlib
import importlib.util
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent

# sha256 of https://www.apache.org/licenses/LICENSE-2.0.txt, fetched 2026-12-29.
APACHE_2_0_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"


def _generator():
    spec = importlib.util.spec_from_file_location(
        "gen_license_rtf", ROOT / "scripts" / "gen_license_rtf.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _license_text() -> str:
    return (ROOT / "LICENSE").read_text(encoding="ascii")


class TestTheLicenceIsTheApacheText:
    def test_it_is_the_published_text_unedited(self):
        # Read as text so a checkout with CRLF endings hashes the same.
        digest = hashlib.sha256(_license_text().encode("ascii")).hexdigest()
        assert digest == APACHE_2_0_SHA256

    def test_the_notice_file_names_the_copyright_holder(self):
        notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
        assert notice.startswith("Alpha-OSK\n")
        assert "Copyright 2026 Owen Kent" in notice


class TestTheInstallerPageMatchesTheLicence:
    def test_the_rtf_is_what_the_generator_writes(self):
        rtf = (ROOT / "build" / "windows" / "LICENSE.rtf").read_text(encoding="ascii")
        assert rtf == _generator().render(_license_text())

    def test_every_term_reaches_the_page(self):
        gen = _generator()
        terms = gen.license_terms(_license_text())
        # Nothing in the terms needs escaping, so each line must appear as written
        # once the bold run-in headings are unwrapped.
        assert not any(c in line for lines in terms for line in lines for c in "{}" + chr(92))
        flat = gen.render(_license_text()).replace("{" + chr(92) + "b ", "").replace("}", "")
        for lines in terms:
            for line in lines:
                assert line in flat

    def test_the_appendix_is_left_off(self):
        rtf = _generator().render(_license_text())
        assert "END OF TERMS AND CONDITIONS" in rtf
        assert "APPENDIX" not in rtf
        assert "[yyyy]" not in rtf

    def test_our_own_notices_come_before_the_terms(self):
        gen = _generator()
        rtf = gen.render(_license_text())
        first_term = rtf.index("TERMS AND CONDITIONS FOR USE")
        for notice in gen.NOTICES:
            assert rtf.index(notice[0]) < first_term

    def test_the_privacy_summary_names_everything_that_can_leave(self):
        gen = _generator()
        privacy = dict(gen.NOTICES)["Privacy"]
        for phrase in (
            "never uploaded",
            "Deepgram",
            "Custom Words",
            "Anthropic",
            "How I Speak",
            "off by default",
            "never what you type",
            "PRIVACY.md",
        ):
            assert phrase in privacy
        assert "runs entirely on your own device" not in privacy

    def test_a_character_the_installer_cannot_draw_is_refused(self):
        gen = _generator()
        dashed = _license_text().replace("Apache License", "Apache" + chr(0x2014) + "License", 1)
        with pytest.raises(ValueError):
            gen.render(dashed)
