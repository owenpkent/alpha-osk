"""
Linux Key Synthesizer
======================

Implements key synthesis for Linux using **xdotool** (X11) or **ydotool**
(Wayland) as subprocess backends.

Backend Selection
-----------------
1. If ``xdotool`` is on ``$PATH`` and ``$WAYLAND_DISPLAY`` is *not* set →
   use xdotool (X11).
2. If ``ydotool`` is on ``$PATH`` → use ydotool (Wayland-compatible).
3. Otherwise → :meth:`is_available` returns False and all send methods
   log a warning and no-op.

Key Name Mapping
----------------
The bridge layer uses platform-neutral names (``"BackSpace"``, ``"Return"``,
``"F1"``, etc.).  These happen to match xdotool's X11 keysym names exactly,
so the Linux backend's key map is mostly pass-through.  ydotool does
not: 1.x takes raw keycodes (``_YDOTOOL_KEYCODES``) and 0.1.x takes its
own key names (``_YDOTOOL_NAMED_SPECIALS``); see "ydotool generations".

ydotool generations
-------------------
The two generations share a binary name and nothing else (``docs/build/LINUX.md``).
``LinuxKeySynthesizer._ydotool_mode`` tells them apart once, by running
``ydotool key --help``.  Neither has ``--key-down`` / ``--key-up``.

- 1.x (``"raw"``, v1.0.4 ``Client/tool_key.c``): ``ydotool key`` takes only
  ``<keycode>:<pressed>`` pairs, so a chord is ONE call listing every
  event.  Needs the ``ydotoold`` daemon.
- 0.1.x (``"named"``, v0.1.8 ``Tools/Key/Key.cpp``): ``ydotool key`` takes
  ``+``-joined names.  A sticky modifier cannot be held at the OS level.

Dependencies
------------
- ``xdotool``:  ``sudo apt install xdotool``
- ``ydotool``:  ``sudo apt install ydotool`` (needs ``ydotoold`` running)

See Also
--------
- ``base.py`` — abstract interface this class implements.
- ``docs/architecture/PLATFORM_ARCHITECTURE.md`` — design rationale.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from typing import Dict, List, Optional, Set

from .base import KeySynthesizerBase

_logger = logging.getLogger("LinuxKeySynthesizer")


# Map punctuation characters to their X11 keysym names.  xdotool's chord
# syntax (``ctrl+key``) uses ``+`` as the modifier separator and parses
# the action key as a keysym name — passing the literal ``-`` builds an
# ambiguous ``ctrl+-`` that doesn't trigger app shortcuts.  Mapping
# ``-`` → ``minus`` produces the canonical ``ctrl+minus`` form which
# browsers/editors handle as Ctrl+OEM_MINUS (zoom out, etc.).  Same
# story for ``=`` → ``equal`` and the rest of the symbol row.  Letters
# and digits don't need translation — xdotool accepts ``a`` and ``1``
# verbatim — so the map only carries the characters that conflict with
# the chord parser.
_CHAR_TO_KEYSYM: Dict[str, str] = {
    # Unshifted symbol row (US layout)
    "-": "minus",
    "=": "equal",
    "[": "bracketleft",
    "]": "bracketright",
    "\\": "backslash",
    ";": "semicolon",
    "'": "apostrophe",
    ",": "comma",
    ".": "period",
    "/": "slash",
    "`": "grave",
    " ": "space",
    # Shifted variants — the OSK upper layer routes these through
    # send_key when a non-shift modifier is also active (e.g. user has
    # Ctrl held and Shift toggled, then taps ``1`` which displays ``!``).
    "_": "underscore",
    "+": "plus",
    "{": "braceleft",
    "}": "braceright",
    "|": "bar",
    ":": "colon",
    '"': "quotedbl",
    "<": "less",
    ">": "greater",
    "?": "question",
    "~": "asciitilde",
    "!": "exclam",
    "@": "at",
    "#": "numbersign",
    "$": "dollar",
    "%": "percent",
    "^": "asciicircum",
    "&": "ampersand",
    "*": "asterisk",
    "(": "parenleft",
    ")": "parenright",
}


# Bounded so a hung xdotool/ydotool (dead X server, unresponsive display,
# wedged binary) can never freeze the on-screen keyboard: `_run` is called
# synchronously from Qt's UI thread on every keystroke. Normal synthesis
# completes in ~5-15ms (see the docstring below), so 2 seconds is two
# orders of magnitude of headroom for a slow-but-alive system while still
# bounding a wedged backend to a brief, recoverable stall instead of an
# indefinite freeze.
_SUBPROCESS_TIMEOUT_S = 2.0

# A long insert needs longer than that, and the kill leaves the text typed so
# far on screen.  The budget is a second of start-up plus a per-character
# allowance sized above each tool's own pace, capped so a wedged tool is
# still bounded.  It still runs on the UI thread: the keyboard does not
# respond while a long insert is typed (moving it off the thread is a
# separate change).
#   - ydotool 1.x: 20 ms key delay + 20 ms key hold per character by default
#     (v1.0.4 Client/tool_type.c), so 0.05 s leaves headroom.
#   - ydotool 0.1.x: about 12 ms per character (v0.1.8 Tools/Type/Type.cpp,
#     ``time_keydelay = 12``) plus a 100 ms start delay.
#   - xdotool: ``type`` defaults to 12 ms between keystrokes (xdotool(1),
#     ``--delay``); we pass none.
_TYPE_BASE_S = 1.0
_TYPE_CAP_S = 30.0
_PER_CHAR_RAW_S = 0.05
_PER_CHAR_FAST_S = 0.02
# ``ydotool key`` waits ``key_delay`` (default 12 ms, v1.0.4 tool_key.c) after
# every event, so a Shift+Left selection of N characters is 2N+2 events.
_PER_EVENT_RAW_S = 0.02

# How long to wait before asking an unanswered ``ydotool key --help`` again.
# The probe runs on the UI thread, so retrying on every key would stall each
# one by the full timeout while the binary is wedged.
_PROBE_RETRY_S = 30.0
# How long a layout answer is trusted.  The user can switch layouts, and a
# probe is up to four subprocess calls, so it is asked again only when a
# character chord (rare) is about to go out and the answer is this old.
_LAYOUT_TTL_S = 5.0
_PROBE_MARKER = "<keycode>:<pressed>"
# 0.1.x's own marker: the sentence its ``key`` usage ends with (v0.1.8
# Tools/Key/Key.cpp ShowHelp: "Each key sequence can be any number of modifiers
# and keys, separated by plus (+)").  1.x never prints it, and neither does the
# error 1.x's client prints when ydotoold is not running (v1.0.4
# Client/ydotool.c: "failed to connect socket ..."; that connect happens
# BEFORE `key --help` is dispatched, so the probe cannot tell 1.x from a
# missing daemon by its own output).
_PROBE_NAMED_MARKER = "Each key sequence can be any number of modifiers"

# A selection is split into groups of this many Left taps, each its own
# ``ydotool key`` call that presses and releases Shift itself.  At 1.x's
# 12 ms per event (v1.0.4 Client/tool_key.c ``key_delay = 12``) a group is
# 2 * 100 + 2 = 202 events, about 2.4 s, well inside its own deadline
# (``_deadline(202, 0.02)`` = 5.04 s), so a kill can never come while Shift
# is down except through a wedged tool, which the cleanup below covers.
_SELECT_GROUP = 100

# Linux input-event-codes (include/uapi/linux/input-event-codes.h), which is
# what ydotool 1.x's ``key`` takes.  Keyed by the names the bridge sends
# (``KeyboardBridge._SPECIAL_KEY_NAMES`` values), plus the character keys of
# a US layout and the four modifiers.
_YDOTOOL_KEYCODES: Dict[str, int] = {
    "Escape": 1,
    "1": 2,
    "2": 3,
    "3": 4,
    "4": 5,
    "5": 6,
    "6": 7,
    "7": 8,
    "8": 9,
    "9": 10,
    "0": 11,
    "-": 12,
    "=": 13,
    "BackSpace": 14,
    "Tab": 15,
    "q": 16,
    "w": 17,
    "e": 18,
    "r": 19,
    "t": 20,
    "y": 21,
    "u": 22,
    "i": 23,
    "o": 24,
    "p": 25,
    "[": 26,
    "]": 27,
    "Return": 28,
    "ctrl": 29,
    "a": 30,
    "s": 31,
    "d": 32,
    "f": 33,
    "g": 34,
    "h": 35,
    "j": 36,
    "k": 37,
    "l": 38,
    ";": 39,
    "'": 40,
    "`": 41,
    "shift": 42,
    "\\": 43,
    "z": 44,
    "x": 45,
    "c": 46,
    "v": 47,
    "b": 48,
    "n": 49,
    "m": 50,
    ",": 51,
    ".": 52,
    "/": 53,
    "alt": 56,
    "space": 57,
    "Caps_Lock": 58,
    "F1": 59,
    "F2": 60,
    "F3": 61,
    "F4": 62,
    "F5": 63,
    "F6": 64,
    "F7": 65,
    "F8": 66,
    "F9": 67,
    "F10": 68,
    "Num_Lock": 69,
    "Scroll_Lock": 70,
    "F11": 87,
    "F12": 88,
    "Print": 99,  # KEY_SYSRQ, the PrtSc key
    "Home": 102,
    "Up": 103,
    "Page_Up": 104,
    "Left": 105,
    "Right": 106,
    "End": 107,
    "Down": 108,
    "Page_Down": 109,
    "Insert": 110,
    "Delete": 111,
    "Pause": 119,
    "super": 125,  # KEY_LEFTMETA
    "F13": 183,
    "F14": 184,
    "F15": 185,
    "F16": 186,
    "F17": 187,
    "F18": 188,
    "F19": 189,
    "F20": 190,
    "F21": 191,
    "F22": 192,
    "F23": 193,
    "F24": 194,
}

# A shifted US-layout character is its base key with Shift held, which is how
# ``xdotool key question`` behaves too (libevdevPlus Table_UpperKeys is the
# same table).
_SHIFTED_BASE: Dict[str, str] = {
    "_": "-",
    "+": "=",
    "{": "[",
    "}": "]",
    "|": "\\",
    ":": ";",
    '"': "'",
    "<": ",",
    ">": ".",
    "?": "/",
    "~": "`",
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "^": "6",
    "&": "7",
    "*": "8",
    "(": "9",
    ")": "0",
}

# ydotool 0.1.x key names.  Key.cpp (v0.1.8) upper-cases each ``+``-separated
# token, looks it up in Table_ModifierKeys then Table_FunctionKeys
# (libevdevPlus v0.1.1 Resource.cpp), and otherwise resolves only the FIRST
# character of the token through Table_LowerKeys.  So a name that is not in
# the function table (``space``, ``Return``, ``Escape``) silently types its
# first letter, and every spelling here is one the tables really hold.
# F13 and up have no entry and are refused.
_YDOTOOL_NAMED_SPECIALS: Dict[str, str] = {
    "BackSpace": "backspace",
    "Return": "enter",
    "Escape": "esc",
    "Tab": "tab",
    "space": " ",  # Table_LowerKeys has ' '; the word "space" would type "s"
    "Left": "left",
    "Right": "right",
    "Up": "up",
    "Down": "down",
    "Delete": "delete",
    "Insert": "insert",
    "Home": "home",
    "End": "end",
    "Page_Up": "pageup",
    "Page_Down": "pagedown",
    "Print": "sysrq",
    "Pause": "pause",
    "Num_Lock": "numlock",
    "Scroll_Lock": "scrolllock",
    "Caps_Lock": "capslock",
    **{f"F{n}": f"f{n}" for n in range(1, 13)},
}
_YDOTOOL_MODIFIERS = ("ctrl", "alt", "shift", "super")


def _first_layout(text: str) -> Optional[str]:
    """The first layout of a comma-separated list, lowercased, or None if empty."""
    first = text.split(",")[0].strip().lower()
    return first or None


def _probe_keyboard_layout() -> Optional[str]:
    """The ACTIVE keyboard layout (``"us"``, ``"fr"``), or None if it cannot be told.

    Only sources that name the active layout count.  Tried in order:
    ``XKB_DEFAULT_LAYOUT`` when it names one layout; GNOME's ``gsettings``:
    a ``sources`` list of exactly one is that source, and with several the
    most-recently-used head counts only if it is still configured and
    ``per-window`` is off (with it on, or unreadable, each window keeps its
    own and nothing says which); IBus sources count but are never ``us``; on X11
    only, ``setxkbmap -query`` (under Wayland it describes XWayland's own
    keymap, which can say ``us`` while the compositor
    uses another layout).  ``localectl`` is deliberately absent: it reports
    the system default, not what the user switched to.  A list of several
    layouts with no way to tell which is active is unknown.  A variant stays
    attached to the name (``us(intl)``, or ``us+intl`` from gsettings), so
    dvorak, colemak and the like never equal plain ``us``.  Every command is
    bounded by ``_run``.
    """
    env = os.environ.get("XKB_DEFAULT_LAYOUT", "")
    # A list (``us,fr``) is a valid keymap whose active group the variable
    # does not say, so it is no answer: the probes below are asked instead.
    if env.strip() and "," not in env:
        variant = os.environ.get("XKB_DEFAULT_VARIANT", "").split(",")[0].strip()
        layout = _first_layout(env)
        return f"{layout}({variant})" if layout and variant else layout

    def _read(cmd: List[str]) -> str:
        result = _run(cmd, capture=True)
        return (result.stdout or "") if result and result.returncode == 0 else ""

    def _gsettings(key: str) -> List["tuple[str, str]"]:
        """Every (type, id) source in *key*, IBus included, so a count is true."""
        out = _read(["gsettings", "get", "org.gnome.desktop.input-sources", key])
        return [
            (m.group(1).strip().lower(), m.group(2).strip().lower())
            for m in re.finditer(r"\(\s*'([^']+)'\s*,\s*'([^']+)'\s*\)", out)
        ]

    def _xkb(source: "tuple[str, str]") -> Optional[str]:
        kind, name = source
        return name if kind == "xkb" else None

    def _from_gnome() -> Optional[str]:
        configured = _gsettings("sources")
        if len(configured) == 1:
            # The only source is the one in use, whatever the history says:
            # removing US in Settings can leave it first in mru-sources.
            return _xkb(configured[0])
        if not configured:
            return None
        if len(configured) > 1:
            # With per-window sources GNOME restores a window's own layout on
            # focus without touching mru-sources (gnome-shell 50.0
            # status/keyboard.js), so the list can start with us while the
            # focused window types AZERTY, where Ctrl+Z is Ctrl+W.  Nothing
            # public says which source that window has.
            per_window = _read(
                ["gsettings", "get", "org.gnome.desktop.input-sources", "per-window"]
            )
            if per_window.strip() != "false":
                return None
        recent = _gsettings("mru-sources")
        # The history counts only while its head is still a configured source.
        if recent and recent[0] in configured:
            return _xkb(recent[0])
        return None

    if os.environ.get("WAYLAND_DISPLAY"):
        return _from_gnome()

    text = _read(["setxkbmap", "-query"])
    layout_list: Optional[str] = None
    variant_list = ""
    for line in text.splitlines():
        name, _, value = line.partition(":")
        if name.strip().lower() == "layout":
            layout_list = value.strip()
        elif name.strip().lower() == "variant":
            variant_list = value.strip()
    if layout_list:
        if "," in layout_list:
            return _from_gnome()
        layout = _first_layout(layout_list)
        variant = variant_list.split(",")[0].strip()
        return f"{layout}({variant})" if layout and variant else layout
    return _from_gnome()


def _now() -> float:
    """Monotonic seconds; its own function so a test can move the clock."""
    return time.monotonic()


def _deadline(length: int, per_char_s: float) -> float:
    """The kill deadline for *length* characters (or key events), never below the default."""
    return min(_TYPE_CAP_S, max(_SUBPROCESS_TIMEOUT_S, _TYPE_BASE_S + length * per_char_s))


def _describe(cmd: List[str]) -> str:
    """Name a command by its tool and subcommand, never by its arguments.

    The arguments are typed content: ``send_text`` and ``replace_text``
    build ``xdotool type --clearmodifiers -- <text>``, so a record that
    carries ``cmd`` is a transcript of what the user typed, and privacy
    mode cannot gate it because privacy mode deliberately still types.
    The first two elements are always the binary and its subcommand.
    """
    return " ".join(cmd[:2]) if cmd else "(empty command)"


def _error_name(exc: BaseException) -> str:
    """The exception's class and errno, without its message.

    An exception string can quote the command (``TimeoutExpired`` repeats
    the whole argv), so only the class name and, for an ``OSError``, the
    errno reach the log. Those two are what a bug report needs: a missing
    binary reads ``FileNotFoundError (errno 2)`` either way.
    """
    errno_value = getattr(exc, "errno", None)
    name = type(exc).__name__
    if isinstance(errno_value, int):
        return f"{name} (errno {errno_value})"
    return name


def _run(
    cmd: List[str],
    *,
    timeout: Optional[float] = None,
    capture: bool = False,
    quiet: bool = False,
) -> Optional["subprocess.CompletedProcess[str]"]:
    """Run a key-synthesis command synchronously.

    Modifier events MUST be ordered correctly relative to the key events
    they wrap: if ``keydown ctrl`` / ``keyup ctrl`` are fired as
    ``subprocess.Popen`` with no wait, they race each other and the
    target app can see the ``keyup`` first, leaving Ctrl stuck held.
    ``subprocess.run`` blocks until the tool exits (~5 to 15 ms), which is
    negligible for key input and guarantees event ordering. The call is
    bounded by *timeout* (``_SUBPROCESS_TIMEOUT_S`` unless a long insert
    asks for more) so a wedged backend raises ``TimeoutExpired`` instead of
    blocking that thread forever.

    Returns the finished process, or ``None`` when it timed out or could not
    start.  With *capture* its stdout and stderr come back as text; only the
    flavour probe asks, and nothing captured is ever logged.

    A failure is logged by tool, subcommand and error class only (see
    ``_describe`` and ``_error_name``). ``alpha-osk.log`` is the file
    users attach to bug reports, and no record at INFO or above may carry
    typed content; the full command is what ``_log_send`` puts at DEBUG.

    *quiet* logs those failures at DEBUG: a retry of something already
    reported (an owed key-up) would otherwise repeat the same lines on
    every keystroke.
    """
    limit = _SUBPROCESS_TIMEOUT_S if timeout is None else timeout
    sink = subprocess.PIPE if capture else subprocess.DEVNULL
    try:
        result = subprocess.run(
            cmd,
            stdout=sink,
            stderr=sink,
            check=False,
            timeout=limit,
            text=capture,
            errors="replace" if capture else None,
        )
    except subprocess.TimeoutExpired:
        (_logger.debug if quiet else _logger.error)(
            "%s timed out after %.1fs", _describe(cmd), limit
        )
        return None
    except Exception as exc:
        (_logger.debug if quiet else _logger.error)(
            "%s failed: %s", _describe(cmd), _error_name(exc)
        )
        return None
    if result.returncode != 0 and not capture:
        # An incomplete insert is otherwise silent: the contract has no
        # return value, so the log is the only trace of it.
        (_logger.debug if quiet else _logger.warning)(
            "%s exited with status %d", _describe(cmd), result.returncode
        )
    return result


class LinuxKeySynthesizer(KeySynthesizerBase):
    """
    Linux key synthesis via xdotool (X11) or ydotool (Wayland).

    Attributes:
        _tool: Name of the detected tool (``"xdotool"`` or ``"ydotool"``),
               or ``None`` if neither is available.
        _ydotool_flavour: ``"raw"`` (ydotool 1.x), ``"named"`` (0.1.x), or
               ``None`` until the probe has answered.
    """

    # Class-level defaults so a test can build one with ``__new__``.
    _ydotool_flavour: Optional[str] = None
    _probe_retry_at: float = 0.0
    _named_hold_warned: bool = False
    # Modifiers this synthesizer holds at the OS (ydotool 1.x only).  Built
    # lazily per instance by ``_held``.
    _held_mods: Optional[Set[str]] = None
    # Modifiers whose key-up failed: no longer wanted down, but still down at
    # the device.  Paid (one ``key <code>:0`` call) before the next ydotool
    # call; see ``_pay_debts``.
    _owed_mods: Optional[Set[str]] = None
    # Set when ydotool input was withheld or its call failed; see
    # ``take_undelivered``.
    _undelivered: bool = False
    # True while every undelivered report since the last ``take_undelivered``
    # is one where nothing reached the target; see ``take_nothing_delivered``.
    _nothing_sent: bool = False
    # Whether the active layout is exactly US, and when that was asked
    # (``_layout_is_us``); the answer ages out after ``_LAYOUT_TTL_S``.
    _us_layout: Optional[bool] = None
    _us_layout_at: float = 0.0
    # Set once the owed-key-up state has been reported at WARNING, so the
    # keystrokes withheld behind it log at DEBUG until it is paid.
    _withheld_logged: bool = False
    _chord_refusal_logged: bool = False

    def __init__(self) -> None:
        self._tool = self._detect_tool()
        if self._tool:
            _logger.info("Linux key synthesizer ready: %s", self._tool)
        else:
            _logger.warning(
                "No key synthesis tool found. Install xdotool (X11) or ydotool (Wayland)."
            )

    # ------------------------------------------------------------------ #
    #  Detection
    # ------------------------------------------------------------------ #

    @staticmethod
    def _detect_tool() -> Optional[str]:
        """
        Detect the best available key synthesis tool.

        Prefers xdotool on X11, ydotool on Wayland.

        Returns:
            ``"xdotool"``, ``"ydotool"``, or ``None``.
        """
        is_wayland = bool(os.environ.get("WAYLAND_DISPLAY"))

        if is_wayland:
            # Prefer ydotool on Wayland
            if shutil.which("ydotool"):
                return "ydotool"
            if shutil.which("xdotool"):
                _logger.warning(
                    "Wayland detected but only xdotool found. "
                    "Some features may not work. Install ydotool."
                )
                return "xdotool"
        else:
            # X11 — prefer xdotool
            if shutil.which("xdotool"):
                return "xdotool"
            if shutil.which("ydotool"):
                return "ydotool"

        return None

    def _ydotool_mode(self) -> str:
        """``"raw"`` for ydotool 1.x, ``"named"`` for 0.1.x.

        Asked once, lazily, by running ``ydotool key --help`` and looking
        for 1.x's ``<keycode>:<pressed>`` syntax line (v1.0.4
        ``Client/tool_key.c::show_help``; 0.1.x prints its own usage).  The
        help text goes to stdout on 1.x and stderr on 0.1.x, so both are
        read, and the exit status is ignored (0.1.x exits -1 after help).

        The first call runs on the UI thread, bounded by the normal
        timeout, inside the first key press.  Both generations are
        recognised by a positive marker and then cached for good.  Anything
        else (the binary would not start, timed out, printed nothing, or
        printed a daemon error because the keyboard started before
        ``ydotoold``, which 1.x's client checks before it dispatches
        ``--help``) is "unknown": assume ``"raw"``, since 1.x is what
        current distributions ship, but do NOT cache, and retry no sooner
        than ``_PROBE_RETRY_S`` later so a wedged tool does not stall every
        key.
        """
        if self._ydotool_flavour is not None:
            return self._ydotool_flavour
        if _now() < self._probe_retry_at:
            return "raw"
        result = _run(["ydotool", "key", "--help"], capture=True)
        text = ((result.stdout or "") + (result.stderr or "")) if result else ""
        if _PROBE_MARKER in text:
            self._ydotool_flavour = "raw"
        elif _PROBE_NAMED_MARKER in text:
            self._ydotool_flavour = "named"
        else:
            self._probe_retry_at = _now() + _PROBE_RETRY_S
            _logger.warning("Could not tell which ydotool this is; assuming 1.x")
            return "raw"
        _logger.info("ydotool generation: %s keys", self._ydotool_flavour)
        return self._ydotool_flavour

    def _layout_is_us(self) -> bool:
        """True only if the first active layout is plain ``us`` (cached, lazy).

        ydotool sends keycodes, which are positions on a US keyboard, so a
        character chord is only the shortcut the user meant on a US layout.
        Unknown counts as not US.  The user can switch layouts, so the answer
        is asked again once it is ``_LAYOUT_TTL_S`` old; a probe is several
        subprocess calls and must never run per keystroke, and only a
        character chord or a held-Shift capital asks.
        """
        now = _now()
        if self._us_layout is None or now - self._us_layout_at >= _LAYOUT_TTL_S:
            self._us_layout = _probe_keyboard_layout() == "us"
            self._us_layout_at = now
        return self._us_layout

    # ------------------------------------------------------------------ #
    #  Interface implementation
    # ------------------------------------------------------------------ #

    def is_available(self) -> bool:
        """True if xdotool or ydotool is on $PATH."""
        return self._tool is not None

    def backend_name(self) -> str:
        """Return ``"xdotool"``, ``"ydotool"``, or ``"none"``."""
        return self._tool or "none"

    # ------------------------------------------------------------------ #
    #  ydotool key translation
    # ------------------------------------------------------------------ #

    @staticmethod
    def _split_shift(key_name: str) -> "tuple[str, bool]":
        """Reduce a key name to an unshifted one, and whether Shift is owed.

        ``?`` is ``/`` with Shift, and an upper-case letter is its lower
        case with Shift; a literal space is ``space``.
        """
        if key_name == " ":
            return "space", False
        if key_name in _SHIFTED_BASE:
            return _SHIFTED_BASE[key_name], True
        if len(key_name) == 1 and key_name.isalpha() and key_name.isupper():
            return key_name.lower(), True
        return key_name, False

    def _held(self) -> Set[str]:
        """The modifiers we hold at the OS right now (raw ydotool only)."""
        if self._held_mods is None:
            self._held_mods = set()
        return self._held_mods

    def _owed(self) -> Set[str]:
        """Modifiers the device still has down although we meant to release them."""
        if self._owed_mods is None:
            self._owed_mods = set()
        return self._owed_mods

    def _pay_debts(self) -> bool:
        """Retry the key-ups that failed earlier; True when none is still owed.

        The base contract returns nothing, so a failed release cannot be
        reported; this heals it instead.  With nothing owed it costs no call.

        A caller that sends ordinary input must NOT send it when this returns
        False (``_held_back``): the device may still have an unwanted
        modifier down, and a Backspace under a stuck Ctrl deletes a word.
        Exempt, because each is consistent with that device state:
        ``release_modifier`` and ``reset_modifier_state`` (they are attempts
        to pay), ``hold_modifier`` (a key-down), and a chord that NAMES the
        owed modifier (it presses it, and ends by releasing it, which pays).
        """
        owed = self._owed()
        if not owed:
            self._note_paid()
            return True
        argv = ["ydotool", "key", *[f"{_YDOTOOL_KEYCODES[n]}:0" for n in sorted(owed)]]
        if self._succeeded(_run(argv, quiet=self._withheld_logged)):
            owed.clear()
            self._note_paid()
            return True
        self._note_withheld("A modifier key-up is still owed to ydotool")
        return False

    def _note_withheld(self, message: str) -> None:
        """Report that input is withheld: WARNING once, DEBUG for every repeat.

        Every keystroke while a key-up stays owed used to log four or five
        lines.  The transition is what a bug report needs.
        """
        if self._withheld_logged:
            _logger.debug(message)
        else:
            self._withheld_logged = True
            _logger.warning(message)

    def _note_paid(self) -> None:
        if self._withheld_logged:
            self._withheld_logged = False
            _logger.info("The owed modifier key-up was paid; input resumes")

    def _mark_undelivered(self, *, nothing_sent: bool) -> None:
        """Record that input may not have arrived.

        *nothing_sent* is True when the target is certainly untouched
        (withheld, no key code, a selection that never started or was put
        back); one call that might have landed makes the whole report
        uncertain.
        """
        self._nothing_sent = nothing_sent and (self._nothing_sent or not self._undelivered)
        self._undelivered = True

    def _repay(self, names: Set[str]) -> Set[str]:
        """Release *names*; the ones still down afterwards."""
        argv = ["ydotool", "key", *[f"{_YDOTOOL_KEYCODES[n]}:0" for n in sorted(names)]]
        return set() if self._succeeded(_run(argv)) else set(names)

    def _held_back(self) -> bool:
        """Pay any debt; True (and a warning) if input must be dropped for now."""
        if self._pay_debts():
            return False
        self._note_withheld("Input dropped: a modifier may still be down at the device")
        self._mark_undelivered(nothing_sent=True)
        return True

    def take_undelivered(self) -> bool:
        """True, once, if ydotool input since the last call may not have arrived.

        Set when input is withheld behind an owed modifier, when a key has
        no code to send, and when a ``key`` or ``type`` call fails or times
        out.  The send methods return nothing, so this is how the bridge
        learns that the text it just recorded is not on screen; without it
        a withheld ``h`` stayed in the typed prefix and the next pill typed
        only the rest of its word.  xdotool is tracked only for the
        selection ``replace_text`` makes; its other calls are trusted.
        """
        undelivered, self._undelivered = self._undelivered, False
        return undelivered

    def take_nothing_delivered(self) -> bool:
        """True, once, if the last undelivered report left the target untouched.

        Asked right after ``take_undelivered`` returned True.  "Untouched" is
        a promise: input was withheld before it was sent, or a selection
        failed and was put back.  A ``type`` or chord that failed after it
        started might have landed, so it is not.
        """
        nothing, self._nothing_sent = self._nothing_sent, False
        return nothing

    def withholding_input(self) -> bool:
        """True while a modifier key-up is owed to ydotool and cannot be paid.

        The test ``_held_back`` applies inside a send (the debt is retried
        first), asked ahead of the send so the bridge can refuse the
        keystroke before it records it.  Nothing was attempted, so this
        does not mark input as undelivered.
        """
        return self._tool == "ydotool" and not self._pay_debts()

    @staticmethod
    def _succeeded(result: "Optional[subprocess.CompletedProcess[str]]") -> bool:
        return result is not None and result.returncode == 0

    @staticmethod
    def _may_have_run(result: "Optional[subprocess.CompletedProcess[str]]") -> bool:
        """True if a failed call may have sent some of its events.

        A timeout (``None``) or a signal (a negative return code) can stop
        the tool part way; a positive exit is ydotool or xdotool refusing
        before it sent anything.
        """
        return result is None or result.returncode < 0

    def _ydotool_key_argv(
        self, key_name: str, modifiers: List[str], mode: str
    ) -> "Optional[tuple[List[str], List[str]]]":
        """The ``ydotool key`` argv for one chord and the modifiers it releases.

        None if it cannot be sent.  Every modifier the chord names is
        pressed, whether or not we hold it or still owe it a key-up: what
        we believe is down may not be, because a restarted ``ydotoold``
        creates a fresh virtual device with no key down (v1.0.4
        Daemon/ydotoold.c), and there a chord that trusted the belief sent
        a bare ``s`` over the selection.  A key-down for a key already down
        changes nothing.  Only the modifiers we do not hold are released
        afterwards, which also pays an owed key-up.

        Never sends a name it cannot translate: on 1.x that would be
        keycode 0 and on 0.1.x its first letter, both silent wrong output.
        """
        base, shift = self._split_shift(key_name)
        mods = list(modifiers)
        if shift and "shift" not in mods:
            mods.append("shift")
        if any(m not in _YDOTOOL_MODIFIERS for m in mods):
            return None
        if mods and len(base) == 1 and not self._layout_is_us():
            # The code is a US key position: off a US layout Ctrl+Z would
            # press whatever sits there (AZERTY: Ctrl+W).  A named key
            # (Tab, arrows, F-keys) is the same on every layout.
            if not self._chord_refusal_logged:
                self._chord_refusal_logged = True
                _logger.warning(
                    "ydotool chords on character keys are refused unless the layout is US"
                )
            return None
        if mode == "raw":
            code = _YDOTOOL_KEYCODES.get(base)
            if code is None:
                return None
            # A modifier we already hold is not released: the closing key-up
            # would drop the lock the bridge still shows (the Windows
            # synthesizer's _modifier_already_held, same intent).  It is
            # still pressed, see the docstring.
            wrap = [m for m in mods if m not in self._held()]
            events = [f"{_YDOTOOL_KEYCODES[m]}:1" for m in mods]
            events += [f"{code}:1", f"{code}:0"]
            events += [f"{_YDOTOOL_KEYCODES[m]}:0" for m in reversed(wrap)]
            return ["ydotool", "key", *events], wrap
        # Named mode: a character key goes out as itself, because the table
        # reads only a token's first character.
        if base in _YDOTOOL_NAMED_SPECIALS:
            spelling = _YDOTOOL_NAMED_SPECIALS[base]
        elif len(base) == 1 and base in _YDOTOOL_KEYCODES and base not in _YDOTOOL_MODIFIERS:
            spelling = base
        else:
            return None
        return ["ydotool", "key", "+".join([*mods, spelling])], []

    def _ydotool_modifier_argv(self, names: List[str], pressed: bool) -> Optional[List[str]]:
        """``ydotool key`` argv that presses or releases modifiers (1.x only)."""
        if self._ydotool_mode() != "raw":
            if not self._named_hold_warned:
                self._named_hold_warned = True
                _logger.warning(
                    "ydotool 0.1.x cannot hold a modifier; sticky modifiers act on the OS "
                    "only through chords. Install ydotool 1.x for held modifiers."
                )
            return None
        return ["ydotool", "key", *[f"{_YDOTOOL_KEYCODES[n]}:{int(pressed)}" for n in names]]

    def send_key(
        self,
        key_name: str,
        modifiers: Optional[List[str]] = None,
        hold_seconds: float = 0.0,
    ) -> None:
        """
        Send a single key event, optionally with modifier keys.

        For xdotool the modifiers are joined with ``+`` to form a chord
        string (e.g. ``ctrl+shift+c``).  For ydotool the chord is one call
        in the syntax of the installed generation (see the module docs).

        Args:
            key_name: Platform-neutral key name (xdotool keysym).
            modifiers: Optional list of ``"ctrl"``, ``"alt"``, ``"shift"``,
                       ``"win"`` strings.
            hold_seconds: When > 0, hold the action key down for this long
                       (game-compat path, see the base class).  Implemented
                       for xdotool via ``keydown`` → sleep → ``keyup``;
                       ignored on ydotool, which has no key-down option and
                       falls back to the normal press+release.
        """
        if not self._tool:
            # The key name is what the user pressed: the bridge's chord path
            # hands the typed letter through here. It stays out of the log.
            _logger.warning("No synth tool: cannot send key")
            return

        modifiers = modifiers or []
        # Map "win" → "super" for xdotool
        mapped_mods = [("super" if m == "win" else m) for m in modifiers]

        if self._tool == "ydotool":
            mode = self._ydotool_mode()
            if not self._pay_debts():
                named = {*mapped_mods, *(["shift"] if self._split_shift(key_name)[1] else [])}
                if self._owed() - named:
                    self._note_withheld("Input dropped: a modifier may still be down at the device")
                    self._mark_undelivered(nothing_sent=True)
                    return
            built = self._ydotool_key_argv(key_name, mapped_mods, mode)
            if built is None:
                # Name the fact, never the key: it may be a typed letter.
                _logger.warning("ydotool has no key code for the requested key; nothing sent")
                self._mark_undelivered(nothing_sent=True)
                return
            argv, released = built
            self._log_send(f"{' '.join(argv)}")
            timeout = _deadline(len(argv) - 2, _PER_EVENT_RAW_S) if mode == "raw" else None
            if self._succeeded(_run(argv, timeout=timeout)):
                self._owed().difference_update(released)
            else:
                self._mark_undelivered(nothing_sent=False)
                # A kill between the key-down and the key-up leaves the
                # chord's own modifiers down at the device; owing them gets
                # them released before any other key, so the next Backspace
                # does not run under a stuck Ctrl.
                self._owed().update(released)
            return

        # Translate literal punctuation to the X11 keysym name so the
        # chord parser doesn't trip on the ``+`` separator (``ctrl+-``
        # is malformed; ``ctrl+minus`` is canonical).  Letters/digits
        # pass through unchanged.
        action_key = _CHAR_TO_KEYSYM.get(key_name, key_name)

        # Game-compat held path (xdotool only): hold the action key down for
        # hold_seconds so a frame-polling game observes the press.  Modifiers
        # are held around the action key via keydown/keyup.
        if hold_seconds > 0 and self._tool == "xdotool":
            for mod in mapped_mods:
                _run(["xdotool", "keydown", mod])
            self._log_send(f"xdotool keydown {action_key} (held {hold_seconds * 1000:.0f}ms)")
            _run(["xdotool", "keydown", "--clearmodifiers", action_key])
            time.sleep(hold_seconds)
            _run(["xdotool", "keyup", action_key])
            for mod in reversed(mapped_mods):
                _run(["xdotool", "keyup", mod])
            return

        if mapped_mods:
            combo = "+".join(mapped_mods + [action_key])
            self._log_send(f"xdotool key {combo}")
            _run(["xdotool", "key", "--clearmodifiers", combo])
        else:
            self._log_send(f"xdotool key {action_key}")
            _run(["xdotool", "key", "--clearmodifiers", action_key])

    def _type_argv(self, text: str) -> "tuple[List[str], float]":
        """The ``type`` argv and its kill deadline for the active tool.

        ``--`` ends option parsing for both tools' ``type`` subcommand, so
        typed text that happens to equal a recognised flag (e.g.
        ``--help``) is sent as literal data instead of being parsed as an
        option and silently dropped.  xdotool's ``type`` (getopt_long_only)
        and ydotool's (getopt_long, and boost program_options on 0.1.x)
        all honour it.

        ydotool 1.x also needs ``--escape=0``, before the ``--``: it
        processes backslash escapes in command-line text by default (``\\n``
        is Enter, ``\\t`` Tab, other pairs are dropped), so ``C:\\notes``
        would type ``C:``, Enter, ``otes`` (v1.0.4 ``Client/tool_type.c``).
        0.1.x has no such option and rejects an unknown one without typing.
        """
        if self._tool == "xdotool":
            return (
                ["xdotool", "type", "--clearmodifiers", "--", text],
                _deadline(len(text), _PER_CHAR_FAST_S),
            )
        if self._ydotool_mode() == "raw":
            return (
                ["ydotool", "type", "--escape=0", "--", text],
                _deadline(len(text), _PER_CHAR_RAW_S),
            )
        return (["ydotool", "type", "--", text], _deadline(len(text), _PER_CHAR_FAST_S))

    def send_text(self, text: str) -> None:
        """
        Type a string of text using ``xdotool type`` / ``ydotool type``.

        The contract returns nothing, so a timeout or non-zero exit is only
        logged (by ``_run``, without the text): the bridge cannot learn that
        an insert came out short.  A long insert runs on the calling (UI)
        thread for as long as it takes to type.

        Args:
            text: The Unicode string to type.
        """
        if not self._tool:
            return

        if (
            self._tool == "ydotool"
            and len(text) == 1
            and "shift" in self._held()
            and self._ydotool_mode() == "raw"
            and self._layout_is_us()
        ):
            # ``type`` presses and releases Shift around a capital (v1.0.4
            # Client/tool_type.c ``type_char``), which would drop the Shift
            # we hold.  A character that needs Shift while we hold it goes
            # out as plain key events instead; the held Shift supplies it.
            base, needs_shift = self._split_shift(text)
            if needs_shift and base in _YDOTOOL_KEYCODES:
                # Key codes are US positions, so only a confirmed plain US
                # layout may type the capital as events; elsewhere ``type``
                # (which maps the character) runs and the Shift is put back.
                self.send_key(text)
                return

        self._type(text)

    def _type(self, text: str) -> None:
        """Run the ``type`` call, keeping a Shift we hold down across it.

        ``ydotool type`` only ever presses left-Shift, for capitals and
        shifted punctuation (v1.0.4 Client/tool_type.c; Ctrl and Alt are
        never touched).  If we hold Shift, it is re-asserted with a lone
        ``42:1`` afterwards so the device matches ``_held()`` again.  Between
        the two calls the device is briefly unshifted; that is accepted
        because the alternative, splitting the text into per-character key
        events, is far slower for a long insert on the UI thread.
        """
        argv, timeout = self._type_argv(text)
        self._log_send(f"{argv[0]} type '{text}'")
        if self._tool != "ydotool":
            _run(argv, timeout=timeout)
            return
        if self._held_back():
            return
        result = _run(argv, timeout=timeout)
        if (
            result is not None
            and result.returncode != 0
            and self._ydotool_flavour is None
            and "--escape=0" in argv
        ):
            # The flavour probe was unrecognised and 1.x was assumed.  An
            # immediate refusal is either a 0.1.x that does not know
            # ``--escape`` or a 1.x whose ydotoold was down (it exits 2 before
            # parsing options).  Nothing was typed either way, so ask the probe
            # again now and retry once in the syntax it names.  A retry that
            # merely succeeds proves nothing: a daemon that came back in
            # between would accept 0.1.x's argv too, and caching "named" from
            # it sent every later key as a name 1.x reads as keycode 0.
            self._probe_retry_at = 0.0
            self._ydotool_mode()
            if self._ydotool_flavour is not None:
                argv, timeout = self._type_argv(text)
                result = _run(argv, timeout=timeout)
        if not self._succeeded(result):
            self._mark_undelivered(nothing_sent=False)
        if "shift" in self._held():
            _run(["ydotool", "key", f"{_YDOTOOL_KEYCODES['shift']}:1"])

    def hold_modifier(self, key_name: str) -> None:
        """Send a modifier key-down so it stays held at the OS level.

        Super/Meta is deliberately *never* held on Linux. While Super is
        held, X11/Wayland window managers grab the pointer for window
        move/resize gestures (Super+drag = move, Super+right-button =
        resize), so every mouse click — including clicks on the OSK's own
        keys — is swallowed as a WM gesture instead of reaching the
        keyboard. The user then can't tap Win again to release it and is
        stuck. We skip the hold; Super+<key> combos (Win+D, Win+L,
        Win+arrow) still work because send_key() emits them as an atomic
        chord. (Holding Super buys nothing
        anyway — you can't Super+drag from an on-screen keyboard.)

        ydotool 1.x holds with a lone ``<code>:1``; ydotool 0.1.x cannot
        hold anything, so there this is a logged no-op.
        """
        if not self._tool:
            return
        if key_name in ("win", "super"):
            return
        if self._tool == "xdotool":
            self._log_send(f"xdotool keydown {key_name}")
            _run(["xdotool", "keydown", key_name])
        elif self._tool == "ydotool":
            argv = (
                self._ydotool_modifier_argv([key_name], True)
                if (key_name in _YDOTOOL_MODIFIERS)
                else None
            )
            if argv is not None:
                # Always send the key-down, owed or not: a restarted ydotoold
                # has a fresh virtual device with nothing down (v1.0.4
                # Daemon/ydotoold.c), and a key-down for a key already down is
                # harmless.  Other debts are retried first (the result does
                # not matter: a hold is a key-down and may go out).
                others = self._owed() - {key_name}
                if others:
                    self._owed().difference_update(others)
                    self._owed().update(self._repay(others))
                self._log_send(" ".join(argv))
                if self._succeeded(_run(argv)):
                    self._held().add(key_name)
                    self._owed().discard(key_name)

    def release_modifier(self, key_name: str) -> None:
        """Send a modifier key-up to release a held modifier.

        Kept functional for ``win``/``super`` even though ``hold_modifier``
        never holds it: issuing a ``keyup super`` is a harmless no-op when
        Super isn't down, and acts as defensive cleanup if Super ever got
        stuck (e.g. a physical Super key, or an external grab).
        """
        if not self._tool:
            return
        mapped = "super" if key_name == "win" else key_name
        if self._tool == "xdotool":
            self._log_send(f"xdotool keyup {mapped}")
            _run(["xdotool", "keyup", mapped])
        elif self._tool == "ydotool":
            argv = (
                self._ydotool_modifier_argv([mapped], False)
                if (mapped in _YDOTOOL_MODIFIERS)
                else None
            )
            if argv is not None:
                if mapped in self._owed():
                    # Its key-up is the debt: paying it is this release.
                    self._pay_debts()
                    return
                self._pay_debts()  # best effort; the release goes out regardless
                self._log_send(" ".join(argv))
                if self._succeeded(_run(argv)):
                    self._held().discard(mapped)
                elif mapped in self._held():
                    # Still down at the device: owe the key-up, retried before
                    # the next call (the keycap may read off until then).
                    self._held().discard(mapped)
                    self._owed().add(mapped)
                    _logger.warning("A modifier key-up failed; it will be retried")

    def hold_key(self, key_name: str) -> bool:
        """Send a key-down for an arbitrary key so it stays held at the OS level."""
        if not self._tool or key_name in ("win", "super"):
            return False
        if self._tool == "xdotool":
            action_key = _CHAR_TO_KEYSYM.get(key_name, key_name)
            self._log_send(f"xdotool keydown {action_key}")
            return self._succeeded(_run(["xdotool", "keydown", action_key]))
        if self._tool == "ydotool" and self._ydotool_mode() == "raw":
            base, _ = self._split_shift(key_name)
            code = _YDOTOOL_KEYCODES.get(base)
            if code is not None:
                argv = ["ydotool", "key", f"{code}:1"]
                self._log_send(" ".join(argv))
                return self._succeeded(_run(argv))
        return False

    def release_key(self, key_name: str) -> None:
        """Send a key-up for a previously held key."""
        if not self._tool or key_name in ("win", "super"):
            return
        if self._tool == "xdotool":
            action_key = _CHAR_TO_KEYSYM.get(key_name, key_name)
            self._log_send(f"xdotool keyup {action_key}")
            _run(["xdotool", "keyup", action_key])
        elif self._tool == "ydotool" and self._ydotool_mode() == "raw":
            base, _ = self._split_shift(key_name)
            code = _YDOTOOL_KEYCODES.get(base)
            if code is not None:
                argv = ["ydotool", "key", f"{code}:0"]
                self._log_send(" ".join(argv))
                _run(argv)

    def reset_modifier_state(self) -> None:
        """Release Ctrl/Alt/Shift/Super at the X server / Wayland compositor.

        Safe to call at startup; each ``keyup`` is a no-op if the
        modifier wasn't held. See the base class docstring for why you
        must NOT call this during interactive typing.
        """
        if not self._tool:
            return
        modifiers = ("ctrl", "alt", "shift", "super")
        _logger.info("Resetting OS modifier state (defensive keyup)")
        if self._tool == "ydotool":
            # 0.1.x cannot hold a modifier, so there is nothing to reset and
            # no reason to warn about it at every start.
            # The probe already ran here before this change (through
            # ``_ydotool_modifier_argv``), so asking first moves nothing.
            if self._ydotool_mode() != "raw":
                return
            # One call: ydotool 1.x pays a delay per event, not per process.
            argv = self._ydotool_modifier_argv(list(modifiers), False)
            if argv is not None:
                if self._succeeded(_run(argv)):
                    self._held().clear()
                    self._owed().clear()
                else:
                    # Unconfirmed: whatever we held stays owed.
                    self._owed().update(self._held())
                    self._held().clear()
            return
        for mod in modifiers:
            _run(["xdotool", "keyup", mod])

    def send_combination(self, keys: List[str]) -> None:
        """
        Send a multi-key chord (e.g. Ctrl+Alt+Delete).

        Args:
            keys: Ordered list of key names. Modifiers first, action key
                  last.
        """
        if not keys:
            return
        # Last key is the action key; everything before is a modifier
        *modifiers, action_key = keys
        self.send_key(action_key, modifiers=modifiers if modifiers else None)

    def _collapse_selection(self) -> bool:
        """Drop a half-made Shift+Left selection (ydotool 1.x) without deleting anything.

        The selection runs leftwards from the caret, so Right collapses it to
        its right end: the caret's old place.  Shift must be up first, or the
        arrow would extend it; a Shift we hold is lifted around the tap and
        put back.  True if the tap went out.

        Only call it when a selection certainly exists: with none, Right
        moves the caret one character instead, and a retried Save then
        replaced the wrong span (``helo!`` became ``hHello``).
        """
        right = _YDOTOOL_KEYCODES["Right"]
        shift = _YDOTOOL_KEYCODES["shift"]
        events = [f"{right}:1", f"{right}:0"]
        if "shift" in self._held():
            events = [f"{shift}:0", *events, f"{shift}:1"]
        return self._succeeded(_run(["ydotool", "key", *events]))

    def _select_raw(self, count: int) -> bool:
        """Shift+Left x *count* on ydotool 1.x, in bounded groups.

        Each group is its own call that presses Shift, and releases it
        unless we hold it (see ``_ydotool_key_argv`` for why a held Shift is
        pressed again: without it a restarted daemon moved the caret
        instead of selecting, and the replacement landed beside the old
        text).  A group that times out, will not start or exits non-zero
        gets a lone Shift-up so the target is not left with Shift down, and
        ends the selection.  What earlier groups selected is collapsed again
        so the user's next key does not overwrite it; a killed first group
        is not, because it may have selected nothing (see
        ``_collapse_selection``).
        """
        if self._held_back():
            return False
        left = _YDOTOOL_KEYCODES["Left"]
        shift = _YDOTOOL_KEYCODES["shift"]
        owned = "shift" not in self._held()
        remaining = count
        selected_any = False
        while remaining > 0:
            n = min(remaining, _SELECT_GROUP)
            events = [f"{shift}:1"]
            events += [f"{left}:1", f"{left}:0"] * n
            if owned:
                events.append(f"{shift}:0")
            result = _run(
                ["ydotool", "key", *events], timeout=_deadline(len(events), _PER_EVENT_RAW_S)
            )
            if not self._succeeded(result):
                shift_up = True
                if owned:
                    shift_up = self._succeeded(_run(["ydotool", "key", f"{shift}:0"]))
                    if not shift_up:
                        self._owed().add("shift")
                # A group that refused (a positive exit) never ran.  After a
                # whole group, a selection certainly exists and Right puts it
                # back.  A first group that was killed (timed out or
                # signalled) may have sent some, all or none of its Lefts, so
                # a Right could move the caret instead: leave it and report
                # the outcome unknown so the user checks the text.
                if selected_any:
                    restored = shift_up and self._collapse_selection()
                else:
                    restored = shift_up and not self._may_have_run(result)
                self._mark_undelivered(nothing_sent=restored)
                return False
            selected_any = True
            remaining -= n
        return True

    def replace_text(self, backspace_count: int, text: str) -> None:
        """Atomically select-and-replace *backspace_count* chars with *text*.

        Mirrors the Windows SendInput path: select N characters with
        Shift+Left, then type the replacement so the selection is
        overwritten in one motion.  Using Shift+Left instead of
        Backspace keeps the input non-empty — Slack/Teams close their
        compose area when a field is emptied between keystrokes.

        xdotool: a single ``xdotool key`` invocation runs N ``shift+Left``
        chords in order; each chord is applied-then-released atomically
        by xdotool, so no stray modifier can leak out if the process is
        killed mid-call.  Shelling out twice (one ``key`` + one ``type``)
        is still race-free because `_run` blocks on each command.

        ydotool: neither generation has ``--key-down`` / ``--key-up``, so
        the selection is ``key`` calls.  On 1.x each call (at most
        ``_SELECT_GROUP`` taps) lists Shift down, the Left taps and Shift
        up as raw events; on 0.1.x one call carries N ``shift+left``
        chords.  Either way the shift is released inside the same process.

        If a selection call fails the replacement is NOT typed: it would
        land beside the old text rather than over it.
        """
        if not self._tool:
            return
        if backspace_count <= 0:
            self.send_text(text)
            return

        if self._tool == "xdotool":
            chords = ["shift+Left"] * backspace_count
            self._log_send(f"xdotool key shift+Left×{backspace_count} + type '{text}'")
            sel = _run(["xdotool", "key", "--clearmodifiers", *chords])
            selected = self._succeeded(sel)
            if not selected:
                # The bridge must not learn a word that never appeared.  A
                # killed call may have selected none of its chords, so it is
                # not collapsed (see _collapse_selection) and stays unknown.
                self._mark_undelivered(nothing_sent=not self._may_have_run(sel))
        elif self._ydotool_mode() == "raw":
            self._log_send(f"ydotool shift+Left×{backspace_count} + type '{text}'")
            selected = self._select_raw(backspace_count)
        else:
            argv = ["ydotool", "key", *["shift+left"] * backspace_count]
            self._log_send(f"ydotool shift+Left×{backspace_count} + type '{text}'")
            # One call carries every chord, each about four events at 0.1.x's
            # pace, so the default 2 s would kill a long selection half way.
            sel = _run(argv, timeout=_deadline(backspace_count, _PER_CHAR_RAW_S))
            selected = self._succeeded(sel)
            if not selected:
                # A kill mid-chord can leave Shift down; a bare tap puts it up.
                _run(["ydotool", "key", "shift"])
                # Not collapsed, for the reason the xdotool branch gives.
                self._mark_undelivered(nothing_sent=not self._may_have_run(sel))
        if not selected:
            # Typing now would insert beside the old text instead of over it.
            _logger.error("Selecting the text to replace failed; replacement not typed")
            return
        if text:
            self._type(text)
