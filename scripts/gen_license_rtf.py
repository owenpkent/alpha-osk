#!/usr/bin/env python3
"""Generate build/windows/LICENSE.rtf, the installer's licence page.

Run from the repository root:

    python scripts/gen_license_rtf.py            # rewrite the RTF
    python scripts/gen_license_rtf.py --check    # exit 1 if it is stale

The installer shows an RTF, GitHub reads the plain-text ``LICENSE``, and
the two used to be kept in step by hand. That held for a 21-line licence
and does not for the Apache License, so the RTF is built from ``LICENSE``
and ``tests/test_license_rtf.py`` fails when the two drift.

The page carries the licence's terms (everything up to "END OF TERMS AND
CONDITIONS"; the appendix after it is advice to licensors, not a term)
under three short notices of our own. The notices come first because a
reader who scrolls no further should still have seen them.

Output is ASCII only: the NSIS licence control renders anything else as
mojibake unless it is written as an RTF unicode escape.
"""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
LICENSE = ROOT / "LICENSE"
RTF = ROOT / "build" / "windows" / "LICENSE.rtf"

TITLE = "Alpha-OSK End User License Agreement"
COPYRIGHT = "Copyright 2026 Owen Kent"
GRANT = (
    "Alpha-OSK is licensed under the Apache License, Version 2.0. "
    "The full terms follow the three notices below."
)

# (heading, body) pairs shown above the licence terms; a newline in a body
# starts a new paragraph. The privacy facts summarise docs/PRIVACY.md.
NOTICES = (
    (
        "Accessibility tool notice",
        "Alpha-OSK is an accessibility tool. It is provided as-is with no warranty "
        "of fitness for any particular accessibility need. Users with medical or "
        "assistive requirements should evaluate the software for their own "
        "situation and keep a backup input method available.",
    ),
    (
        "Privacy",
        "1. Word prediction and learning happen on this device. Your learned "
        "vocabulary and prediction models are never uploaded, whether or not usage "
        "statistics are on.\n"
        "2. Dictation is optional and off by default. If you turn it on with your "
        "own Deepgram key, your audio goes to Deepgram, with any Custom Words you "
        "listed. The optional AI cleanup and Write with AI features, with your own "
        "Anthropic key, send text to Anthropic, with your How I Speak note if you "
        "wrote one.\n"
        "3. Usage statistics are optional: aggregate usage counts, never what you "
        "type. You can change this under Settings > Data & Privacy.\n"
        "Full notice: _internal\\licenses\\PRIVACY.md in the install folder, or "
        "https://github.com/owenpkent/alpha-osk/blob/main/docs/PRIVACY.md",
    ),
    (
        "Auto-update",
        "By default, Alpha-OSK checks for updates from its signed release feed on "
        "startup. You can turn this off under Settings > Data & Privacy > Updates. "
        "Updates are verified against a pinned EV code-signing certificate before "
        "they are installed.",
    ),
)

_END_OF_TERMS = "END OF TERMS AND CONDITIONS"
_HEADER = (
    r"{\rtf1\ansi\ansicpg1252\deff0\nouicompat\deflang1033"
    r"{\fonttbl{\f0\fnil\fcharset0 Segoe UI;}}" + "\n"
    r"{\colortbl ;\red0\green0\blue0;}" + "\n"
    r"\viewkind4\uc1\pard\sa120\sl276\slmult1\f0\fs20"
)
# "2. Grant of Copyright License." opening a paragraph: the run-in heading.
_SECTION = re.compile(r"^(\d+\. [^.]+\.)(.*)$", re.DOTALL)


def _escape(text: str) -> str:
    if not text.isascii():
        raise ValueError(f"non-ASCII text cannot go on the licence page: {text!r}")
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def license_terms(text: str) -> list[list[str]]:
    """The licence's terms as paragraphs, each a list of its stripped lines."""
    end = text.find(_END_OF_TERMS)
    if end < 0:
        raise ValueError(f"LICENSE has no {_END_OF_TERMS!r} line")
    terms = text[: end + len(_END_OF_TERMS)]
    paragraphs = []
    for block in re.split(r"\n\s*\n", terms):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if lines:
            paragraphs.append(lines)
    return paragraphs


def render(license_text: str) -> str:
    """The whole RTF document for ``license_text``."""
    out = [_HEADER]

    def bold(text: str, size: str = "") -> None:
        out.append(r"{\b" + size + " " + _escape(text) + r"\par}")

    def plain(text: str, *, indent: bool = False) -> None:
        if indent:
            out.append(r"\li360 " + _escape(text) + r"\par\li0")
        else:
            out.append(_escape(text) + r"\par")

    bold(TITLE, r"\fs28")
    plain(COPYRIGHT)
    plain(GRANT)
    for heading, body in NOTICES:
        bold(heading)
        for paragraph in body.split("\n"):
            plain(paragraph)

    paragraphs = license_terms(license_text)
    # The first block is the three-line title, which must not be run together.
    bold(paragraphs[0][0], r"\fs24")
    for line in paragraphs[0][1:]:
        plain(line)
    for lines in paragraphs[1:]:
        text = " ".join(lines)
        section = _SECTION.match(text)
        if text.isupper():
            bold(text)
        elif section:
            out.append(
                r"{\b " + _escape(section.group(1)) + "}" + _escape(section.group(2)) + r"\par"
            )
        else:
            plain(text, indent=text.startswith("("))
    out.append("}")
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    wanted = render(LICENSE.read_text(encoding="ascii"))
    if "--check" in argv:
        current = RTF.read_text(encoding="ascii") if RTF.exists() else ""
        if current != wanted:
            print(f"{RTF.relative_to(ROOT)} is stale: run python scripts/gen_license_rtf.py")
            return 1
        return 0
    with RTF.open("w", encoding="ascii", newline="\n") as handle:
        handle.write(wanted)
    print(f"wrote {RTF.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
