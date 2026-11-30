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
        keyed = f"{cmd[0]}:{cmd[-1]}"  # gsettings, by its key
        if keyed in self.answers:
            return subprocess.CompletedProcess(cmd, 0, stdout=self.answers[keyed], stderr="")
        if cmd[0] in self.answers:
            return subprocess.CompletedProcess(cmd, 0, stdout=self.answers[cmd[0]], stderr="")
        if cmd[0] == "ydotool":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return None  # missing binary or timeout


def _synth(monkeypatch, answers, env=None):
    monkeypatch.delenv("XKB_DEFAULT_LAYOUT", raising=False)
    monkeypatch.delenv("XKB_DEFAULT_VARIANT", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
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

    def test_localectl_is_the_system_default_so_it_is_not_trusted(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {"localectl": "   System Locale: LANG=en\n   X11 Layout: us\n"},
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    def test_gsettings_uses_the_most_recent_source(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {
                "gsettings:sources": "[('xkb', 'fr'), ('xkb', 'us')]\n",
                "gsettings:mru-sources": "[('xkb', 'us'), ('xkb', 'fr')]\n",
                "gsettings:per-window": "false\n",
            },
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 1

    def test_no_configured_sources_is_unknown_whatever_the_history(self, monkeypatch):
        synth, run = _synth(
            monkeypatch, {"gsettings:mru-sources": "[('xkb', 'us'), ('xkb', 'fr')]\n"}
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    # The reviewer's case: US selected, then removed in Settings, leaving
    # French AZERTY alone; mru-sources can still start with us, and Ctrl+Z
    # went out as Ctrl plus keycode 44, Ctrl+W on AZERTY.
    def test_a_removed_us_left_in_the_history_does_not_count(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {
                "gsettings:sources": "[('xkb', 'fr')]\n",
                "gsettings:mru-sources": "[('xkb', 'us'), ('xkb', 'fr')]\n",
                "gsettings:per-window": "false\n",
            },
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    def test_a_history_head_that_is_no_longer_configured_is_unknown(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {
                "gsettings:sources": "[('xkb', 'fr'), ('xkb', 'de')]\n",
                "gsettings:mru-sources": "[('xkb', 'us'), ('xkb', 'fr')]\n",
                "gsettings:per-window": "false\n",
            },
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    def test_an_ibus_source_is_counted_so_us_is_not_alone(self, monkeypatch):
        # Dropping IBus entries before counting made this look like one US source.
        synth, run = _synth(
            monkeypatch,
            {
                "gsettings:sources": "[('xkb', 'us'), ('ibus', 'anthy')]\n",
                "gsettings:per-window": "true\n",
            },
            env={"WAYLAND_DISPLAY": "wayland-0"},
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    def test_a_sole_ibus_source_is_not_us(self, monkeypatch):
        synth, run = _synth(monkeypatch, {"gsettings:sources": "[('ibus', 'anthy')]\n"})
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    def test_an_environment_layout_list_falls_through_to_gnome(self, monkeypatch):
        # us,fr is a valid keymap with French possibly active: no answer.
        synth, run = _synth(
            monkeypatch,
            {
                "gsettings:sources": "[('xkb', 'us'), ('xkb', 'fr')]\n",
                "gsettings:mru-sources": "[('xkb', 'us'), ('xkb', 'fr')]\n",
                "gsettings:per-window": "true\n",
            },
            env={"XKB_DEFAULT_LAYOUT": "us,fr", "WAYLAND_DISPLAY": "wayland-0"},
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []
        assert [c for c in run.calls if c[0] == "gsettings"]

    def test_a_single_environment_layout_is_still_trusted(self, monkeypatch):
        synth, run = _synth(monkeypatch, {}, env={"XKB_DEFAULT_LAYOUT": "us"})
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 1

    def test_several_sources_and_no_history_is_unknown(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {"gsettings:sources": "[('xkb', 'us'), ('xkb', 'fr')]\n"},
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    def test_one_configured_source_is_trusted(self, monkeypatch):
        synth, run = _synth(monkeypatch, {"gsettings:sources": "[('xkb', 'us')]\n"})
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 1

    # GNOME restores a per-window source on focus without writing mru-sources,
    # so a window left on AZERTY can sit behind a history that starts with us
    # (the reviewer's Ctrl+Z that arrived as Ctrl+W and closed a tab).
    _TWO = "[('xkb', 'us'), ('xkb', 'fr')]\n"
    _US_FIRST = "[('xkb', 'us'), ('xkb', 'fr')]\n"

    def test_per_window_sources_are_unknown_whatever_the_history_says(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {
                "gsettings:sources": self._TWO,
                "gsettings:mru-sources": self._US_FIRST,
                "gsettings:per-window": "true\n",
            },
            env={"WAYLAND_DISPLAY": "wayland-0"},
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    def test_an_unreadable_per_window_setting_counts_as_on(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {"gsettings:sources": self._TWO, "gsettings:mru-sources": self._US_FIRST},
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    def test_one_global_source_list_still_trusts_the_history(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {
                "gsettings:sources": self._TWO,
                "gsettings:mru-sources": self._US_FIRST,
                "gsettings:per-window": "false\n",
            },
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 1

    def test_per_window_with_one_source_is_that_source(self, monkeypatch):
        # This is a stock Ubuntu desktop with one layout: per-window is on there.
        synth, run = _synth(
            monkeypatch,
            {"gsettings:sources": "[('xkb', 'us')]\n", "gsettings:per-window": "true\n"},
            env={"WAYLAND_DISPLAY": "wayland-0"},
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 1

    def test_gsettings_variant_is_not_us(self, monkeypatch):
        synth, run = _synth(monkeypatch, {"gsettings:mru-sources": "[('xkb', 'us+intl')]\n"})
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []

    def test_a_multi_layout_list_is_unknown(self, monkeypatch):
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


class TestTheActiveLayoutIsWhatCounts:
    def test_wayland_does_not_trust_setxkbmap(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {"setxkbmap": _setxkb("us"), "gsettings:mru-sources": "[('xkb', 'fr')]\n"},
            env={"WAYLAND_DISPLAY": "wayland-0"},
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert _ydotool_calls(run) == []
        assert not [c for c in run.calls if c[0] == "setxkbmap"]

    def test_x11_asks_setxkbmap_first(self, monkeypatch):
        synth, run = _synth(
            monkeypatch,
            {"setxkbmap": _setxkb("us"), "gsettings:mru-sources": "[('xkb', 'fr')]\n"},
        )
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 1
        assert not [c for c in run.calls if c[0] == "gsettings"]

    def test_a_layout_switch_is_noticed_after_the_ttl_not_before(self, monkeypatch):
        answers = {"setxkbmap": _setxkb("us")}
        synth, run = _synth(monkeypatch, answers)
        now = [100.0]
        monkeypatch.setattr(linux_mod, "_now", lambda: now[0])
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 1
        answers["setxkbmap"] = _setxkb("fr")
        now[0] += 1.0
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 2  # still the cached answer
        now[0] += linux_mod._LAYOUT_TTL_S
        synth.send_key("z", modifiers=["ctrl"])
        assert len(_ydotool_calls(run)) == 2  # asked again: French, refused
        assert synth.take_undelivered() is True


class _Scripted:
    """Fake ``_run``: each ydotool/xdotool call takes the next scripted exit code.

    ``None`` is a timeout; anything not scripted succeeds.
    """

    def __init__(self, script=()):
        self.script = list(script)
        self.calls: List[List[str]] = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if cmd[0] not in ("ydotool", "xdotool"):
            return None
        code = self.script.pop(0) if self.script else 0
        if code is None:
            return None
        return subprocess.CompletedProcess(cmd, code, stdout="", stderr="")


def _raw(monkeypatch, script=(), layout="us", held=()):
    monkeypatch.setattr(linux_mod, "_probe_keyboard_layout", lambda: layout)
    run = _Scripted(script)
    monkeypatch.setattr(linux_mod, "_run", run)
    synth = linux_mod.LinuxKeySynthesizer.__new__(linux_mod.LinuxKeySynthesizer)
    synth._tool = "ydotool"
    synth._ydotool_flavour = "raw"
    synth._held_mods = set(held)
    return synth, run


CODES = linux_mod._YDOTOOL_KEYCODES


class TestAHeldShiftCapital:
    def test_on_plain_us_it_goes_out_as_key_events(self, monkeypatch):
        synth, run = _raw(monkeypatch, held=["shift"])
        synth.send_text("A")
        assert [c[1] for c in run.calls] == ["key"]
        assert f"{CODES['a']}:1" in run.calls[0]

    @pytest.mark.parametrize("layout", ["fr", "us(intl)", None], ids=["fr", "intl", "unknown"])
    def test_elsewhere_it_is_typed_and_the_shift_put_back(self, monkeypatch, layout):
        synth, run = _raw(monkeypatch, layout=layout, held=["shift"])
        synth.send_text("A")
        assert [c[1] for c in run.calls] == ["type", "key"]
        assert run.calls[1][2:] == [f"{CODES['shift']}:1"]
        assert synth.take_undelivered() is False

    def test_a_real_chord_is_still_refused_off_us(self, monkeypatch):
        synth, run = _raw(monkeypatch, layout="fr")
        synth.send_key("z", modifiers=["ctrl"])
        synth.send_key("z", modifiers=["shift", "ctrl"])
        assert run.calls == []
        assert synth.take_undelivered() is True


class TestAChordCutShortOwesItsModifier:
    def test_the_next_key_is_not_sent_under_a_stuck_ctrl(self, monkeypatch):
        synth, run = _raw(monkeypatch, script=[None])  # the chord times out
        synth.send_key("s", modifiers=["ctrl"])
        assert synth._owed() == {"ctrl"}
        synth.send_key("BackSpace")
        assert run.calls[1] == ["ydotool", "key", f"{CODES['ctrl']}:0"]
        assert f"{CODES['BackSpace']}:1" in run.calls[2]
        assert synth._owed() == set()

    def test_a_modifier_we_hold_is_not_owed(self, monkeypatch):
        synth, run = _raw(monkeypatch, script=[None], held=["ctrl"])
        synth.send_key("s", modifiers=["ctrl"])
        assert synth._owed() == set()

    def test_a_chord_that_went_out_owes_nothing(self, monkeypatch):
        synth, run = _raw(monkeypatch)
        synth.send_key("s", modifiers=["ctrl"])
        assert synth._owed() == set()


class TestAFailedSelectionIsPutBack:
    def _replace(self, synth, n=250):
        synth.replace_text(n, "Hello ")

    def test_a_later_group_failing_collapses_what_was_selected(self, monkeypatch):
        synth, run = _raw(monkeypatch, script=[0, 1, 0, 0])
        self._replace(synth)
        assert not [c for c in run.calls if c[1] == "type"]
        # the failed group, its Shift-up, then the Right tap that drops the selection
        assert run.calls[-2] == ["ydotool", "key", f"{CODES['shift']}:0"]
        assert run.calls[-1] == ["ydotool", "key", f"{CODES['Right']}:1", f"{CODES['Right']}:0"]
        assert synth.take_undelivered() is True
        assert synth.take_nothing_delivered() is True

    def test_a_first_group_that_never_ran_needs_no_collapse(self, monkeypatch):
        synth, run = _raw(monkeypatch, script=[1])
        self._replace(synth, 5)
        assert not [c for c in run.calls if f"{CODES['Right']}:1" in c]
        assert synth.take_nothing_delivered() is True

    def test_a_killed_first_group_is_not_collapsed_and_stays_unknown(self, monkeypatch):
        # It may have sent no Left, and a Right with no selection moves the caret.
        synth, run = _raw(monkeypatch, script=[None])
        self._replace(synth, 5)
        assert run.calls[-1] == ["ydotool", "key", f"{CODES['shift']}:0"]
        assert not [c for c in run.calls if f"{CODES['Right']}:1" in c]
        assert synth.take_undelivered() is True
        assert synth.take_nothing_delivered() is False

    def test_a_held_shift_is_lifted_around_the_collapse(self, monkeypatch):
        synth, run = _raw(monkeypatch, script=[0, 1], held=["shift"])
        self._replace(synth, 150)
        assert run.calls[-1][2:] == [
            f"{CODES['shift']}:0",
            f"{CODES['Right']}:1",
            f"{CODES['Right']}:0",
            f"{CODES['shift']}:1",
        ]

    def test_a_collapse_that_fails_leaves_the_outcome_unknown(self, monkeypatch):
        synth, run = _raw(monkeypatch, script=[0, 1, 0, 1])
        self._replace(synth)
        assert synth.take_undelivered() is True
        assert synth.take_nothing_delivered() is False

    @pytest.mark.parametrize("killed", [None, -15], ids=["timeout", "sigterm"])
    def test_a_killed_first_group_either_way_stays_unknown(self, monkeypatch, killed):
        synth, run = _raw(monkeypatch, script=[killed])
        self._replace(synth, 5)
        assert not [c for c in run.calls if f"{CODES['Right']}:1" in c]
        assert synth.take_undelivered() is True
        assert synth.take_nothing_delivered() is False

    @pytest.mark.parametrize("tool", ["xdotool", "named"])
    def test_a_signalled_one_call_selection_stays_unknown(self, monkeypatch, tool):
        synth, run = _raw(monkeypatch, script=[-15])
        if tool == "xdotool":
            synth._tool = "xdotool"
        else:
            synth._ydotool_flavour = "named"
        self._replace(synth, 5)
        assert synth.take_undelivered() is True
        assert synth.take_nothing_delivered() is False

    def test_a_killed_xdotool_selection_is_not_collapsed(self, monkeypatch):
        synth, run = _raw(monkeypatch, script=[None])
        synth._tool = "xdotool"
        self._replace(synth, 5)
        assert len(run.calls) == 1
        assert synth.take_undelivered() is True
        assert synth.take_nothing_delivered() is False

    def test_a_killed_old_ydotool_selection_only_lifts_shift(self, monkeypatch):
        synth, run = _raw(monkeypatch, script=[None])
        synth._ydotool_flavour = "named"
        self._replace(synth, 5)
        assert run.calls[-1] == ["ydotool", "key", "shift"]
        assert synth.take_nothing_delivered() is False

    def test_a_failed_type_is_not_nothing_delivered(self, monkeypatch):
        synth, run = _raw(monkeypatch, script=[0, 1])  # selection fine, type fails
        self._replace(synth, 5)
        assert synth.take_undelivered() is True
        assert synth.take_nothing_delivered() is False


class TestAnUnrecognisedFlavour:
    def _unknown(self, monkeypatch, script, flavour=None):
        synth, run = _raw(monkeypatch, script=script)
        synth._ydotool_flavour = flavour
        synth._probe_retry_at = 1e12  # the probe is not asked again here
        return synth, run

    @staticmethod
    def _answering(monkeypatch, help_text, type_codes):
        """Probe answers *help_text*; each ``type`` takes the next exit code."""
        codes = list(type_codes)
        calls: List[List[str]] = []

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[1:3] == ["key", "--help"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=help_text, stderr="")
            code = codes.pop(0) if codes else 0
            return subprocess.CompletedProcess(cmd, code, stdout="", stderr="")

        monkeypatch.setattr(linux_mod, "_probe_keyboard_layout", lambda: "us")
        monkeypatch.setattr(linux_mod, "_run", run)
        synth = linux_mod.LinuxKeySynthesizer.__new__(linux_mod.LinuxKeySynthesizer)
        synth._tool = "ydotool"
        synth._ydotool_flavour = None
        synth._held_mods = set()
        synth._probe_retry_at = 1e12  # only the refusal may re-ask
        return synth, calls

    def test_a_refusal_from_zero_point_one_retries_without_escape(self, monkeypatch):
        usage = "Usage: key ... Each key sequence can be any number of modifiers"
        synth, calls = self._answering(monkeypatch, usage, [2, 0])
        synth.send_text("hi")
        types = [c for c in calls if c[1] == "type"]
        assert "--escape=0" in types[0] and "--escape=0" not in types[1]
        assert synth._ydotool_flavour == "named"
        assert synth.take_undelivered() is False

    def test_a_one_x_daemon_back_for_the_retry_stays_raw(self, monkeypatch):
        # Seen live on ydotool 1.0.4: the daemon was down for the probe and the
        # first type (exit 2), then up for the retry.  The old retry dropped
        # --escape=0, succeeded and cached "named", so Enter went out as
        # ``ydotool key enter`` and typed nothing.
        help_1x = "Syntax: <keycode>:<pressed>"
        synth, calls = self._answering(monkeypatch, help_1x, [2, 0])
        synth.send_text("C:\\notes")
        types = [c for c in calls if c[1] == "type"]
        assert all("--escape=0" in c for c in types) and len(types) == 2
        assert synth._ydotool_flavour == "raw"
        assert synth.take_undelivered() is False
        synth.send_key("Return")
        assert calls[-1] == ["ydotool", "key", f"{CODES['Return']}:1", f"{CODES['Return']}:0"]

    def test_a_probe_still_unsure_does_not_retry_or_cache(self, monkeypatch):
        no_daemon = "failed to connect socket `/run/user/1000/.ydotool_socket': Connection refused"
        synth, calls = self._answering(monkeypatch, no_daemon, [2, 0])
        synth.send_text("hi")
        assert len([c for c in calls if c[1] == "type"]) == 1
        assert synth._ydotool_flavour is None
        assert synth.take_undelivered() is True

    def test_a_known_generation_is_never_retried(self, monkeypatch):
        synth, run = self._unknown(monkeypatch, [2], flavour="raw")
        synth.send_text("hi")
        assert len(run.calls) == 1
        assert synth.take_undelivered() is True


class TestWithheldInputLogsOncePerTransition:
    def test_repeats_are_debug_and_payment_is_reported(self, monkeypatch, caplog):
        synth, run = _raw(monkeypatch, script=[1] * 4)
        synth._owed().add("ctrl")
        with caplog.at_level("DEBUG"):
            synth.send_key("a")
            caplog.clear()
            for _ in range(3):
                synth.send_key("a")
            assert [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")] == []
            synth.send_key("a")  # the script is spent: the key-up is paid
        assert any("paid" in r.getMessage() for r in caplog.records)
        assert synth._withheld_logged is False
