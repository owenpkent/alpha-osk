"""ydotool sends US key positions, so character chords are refused off a US layout.

Regression: on AZERTY a Ctrl+Z chord pressed the key at the US ``z`` position
and arrived as Ctrl+W.  A named key (Tab, arrows, F-keys) is layout-free.
"""

from __future__ import annotations

import subprocess
from typing import Dict, List

import pytest

from src.platform import linux as linux_mod


class _Probes:
    """Fake ``_run``: answers each probe command from a table, records every call."""

    def __init__(self, answers: Dict[str, str]):
        self.answers = answers
        self.calls: List[List[str]] = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if cmd[0] in self.answers:
            return subprocess.CompletedProcess(cmd, 0, stdout=self.answers[cmd[0]], stderr="")
        if cmd[0] == "ydotool":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return None  # missing binary or timeout


def _synth(monkeypatch, answers, env=None):
    monkeypatch.delenv("XKB_DEFAULT_LAYOUT", raising=False)
    monkeypatch.delenv("XKB_DEFAULT_VARIANT", raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    run = _Probes(answers)
    monkeypatch.setattr(linux_mod, "_run", run)
    synth = linux_mod.LinuxKeySynthesizer.__new__(linux_mod.LinuxKeySynthesizer)
    synth._tool = "ydotool"
    synth._ydotool_flavour = "raw"
    return synth, run


def _ydotool_calls(run):
    return [c for c in run.calls if c[0] == "ydotool"]


def _setxkb(layout, variant=""):
    return f"rules: evdev\nlayout:     {layout}\nvariant:    {variant}\n"


class TestChordsOnTheLayout:
    def test_us_allows_a_character_chord(self, monkeypatch):
        synth, run = _synth(monkeypatch, {"setxkbmap": _setxkb("us")})
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 1
        assert synth.take_undelivered() is False

    @pytest.mark.parametrize(
        "answers",
        [
            {"setxkbmap": _setxkb("us", "intl")},
            {"setxkbmap": _setxkb("fr")},
            {"setxkbmap": _setxkb("de")},
            {"setxkbmap": _setxkb("us", "dvorak")},
            {},
        ],
        ids=["us-intl", "fr", "de", "dvorak", "unknown"],
    )
    def test_a_non_us_or_unknown_layout_refuses_it(self, monkeypatch, answers):
        synth, run = _synth(monkeypatch, answers)
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []
        assert synth.take_undelivered() is True

    def test_a_named_key_chord_still_goes_out_on_fr(self, monkeypatch):
        synth, run = _synth(monkeypatch, {"setxkbmap": _setxkb("fr")})
        synth.send_key("Tab", modifiers=["ctrl"])
        synth.send_key("Left", modifiers=["ctrl", "shift"])
        synth.send_key("F5")
        assert len(_ydotool_calls(run)) == 3

    def test_a_plain_character_is_not_a_chord(self, monkeypatch):
        synth, run = _synth(monkeypatch, {"setxkbmap": _setxkb("fr")})
        synth.send_key("a")
        assert len(_ydotool_calls(run)) == 1

    def test_the_refusal_is_logged_once_without_the_key(self, monkeypatch, caplog):
        synth, _ = _synth(monkeypatch, {"setxkbmap": _setxkb("fr")})
        with caplog.at_level("WARNING", logger="LinuxKeySynthesizer"):
            synth.send_key("q", modifiers=["ctrl"])
            synth.send_key("w", modifiers=["ctrl"])
        refusals = [r for r in caplog.records if "refused" in r.getMessage()]
        assert len(refusals) == 1
        assert "'q'" not in refusals[0].getMessage()


class TestTheProbe:
    def test_it_runs_once_and_is_cached(self, monkeypatch):
        synth, run = _synth(monkeypatch, {"setxkbmap": _setxkb("fr")})
        for _ in range(3):
            synth.send_key("z", modifiers=["ctrl"])
        assert [c[0] for c in run.calls].count("setxkbmap") == 1

    def test_a_failed_probe_is_cached_too(self, monkeypatch):
        synth, run = _synth(monkeypatch, {})
        synth.send_key("z", modifiers=["ctrl"])
        synth.send_key("z", modifiers=["ctrl"])
        assert [c[0] for c in run.calls].count("setxkbmap") == 1

    def test_the_environment_comes_first(self, monkeypatch):
        synth, run = _synth(
            monkeypatch, {"setxkbmap": _setxkb("fr")}, env={"XKB_DEFAULT_LAYOUT": "us"}
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 1
        assert not [c for c in run.calls if c[0] == "setxkbmap"]

    def test_the_environment_variant_counts_as_not_us(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {},
            env={"XKB_DEFAULT_LAYOUT": "us", "XKB_DEFAULT_VARIANT": "colemak"},
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    def test_localectl_is_the_second_source(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {"localectl": "   System Locale: LANG=en\n   X11 Layout: us\n"},
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 1

    def test_gsettings_is_the_last_source_and_uses_the_first_source(self, monkeypatch):
        synth, run = _synth(monkeypatch, {"gsettings": "[('xkb', 'us'), ('xkb', 'fr')]\n"})
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 1

    def test_gsettings_variant_is_not_us(self, monkeypatch):
        synth, run = _synth(monkeypatch, {"gsettings": "[('xkb', 'us+intl')]\n"})
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    def test_a_multi_layout_list_judges_the_first(self, monkeypatch):
        synth, run = _synth(monkeypatch, {"setxkbmap": _setxkb("fr,us")})
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []


class TestResetIsQuietOnNamedYdotool:
    def test_no_hold_warning_at_startup(self, monkeypatch, caplog):
        synth, run = _synth(monkeypatch, {})
        synth._ydotool_flavour = "named"
        with caplog.at_level("WARNING", logger="LinuxKeySynthesizer"):
            synth.reset_modifier_state()
        assert not [r for r in caplog.records if "cannot hold" in r.getMessage()]
        assert _ydotool_calls(run) == []
