"""The focus probe: UI Automation on its own thread, never the keyboard's.

A target that is slow to answer UIA (Thunderbird was measured at 317 ms)
used to hold every keystroke that asked.  The probe owns the asking now:
a keystroke waits a bounded time for a fresh reading, the polls read the
stored one, and a reading that lands late is applied when it lands.
These tests drive the probe with a fake detector whose answer can be
delayed, and the bridge with a probe over that detector.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from src import keyboard_bridge as kb
from src.keyboard_bridge import KeyboardBridge
from src.platform import password_detect
from src.platform.focus_probe import FocusProbe, FocusReading
from src.snippets import SnippetStore
from tests.qt_settings_scope import TEST_APP, TEST_ORG

STALL_S = 0.3
# What a keystroke may cost while the target stalls: the 25 ms request
# budget plus scheduling slack on a loaded CI shard.
KEYSTROKE_BUDGET_S = 0.15
WINDOW = 100
OTHER_WINDOW = 200


class FakeDetector:
    """A detector whose answer, delay and identity the test controls."""

    def __init__(self, *, token: str | None = "A", is_password: bool = False, delay_s: float = 0.0):
        self.token = token
        self.is_password = is_password
        self.delay_s = delay_s
        self.reads = 0
        self.read_on: set[int] = set()
        self.closed_on: int | None = None

    def read_focus(self) -> tuple[str | None, bool]:
        self.reads += 1
        self.read_on.add(threading.get_ident())
        if self.delay_s:
            time.sleep(self.delay_s)
        return self.token, self.is_password

    def check(self) -> bool:  # pragma: no cover - the probe prefers read_focus
        return self.is_password

    def close(self) -> None:
        self.closed_on = threading.get_ident()


class SingleMethodDetector:
    """The Win32 fallback's shape: ``check`` only, no element identity."""

    def __init__(self) -> None:
        self.checks = 0

    def check(self) -> bool:
        self.checks += 1
        return True


def _probe(detector, *, foreground: int = WINDOW, on_reading=None, interval_s: float = 10.0):
    """A started probe that reads only on request (the interval is idle)."""
    probe = FocusProbe(
        lambda: detector,
        foreground=lambda: foreground,
        on_reading=on_reading,
        interval_s=interval_s,
    )
    assert probe.start()
    return probe


def _settle(seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        time.sleep(0.01)


class TestTheProbeAlone:
    def test_a_responsive_detector_answers_the_request(self):
        det = FakeDetector(token="field", is_password=True)
        probe = _probe(det)
        try:
            reading = probe.request(0.5)
            assert reading is not None
            assert (reading.hwnd, reading.token, reading.is_password) == (WINDOW, "field", True)
            assert probe.latest() is reading
        finally:
            probe.stop()

    def test_a_stalled_detector_does_not_hold_the_request(self):
        det = FakeDetector(is_password=True, delay_s=STALL_S)
        delivered: list[FocusReading] = []
        probe = _probe(det, on_reading=delivered.append)
        try:
            started = time.monotonic()
            reading = probe.request(0.025)
            elapsed = time.monotonic() - started
            assert reading is None
            assert elapsed < KEYSTROKE_BUDGET_S
            # The answer is late, not lost.
            deadline = time.monotonic() + 2.0
            while not delivered and time.monotonic() < deadline:
                time.sleep(0.01)
            assert delivered and delivered[-1].is_password
            latest = probe.latest()
            assert latest is not None and latest.is_password
        finally:
            probe.stop()

    def test_every_read_happens_on_the_probe_thread(self):
        det = FakeDetector()
        probe = _probe(det)
        try:
            assert probe.request(0.5) is not None
            assert probe._thread is not None
            assert det.read_on == {probe._thread.ident}
            assert threading.get_ident() not in det.read_on
        finally:
            probe.stop()

    def test_a_request_is_answered_by_a_reading_taken_after_it(self):
        det = FakeDetector(token="before")
        probe = _probe(det)
        try:
            first = probe.request(0.5)
            assert first is not None and first.token == "before"
            det.token = "after"
            second = probe.request(0.5)
            assert second is not None
            assert second.token == "after"
            assert second.seq > first.seq
        finally:
            probe.stop()

    def test_a_request_waits_for_a_read_that_begins_after_it(self):
        """A read in flight captured focus before the request (PR #246 review, P1).

        The first read captures a plain field and stalls in its property
        reads; focus moves to a password field in the same window; a
        keystroke requests a fresh reading.  Waiting for the next read to
        *complete* handed back the plain field's answer, inside the
        budget and wrong.
        """
        releases = [threading.Event(), threading.Event(), threading.Event()]
        captured: list[tuple[str | None, bool]] = []

        class GatedDetector(FakeDetector):
            def read_focus(self) -> tuple[str | None, bool]:
                self.reads += 1
                answer = (self.token, self.is_password)
                captured.append(answer)
                releases[min(self.reads - 1, 2)].wait(2.0)
                return answer

        det = GatedDetector(token="plain-field", is_password=False)
        probe = _probe(det)
        try:
            deadline = time.monotonic() + 2.0
            while det.reads < 1 and time.monotonic() < deadline:
                time.sleep(0.005)
            assert det.reads == 1  # the first read is in flight, holding the plain field
            det.token, det.is_password = "password-field", True
            # Let the first read finish while the request waits, then the second.
            threading.Timer(0.05, releases[0].set).start()
            threading.Timer(0.15, releases[1].set).start()
            reading = probe.request(1.0)
            assert reading is not None
            assert reading.seq == 2
            assert (reading.token, reading.is_password) == ("password-field", True)
        finally:
            for release in releases:
                release.set()
            probe.stop()

    def test_the_timer_reads_on_its_own(self):
        det = FakeDetector()
        probe = _probe(det, interval_s=0.02)
        try:
            deadline = time.monotonic() + 2.0
            while det.reads < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert det.reads >= 3
        finally:
            probe.stop()

    def test_stop_closes_the_detector_on_its_own_thread_and_ends_it(self):
        det = FakeDetector()
        probe = _probe(det)
        assert probe.running
        thread = probe._thread
        probe.stop()
        assert not probe.running
        assert thread is not None
        assert det.closed_on == thread.ident

    def test_nothing_is_delivered_after_stop(self):
        det = FakeDetector(is_password=True, delay_s=STALL_S)
        delivered: list[FocusReading] = []
        probe = _probe(det, on_reading=delivered.append)
        probe.request(0.01)  # the read is now in flight
        probe.stop(timeout_s=0.01)  # returns before the stalled read does
        _settle(STALL_S + 0.2)
        assert delivered == []
        assert probe.request(0.1) is None

    def test_a_factory_with_nothing_to_offer_is_unavailable(self):
        probe = FocusProbe(lambda: None, foreground=lambda: WINDOW)
        assert probe.start() is False
        assert probe.available is False
        assert probe.request(0.1) is None
        probe.stop()
        assert not probe.running

    def test_a_factory_that_raises_is_unavailable(self):
        def boom():
            raise RuntimeError("no COM today")

        probe = FocusProbe(boom, foreground=lambda: WINDOW)
        assert probe.start() is False
        probe.stop()

    def test_a_single_method_detector_still_reads(self):
        det = SingleMethodDetector()
        probe = _probe(det)
        try:
            reading = probe.request(0.5)
            assert reading is not None
            assert reading.is_password is True
            assert reading.token is None
            assert det.checks >= 1
        finally:
            probe.stop()

    def test_the_reading_carries_the_foreground_it_was_taken_under(self):
        det = FakeDetector()
        probe = _probe(det, foreground=OTHER_WINDOW)
        try:
            reading = probe.request(0.5)
            assert reading is not None and reading.hwnd == OTHER_WINDOW
            assert reading.read_at <= time.monotonic()
        finally:
            probe.stop()


class Signature:
    """A signature the test moves by hand (and that can be made to raise)."""

    def __init__(self, value="A") -> None:
        self.value = value
        self.raises = False

    def __call__(self):
        if self.raises:
            raise RuntimeError("no signature today")
        return self.value


def _wait_for(condition, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.005)
    return condition()


def _sig_probe(det, signature, **kwargs):
    """A started probe over a signature, with a long heartbeat unless given."""
    kwargs.setdefault("interval_s", 0.01)
    kwargs.setdefault("settle_s", 0.05)
    kwargs.setdefault("max_settle_s", 5.0)
    kwargs.setdefault("heartbeat_s", 30.0)
    probe = FocusProbe(lambda: det, foreground=lambda: WINDOW, signature=signature, **kwargs)
    assert probe.start()
    assert _wait_for(lambda: det.reads >= 1)  # the first read, taken at once
    return probe


class TestTheProbeReadsOnlyWhenSomethingChanged:
    def test_a_steady_signature_is_not_read_on_every_tick(self):
        det = FakeDetector()
        probe = _sig_probe(det, Signature())
        try:
            _settle(0.3)  # about thirty ticks
            assert det.reads == 1
        finally:
            probe.stop()

    def test_the_heartbeat_still_reads_a_steady_signature(self):
        det = FakeDetector()
        probe = _sig_probe(det, Signature(), heartbeat_s=0.1)
        try:
            assert _wait_for(lambda: det.reads >= 3)
        finally:
            probe.stop()

    def test_a_change_is_read_once_and_not_before_it_has_settled(self):
        det = FakeDetector()
        sig = Signature()
        probe = _sig_probe(det, sig, settle_s=0.5)
        try:
            sig.value = "B"
            _settle(0.1)
            assert det.reads == 1  # not yet: the change has not held still for 0.5 s
            assert _wait_for(lambda: det.reads == 2)
            _settle(0.3)
            assert det.reads == 2  # once, not once per tick
        finally:
            probe.stop()

    def test_a_change_that_reverts_before_settling_is_never_read(self):
        det = FakeDetector()
        sig = Signature()
        probe = _sig_probe(det, sig, settle_s=0.5)
        try:
            sig.value = "B"
            _settle(0.1)
            sig.value = "A"
            _settle(0.8)
            assert det.reads == 1
        finally:
            probe.stop()

    def test_a_flapping_signature_is_still_read_by_the_ceiling(self):
        det = FakeDetector()
        ticks = iter(range(10**9))
        started = time.monotonic()
        probe = _sig_probe(det, lambda: next(ticks), settle_s=30.0, max_settle_s=0.2)
        try:
            assert _wait_for(lambda: det.reads >= 2)
            assert time.monotonic() - started >= 0.15  # a floor, not a race
        finally:
            probe.stop()

    def test_note_change_reads_once_though_the_signature_is_unchanged(self):
        det = FakeDetector()
        probe = _sig_probe(det, Signature())
        try:
            probe.note_change()
            assert _wait_for(lambda: det.reads == 2)
            _settle(0.3)
            assert det.reads == 2
        finally:
            probe.stop()

    def test_a_stream_of_notes_cannot_starve_the_read(self):
        det = FakeDetector()
        probe = _sig_probe(det, Signature(), settle_s=30.0, max_settle_s=0.2)
        try:
            deadline = time.monotonic() + 3.0
            while det.reads < 2 and time.monotonic() < deadline:
                probe.note_change()
                time.sleep(0.01)
            assert det.reads >= 2
        finally:
            probe.stop()

    def test_a_read_taken_before_a_note_has_settled_does_not_use_it_up(self):
        # A keystroke is a request (before the key goes out) and then a
        # note.  A request for the next key, moments later, must not cancel
        # the settled read the note asked for: the target may not have
        # reacted to the first key yet.
        det = FakeDetector()
        probe = _sig_probe(det, Signature(), settle_s=0.3)
        try:
            probe.note_change()
            assert probe.request(1.0) is not None
            assert det.reads == 2  # the request's own read, well inside 0.3 s
            assert _wait_for(lambda: det.reads == 3)  # and still the settled one
            _settle(0.2)
            assert det.reads == 3
        finally:
            probe.stop()

    def test_a_request_is_answered_at_once_by_one_read_that_began_after_it(self):
        det = FakeDetector()
        probe = _sig_probe(det, Signature())
        try:
            asked = time.monotonic()
            reading = probe.request(1.0)
            assert reading is not None
            assert reading.read_at >= asked
            _settle(0.2)
            assert det.reads == 2  # the request's read, and no second one
        finally:
            probe.stop()

    def test_without_a_signature_every_tick_reads(self):
        det = FakeDetector()
        probe = FocusProbe(lambda: det, foreground=lambda: WINDOW, interval_s=0.01)
        assert probe.start()
        try:
            assert _wait_for(lambda: det.reads >= 5)
        finally:
            probe.stop()

    def test_a_signature_that_raises_does_not_kill_the_thread(self):
        det = FakeDetector()
        sig = Signature()
        sig.raises = True
        probe = _sig_probe(det, sig, max_settle_s=0.1)
        try:
            assert _wait_for(lambda: det.reads >= 2)  # read as "changed", not skipped
            assert probe.running
            sig.raises = False
            assert probe.request(1.0) is not None
        finally:
            probe.stop()

    def test_note_change_does_nothing_with_no_signature_or_when_stopped(self):
        # With no signature every tick reads; a note must not add a read of
        # its own (it did, by waking the loop, and the bridge notes on every
        # keystroke).
        det = FakeDetector()
        probe = FocusProbe(lambda: det, foreground=lambda: WINDOW, interval_s=30.0)
        assert probe.start()
        try:
            assert _wait_for(lambda: det.reads == 1)
            for _ in range(5):
                probe.note_change()
            _settle(0.2)
            assert det.reads == 1
        finally:
            probe.stop()
        probe.note_change()


class _TimedDetector(FakeDetector):
    """Records when each read began and ended."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.spans: list[tuple[float, float]] = []

    def read_focus(self):
        began = time.monotonic()
        try:
            return super().read_focus()
        finally:
            self.spans.append((began, time.monotonic()))


class TestTheProbeStaysAwakeWhileTheKeyboardMayBeUsed:
    def test_awake_reads_every_tick(self):
        det = FakeDetector()
        probe = _sig_probe(det, Signature(), awake=lambda: True)
        try:
            assert _wait_for(lambda: det.reads >= 8)
        finally:
            probe.stop()

    def test_not_awake_is_quiet(self):
        det = FakeDetector()
        probe = _sig_probe(det, Signature(), awake=lambda: False)
        try:
            _settle(0.3)
            assert det.reads == 1
        finally:
            probe.stop()

    def test_the_tick_it_turns_true_reads_at_once_with_no_settle(self):
        det = FakeDetector()
        flag = {"awake": False}
        # settle_s is huge, so a settled read cannot be what answers; the
        # interval is long, so only the waking tick can read promptly.
        probe = _sig_probe(
            det, Signature(), awake=lambda: flag["awake"], interval_s=1.0, settle_s=60.0
        )
        try:
            flag["awake"] = True
            probe._wake.set()  # the loop would notice at its next tick anyway
            began = time.monotonic()
            assert _wait_for(lambda: det.reads >= 2, timeout_s=2.0)
            assert time.monotonic() - began < 0.7  # a full interval would be 1.0
        finally:
            probe.stop()

    def test_an_awake_that_raises_counts_as_awake(self):
        def boom() -> bool:
            raise RuntimeError("no answer")

        det = FakeDetector()
        probe = _sig_probe(det, Signature(), awake=boom)
        try:
            assert _wait_for(lambda: det.reads >= 6)
            assert probe.running
        finally:
            probe.stop()

    def test_a_slow_detector_leaves_an_idle_gap_after_the_heartbeat(self):
        # The heartbeat is measured from the end of the last read: a
        # detector slower than it used to be asked again at once.
        det = _TimedDetector(delay_s=0.15)
        probe = _sig_probe(det, Signature(), heartbeat_s=0.1)
        try:
            assert _wait_for(lambda: len(det.spans) >= 4, timeout_s=5.0)
            gaps = [det.spans[i + 1][0] - det.spans[i][1] for i in range(1, 3)]
            assert min(gaps) >= 0.08, gaps
        finally:
            probe.stop()

    def test_and_after_an_awake_tick_too(self):
        det = _TimedDetector(delay_s=0.15)
        probe = _sig_probe(det, Signature(), awake=lambda: True, interval_s=0.1)
        try:
            assert _wait_for(lambda: len(det.spans) >= 4, timeout_s=5.0)
            gaps = [det.spans[i + 1][0] - det.spans[i][1] for i in range(1, 3)]
            assert min(gaps) >= 0.08, gaps
        finally:
            probe.stop()


class TestStartingTheRealProbe:
    def test_there_is_no_probe_off_windows(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        assert password_detect.start_focus_probe() is None

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows UI Automation")
    def test_on_windows_it_reads_the_desktop_from_its_own_thread(self):
        delivered: list[FocusReading] = []
        probe = password_detect.start_focus_probe(delivered.append)
        assert probe is not None
        try:
            assert probe.available
            reading = probe.request(2.0)
            assert reading is not None
            assert isinstance(reading.is_password, bool)
            assert delivered and delivered[-1] is reading
        finally:
            probe.stop()
        assert not probe.running


# ---------------------------------------------------------------------- #
#  The bridge over a probe
# ---------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def qapp():
    app = QGuiApplication.instance()
    if app is None:
        QCoreApplication.setOrganizationName(TEST_ORG)
        QCoreApplication.setApplicationName(TEST_APP)
        app = QGuiApplication([])
    assert QCoreApplication.organizationName() == TEST_ORG
    assert QCoreApplication.applicationName() == TEST_APP
    return app


class ProbeHarness:
    """A bridge whose focus probe reads a fake detector on a real thread."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch,
        detector: FakeDetector,
        probe_window: int,
        probe_kwargs: dict | None = None,
    ):
        self.detector = detector
        self.probe: FocusProbe | None = None
        # Stands in for the pointer being over one of our windows, the
        # third awake source ``start_focus_probe`` ORs with the bridge's.
        self.pointer_over = False

        def start(on_reading=None, awake=None):
            self.probe = FocusProbe(
                lambda: detector,
                foreground=lambda: probe_window,
                on_reading=on_reading,
                awake=lambda: bool(awake is not None and awake()) or self.pointer_over,
                **({"interval_s": 10.0} if probe_kwargs is None else probe_kwargs),
            )
            assert self.probe.start()
            return self.probe

        monkeypatch.setattr("src.keyboard_bridge.start_focus_probe", start)
        with patch("src.keyboard_bridge.create_key_synthesizer") as factory:
            synth = MagicMock()
            synth.busy = False
            synth.is_available.return_value = True
            synth.backend_name.return_value = "MockSynth"
            factory.return_value = synth
            self.bridge = KeyboardBridge()
            self.bridge._synth = synth
            self.bridge._snippets = SnippetStore(tmp_path / "snippets.json")
            self.bridge._snippets.load()
        self.bridge._password_timer.stop()
        self.bridge._foreground_timer.stop()
        monkeypatch.setattr(self.bridge, "_get_foreground_window_id", lambda: WINDOW)
        assert self.bridge._focus_probe is self.probe

    def wait_for(self, condition, timeout_s: float = 2.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while not condition() and time.monotonic() < deadline:
            QTest.qWait(5)
        return condition()

    def close(self) -> None:
        self.bridge.shutdown()


@pytest.fixture
def harness_factory(qapp, tmp_path, monkeypatch):
    made: list[ProbeHarness] = []

    def make(
        detector: FakeDetector, *, probe_window: int = WINDOW, probe_kwargs: dict | None = None
    ) -> ProbeHarness:
        h = ProbeHarness(tmp_path, monkeypatch, detector, probe_window, probe_kwargs)
        made.append(h)
        return h

    yield make
    for h in made:
        h.close()


class TestAKeystrokeIsNeverHeldByTheTarget:
    def test_it_returns_inside_the_budget_while_the_target_stalls(self, harness_factory):
        h = harness_factory(FakeDetector(delay_s=STALL_S))
        # The check is timed on its own: the rest of a keystroke (the
        # prediction query) is what a loaded CI shard makes slow, and it
        # is not what this bounds.
        started = time.monotonic()
        h.bridge._check_password_field_sync()
        elapsed = time.monotonic() - started
        assert elapsed < KEYSTROKE_BUDGET_S
        h.bridge.pressKey("h")
        assert h.bridge._current_word == "h"

    def test_a_late_password_answer_still_switches_privacy_mode_on(self, harness_factory):
        h = harness_factory(FakeDetector(is_password=True, delay_s=STALL_S))
        h.bridge.pressKey("h")
        # The answer had not arrived: the key went out and the word is tracked.
        assert h.bridge.privacyMode is False
        assert h.bridge._current_word == "h"
        # It arrives, on the UI thread, and does what the timer would have.
        assert h.wait_for(lambda: h.bridge.privacyMode is True)
        assert h.bridge._current_word == ""

    def test_a_prompt_password_answer_turns_privacy_mode_on_before_the_key(self, harness_factory):
        h = harness_factory(FakeDetector(is_password=True))
        h.bridge.pressKey("h")
        assert h.bridge.privacyMode is True
        assert h.bridge._current_word == ""

    def test_a_fresh_stored_reading_answers_without_asking_again(
        self, harness_factory, monkeypatch
    ):
        """Pinned, not timed: a keystroke on a loaded shard can outlast 50 ms."""
        det = FakeDetector()
        h = harness_factory(det)
        monkeypatch.setattr(kb, "_FOCUS_READING_FRESH_S", 10.0)
        h.bridge.pressKey("h")
        reads = det.reads
        assert reads >= 1
        h.bridge.pressKey("e")  # inside the freshness window
        assert det.reads == reads
        monkeypatch.setattr(kb, "_FOCUS_READING_FRESH_S", -1.0)  # every reading is stale
        h.bridge.pressKey("l")
        assert det.reads == reads + 1


class TestAReadingForAnotherWindowIsIgnored:
    def test_on_the_keystroke_path(self, harness_factory):
        h = harness_factory(FakeDetector(is_password=True), probe_window=OTHER_WINDOW)
        h.bridge.pressKey("h")
        assert h.bridge.privacyMode is False
        assert h.bridge._current_word == "h"

    def test_when_it_arrives_late(self, harness_factory):
        h = harness_factory(
            FakeDetector(is_password=True, delay_s=STALL_S), probe_window=OTHER_WINDOW
        )
        h.bridge.pressKey("h")
        assert h.probe is not None
        assert h.wait_for(lambda: h.probe.latest() is not None)
        QTest.qWait(50)  # let the queued signal through
        assert h.bridge.privacyMode is False
        assert h.bridge._current_word == "h"

    def test_on_the_timer(self, harness_factory):
        h = harness_factory(FakeDetector(is_password=True), probe_window=OTHER_WINDOW)
        assert h.probe is not None
        assert h.probe.request(0.5) is not None
        h.bridge._check_password_field()
        assert h.bridge.privacyMode is False


class TestAnOlderQueuedReadingNeverUndoesANewerOne:
    def test_a_stale_password_reading_draining_late_keeps_the_word(self, harness_factory):
        """PR #246 review, P2: the queued road can be older than what a keystroke applied.

        A "password" reading is queued; a newer "not" reading is taken;
        a keystroke applies the newer one and tracks the character; the
        queue drains.  Applying the old "password" there turned privacy
        on and wiped the character, which is on screen and now untracked.
        """
        det = FakeDetector(is_password=True)
        h = harness_factory(det)
        assert h.probe is not None
        old = h.probe.request(0.5)  # queued, not yet processed
        assert old is not None and old.is_password
        det.is_password = False
        new = h.probe.request(0.5)
        assert new is not None and new.seq > old.seq
        h.bridge.pressKey("h")
        assert h.bridge.privacyMode is False
        assert h.bridge._current_word == "h"
        QTest.qWait(50)  # the queue drains: old "password", then new "not"
        assert h.bridge.privacyMode is False
        assert h.bridge._current_word == "h"

    def test_a_newer_reading_still_applies_after_an_older_one(self, harness_factory):
        det = FakeDetector(is_password=False)
        h = harness_factory(det)
        assert h.probe is not None
        assert h.probe.request(0.5) is not None
        h.bridge._check_password_field()
        assert h.bridge.privacyMode is False
        det.is_password = True
        assert h.probe.request(0.5) is not None
        h.bridge._check_password_field()
        assert h.bridge.privacyMode is True

    def test_a_fresh_password_reading_dropped_mid_transition_still_protects_the_key(
        self, harness_factory, monkeypatch
    ):
        """Second review of PR #246: dropping a reading must not consume it.

        ``GetForegroundWindow`` reads 0 during an activation change.  A
        fresh "password" reading delivered on that tick is dropped; the
        window is in front again before the reading is 50 ms old and a
        key is pressed.  The keystroke takes the stored reading (fresh,
        window matches, no refresh), so if the drop had moved the
        watermark the key went out with privacy off.
        """
        det = FakeDetector(is_password=True)
        h = harness_factory(det)
        assert h.probe is not None
        monkeypatch.setattr(kb, "_FOCUS_READING_FRESH_S", 10.0)  # pinned fresh
        reading = h.probe.request(0.5)
        assert reading is not None
        monkeypatch.setattr(h.bridge, "_get_foreground_window_id", lambda: 0)
        QTest.qWait(30)  # the queued delivery lands while the foreground reads 0
        assert h.bridge.privacyMode is False
        monkeypatch.setattr(h.bridge, "_get_foreground_window_id", lambda: WINDOW)
        reads = det.reads
        h.bridge.pressKey("h")
        assert det.reads == reads  # no refresh: the stored reading answered
        assert h.bridge.privacyMode is True
        assert h.bridge._current_word == ""

    def test_a_strictly_older_reading_is_still_rejected_after_a_drop(
        self, harness_factory, monkeypatch
    ):
        det = FakeDetector(is_password=False)
        h = harness_factory(det)
        assert h.probe is not None
        assert h.probe.request(0.5) is not None
        QTest.qWait(30)
        det.is_password = True
        old = h.probe.request(0.5)  # "password", seq k
        assert old is not None
        det.is_password = False
        new = h.probe.request(0.5)  # "not", seq k + 1
        assert new is not None
        h.bridge._apply_focus_reading(new)
        monkeypatch.setattr(h.bridge, "_get_foreground_window_id", lambda: 0)
        QTest.qWait(30)  # both drain while the foreground reads 0: neither applies
        monkeypatch.setattr(h.bridge, "_get_foreground_window_id", lambda: WINDOW)
        h.bridge._apply_focus_reading(old)  # older than what was applied
        assert h.bridge.privacyMode is False


class TestTheTimerReadsTheStoredAnswer:
    def test_it_applies_the_latest_reading_without_asking(self, harness_factory):
        det = FakeDetector(is_password=True)
        h = harness_factory(det)
        assert h.probe is not None
        assert h.probe.request(0.5) is not None
        reads = det.reads
        h.bridge._check_password_field()
        assert h.bridge.privacyMode is True
        assert det.reads == reads

    def test_it_clears_privacy_mode_when_the_field_is_left(self, harness_factory):
        det = FakeDetector(is_password=True)
        h = harness_factory(det)
        assert h.probe is not None
        assert h.probe.request(0.5) is not None
        h.bridge._check_password_field()
        assert h.bridge.privacyMode is True
        det.is_password = False
        assert h.probe.request(0.5) is not None
        h.bridge._check_password_field()
        assert h.bridge.privacyMode is False

    def test_the_manual_switch_still_overrides_it(self, harness_factory):
        det = FakeDetector(is_password=False)
        h = harness_factory(det)
        h.bridge.setPrivacyMode(True)
        assert h.probe is not None
        assert h.probe.request(0.5) is not None
        h.bridge._check_password_field()
        h.bridge.pressKey("h")
        assert h.bridge.privacyMode is True


class TestTheFocusPollReadsTheStoredToken:
    def _poll(self, h: ProbeHarness, token: str) -> None:
        h.detector.token = token
        assert h.probe is not None
        assert h.probe.request(0.5) is not None
        h.bridge._check_foreground_window()

    def test_a_changed_element_resets_the_word(self, harness_factory):
        h = harness_factory(FakeDetector())
        self._poll(h, "first-field")
        h.bridge.pressKey("h")
        assert h.bridge._current_word == "h"
        h.bridge._last_own_keystroke_at = float("-inf")  # age the keystroke past the grace
        self._poll(h, "second-field")
        assert h.bridge._current_word == ""
        assert h.bridge._last_focus_token == "second-field"

    def test_a_reading_older_than_a_reset_does_not_seed(self, harness_factory):
        """The stored reading names the field the user just left.

        Tab resets before the probe has read the new field.  Seeding the
        baseline from the old reading would compare it against the new
        field's token one poll later and wipe whatever was typed there in
        between: the ``hellis`` bug by another road.
        """
        h = harness_factory(FakeDetector())
        self._poll(h, "old-field")
        assert h.bridge._last_focus_token == "old-field"
        h.bridge._reset_typing_context()  # what Tab does
        h.bridge._check_foreground_window()  # the stored reading is older than the reset
        assert h.bridge._last_focus_token is None
        # A reading in the same clock tick as the reset is ignored too
        # (``time.monotonic`` ticks every 15.6 ms on Windows under 3.12),
        # which is the conservative side; the probe's next tick seeds.
        _settle(0.03)
        h.bridge.pressKey("h")  # typed into the new field before the probe reads it
        h.bridge._last_own_keystroke_at = float("-inf")
        self._poll(h, "new-field")  # the first reading after the reset seeds
        assert h.bridge._last_focus_token == "new-field"
        assert h.bridge._current_word == "h"

    def test_a_reading_for_another_window_says_nothing(self, harness_factory):
        h = harness_factory(FakeDetector(token="elsewhere"), probe_window=OTHER_WINDOW)
        assert h.probe is not None
        assert h.probe.request(0.5) is not None
        h.bridge._check_foreground_window()
        assert h.bridge._last_focus_token is None

    def test_the_churn_grace_is_judged_at_the_reading_s_own_time(
        self, harness_factory, monkeypatch
    ):
        """A reading is what focus looked like when it was taken, not when the poll ran."""
        monkeypatch.setattr(kb, "_FOCUS_CHURN_GRACE_S", 0.05)
        h = harness_factory(FakeDetector())
        self._poll(h, "empty-composer")
        h.bridge.pressKey("h")
        h.detector.token = "composer-with-text"
        assert h.probe is not None
        reading = h.probe.request(0.5)
        assert reading is not None
        # Taken 10 ms after the keystroke (inside the grace); the poll
        # runs long after it (outside the grace, measured from now).
        h.bridge._last_own_keystroke_at = reading.read_at - 0.01
        _settle(0.1)
        h.bridge._check_foreground_window()
        assert h.bridge._current_word == "h"
        assert h.bridge._last_focus_token == "composer-with-text"

    def test_and_a_reading_taken_after_the_grace_still_resets(self, harness_factory, monkeypatch):
        monkeypatch.setattr(kb, "_FOCUS_CHURN_GRACE_S", 0.05)
        h = harness_factory(FakeDetector())
        self._poll(h, "empty-composer")
        h.bridge.pressKey("h")
        h.detector.token = "another-field"
        assert h.probe is not None
        reading = h.probe.request(0.5)
        assert reading is not None
        h.bridge._last_own_keystroke_at = reading.read_at - 0.1
        h.bridge._check_foreground_window()
        assert h.bridge._current_word == ""


class TestTheBridgeTellsTheProbeWhenFocusMayHaveMoved:
    @pytest.fixture
    def watched(self, harness_factory):
        h = harness_factory(FakeDetector())
        assert h.probe is not None
        h.probe.note_change = MagicMock()
        return h

    def test_an_outside_click_asks_for_a_read(self, watched, monkeypatch):
        monkeypatch.setattr(kb, "external_click_detected", lambda: True)
        watched.bridge._check_external_click()
        watched.probe.note_change.assert_called()

    def test_and_a_quiet_poll_does_not(self, watched, monkeypatch):
        monkeypatch.setattr(kb, "external_click_detected", lambda: False)
        watched.bridge._check_external_click()
        watched.probe.note_change.assert_not_called()

    def test_a_context_reset_asks_for_a_read(self, watched):
        watched.bridge._reset_typing_context()
        watched.probe.note_change.assert_called()

    def test_a_keystroke_keeps_the_probe_awake_instead_of_noting(self, watched):
        bridge = watched.bridge
        assert not bridge._probe_should_be_awake()
        bridge.pressKey("h")
        assert bridge._probe_should_be_awake()
        watched.probe.note_change.assert_not_called()
        # The window outlasts the churn grace by more than a probe interval.
        assert kb._PROBE_AWAKE_AFTER_KEY_S >= kb._FOCUS_CHURN_GRACE_S + 0.2

    def test_a_command_keystroke_keeps_it_awake_too(self, watched):
        watched.bridge._note_own_keystroke(text=False)
        assert watched.bridge._probe_should_be_awake()

    def test_the_awake_window_ends(self, watched):
        watched.bridge._probe_awake_until = time.monotonic() - 0.01
        assert not watched.bridge._probe_should_be_awake()

    def test_dictation_keeps_it_awake_until_it_is_idle(self, watched):
        bridge = watched.bridge
        for state in ("connecting", "listening", "finishing", "polishing"):
            bridge._on_dictation_state(state)
            assert bridge._probe_should_be_awake(), state
        bridge._on_dictation_state("idle")
        assert not bridge._probe_should_be_awake()

    def test_nothing_calls_it_when_there_is_no_probe(self, watched, monkeypatch):
        watched.bridge._focus_probe = None
        monkeypatch.setattr(kb, "external_click_detected", lambda: True)
        watched.bridge._note_own_keystroke()
        watched.bridge._reset_typing_context()
        watched.bridge._check_external_click()
        watched.probe.note_change.assert_not_called()


QUIET_PROBE = {
    "interval_s": 0.02,
    "signature": lambda: ("steady", 0),
    "settle_s": 0.05,
    "max_settle_s": 0.2,
    "heartbeat_s": 30.0,
}


def _go_quiet(h: ProbeHarness) -> None:
    """End every awake source and let the probe loop notice it."""
    h.pointer_over = False
    h.bridge._probe_awake_until = 0.0
    h.bridge._dictation_awake = False
    _settle(0.1)


def _seeded(h: ProbeHarness, token: str = "field-A") -> None:
    assert h.probe is not None
    h.detector.token = token
    assert h.probe.request(0.5) is not None
    h.bridge._check_foreground_window()  # seeds the focus baseline


class TestTheReadAfterAKeystrokeLandsInsideTheChurnGrace:
    """The probe stays awake through the grace, so a late churn is still read in it."""

    def _typed_into_an_empty_composer(self, h: ProbeHarness) -> None:
        _seeded(h, "empty-composer")
        h.bridge.pressKey("h")
        # Later than the probe's settle time, still inside the grace; the
        # signature never moves (one window, one focused child).
        _settle(0.12)
        h.detector.token = "composer-with-text"  # the editor node changed under our key

    def test_a_runtime_id_that_changes_after_the_settle_time_is_forgiven(self, harness_factory):
        h = harness_factory(FakeDetector(), probe_kwargs=dict(QUIET_PROBE))
        self._typed_into_an_empty_composer(h)
        assert h.probe is not None
        # Nobody asked: the awake probe took this read.
        assert h.wait_for(
            lambda: (r := h.probe.latest()) is not None and r.token == "composer-with-text"
        )
        reading = h.probe.latest()
        assert reading is not None
        # Judged by the reading's own time against the real 1 s grace; the
        # reading came within a probe interval of the change, so the margin
        # is the grace itself, not a race against prediction-update time.
        assert reading.read_at - h.bridge._last_own_keystroke_at < kb._FOCUS_CHURN_GRACE_S
        h.bridge._check_foreground_window()
        assert h.bridge._current_word == "h"
        assert h.bridge._last_focus_token == "composer-with-text"

    def test_a_quiet_probe_would_not_have_read_it(self, harness_factory, monkeypatch):
        monkeypatch.setattr(kb, "_PROBE_AWAKE_AFTER_KEY_S", 0.0)
        h = harness_factory(FakeDetector(), probe_kwargs=dict(QUIET_PROBE))
        self._typed_into_an_empty_composer(h)
        _settle(0.3)
        assert h.probe is not None
        reading = h.probe.latest()
        assert reading is not None and reading.token == "empty-composer"


class TestAPillTapChecksTheFieldItIsAbout:
    """Two fields of one window share a signature; the tap must not trust a stale bar."""

    def _typed_hel_in_field_a(self, h: ProbeHarness) -> None:
        _seeded(h, "field-A")
        for key in "hel":
            h.bridge.pressKey(key)
        h.bridge._predictions = ["hello"]
        h.bridge._last_own_keystroke_at = float("-inf")  # past the churn grace
        _go_quiet(h)
        h.bridge._synth.reset_mock()

    def _nothing_was_sent(self, h: ProbeHarness) -> None:
        synth = h.bridge._synth
        assert not synth.send_text.called
        assert not synth.send_key.called
        assert not synth.replace_text.called

    @pytest.mark.parametrize("compat", [False, True])
    def test_a_move_into_another_field_sends_nothing(self, harness_factory, monkeypatch, compat):
        h = harness_factory(FakeDetector(), probe_kwargs=dict(QUIET_PROBE))
        self._typed_hel_in_field_a(h)
        monkeypatch.setattr(h.bridge, "_in_compat_mode", lambda: compat)
        h.detector.token = "field-B"  # unannounced: no click seen, signature unchanged
        h.bridge.pressPrediction("hello")
        self._nothing_was_sent(h)
        assert h.bridge._current_word == ""
        assert h.bridge._predictions == []

    @pytest.mark.parametrize("compat", [False, True])
    def test_and_with_no_move_the_pill_is_inserted(self, harness_factory, monkeypatch, compat):
        h = harness_factory(FakeDetector(), probe_kwargs=dict(QUIET_PROBE))
        self._typed_hel_in_field_a(h)
        monkeypatch.setattr(h.bridge, "_in_compat_mode", lambda: compat)
        h.bridge.pressPrediction("hello")
        assert h.bridge._synth.send_text.called or h.bridge._synth.send_key.called

    def test_editing_a_pill_checks_too(self, harness_factory):
        h = harness_factory(FakeDetector(), probe_kwargs=dict(QUIET_PROBE))
        self._typed_hel_in_field_a(h)
        h.detector.token = "field-B"
        h.bridge.editPrediction("hello", "Hello")
        self._nothing_was_sent(h)

    def test_a_token_pill_checks_too(self, harness_factory):
        h = harness_factory(FakeDetector(), probe_kwargs=dict(QUIET_PROBE))
        self._typed_hel_in_field_a(h)
        h.bridge._token_pill_words = {"hello"}
        h.detector.token = "field-B"
        h.bridge.pressPrediction("hello")
        self._nothing_was_sent(h)


class _FakeDictation:
    def __init__(self, active: bool = False) -> None:
        self.active = active
        self.toggle = MagicMock()
        self.cancel = MagicMock()


class TestADictationStartChecksThePasswordFieldFirst:
    def _quiet_with(self, h: ProbeHarness, controller: _FakeDictation) -> None:
        h.bridge._dictation = controller  # type: ignore[assignment]
        h.bridge._dictation_config = MagicMock(
            writing_enabled=True, has_anthropic_key=True, has_key=True
        )
        _seeded(h)
        _go_quiet(h)

    @pytest.mark.parametrize("entry", ["toggleDictation", "toggleAiWriting"])
    def test_a_move_into_a_password_field_blocks_the_start(self, harness_factory, entry):
        h = harness_factory(FakeDetector(), probe_kwargs=dict(QUIET_PROBE))
        controller = _FakeDictation()
        self._quiet_with(h, controller)
        errors: list[str] = []
        h.bridge.dictationError.connect(errors.append)
        h.detector.is_password = True  # unannounced
        getattr(h.bridge, entry)()
        controller.toggle.assert_not_called()
        assert h.bridge.privacyMode is True
        assert errors

    @pytest.mark.parametrize("entry", ["toggleDictation", "toggleAiWriting"])
    def test_and_in_an_ordinary_field_it_starts(self, harness_factory, entry):
        h = harness_factory(FakeDetector(), probe_kwargs=dict(QUIET_PROBE))
        controller = _FakeDictation()
        self._quiet_with(h, controller)
        getattr(h.bridge, entry)()
        controller.toggle.assert_called_once()

    @pytest.mark.parametrize("entry", ["toggleDictation", "toggleAiWriting"])
    def test_stopping_needs_no_check(self, harness_factory, entry):
        h = harness_factory(FakeDetector(), probe_kwargs=dict(QUIET_PROBE))
        controller = _FakeDictation(active=True)
        self._quiet_with(h, controller)
        reads = h.detector.reads
        getattr(h.bridge, entry)()
        controller.toggle.assert_called_once()
        assert h.detector.reads == reads

    def test_a_stalled_reading_falls_back_to_the_stored_state(self, harness_factory):
        h = harness_factory(FakeDetector(), probe_kwargs=dict(QUIET_PROBE))
        controller = _FakeDictation()
        self._quiet_with(h, controller)
        h.detector.delay_s = 0.6  # longer than the action budget
        h.bridge.toggleDictation()
        controller.toggle.assert_called_once()

    def test_a_password_reading_cancels_a_live_run(self, harness_factory):
        h = harness_factory(FakeDetector(), probe_kwargs=dict(QUIET_PROBE))
        controller = _FakeDictation(active=True)
        h.bridge._dictation = controller  # type: ignore[assignment]
        h.bridge._on_dictation_state("listening")  # the run is live: the probe is awake
        _seeded(h)
        h.detector.is_password = True
        assert h.wait_for(lambda: h.bridge.privacyMode is True)  # no keystroke, no tap
        controller.cancel.assert_called()


class TestAKeyIsNotCountedBeforeTheProbeCatchesUp:
    def _setup(self, h: ProbeHarness) -> None:
        h.bridge._analytics.record_keystroke = MagicMock()  # type: ignore[method-assign]
        _seeded(h)

    def test_with_the_pointer_over_the_keyboard_the_background_read_beats_the_key(
        self, harness_factory
    ):
        h = harness_factory(FakeDetector(delay_s=0.08), probe_kwargs=dict(QUIET_PROBE))
        self._setup(h)
        h.pointer_over = True  # the user is about to tap
        h.detector.is_password = True  # unannounced move into a password field
        assert h.wait_for(lambda: h.bridge.privacyMode is True)  # before any key
        h.bridge.pressKey("h")
        h.bridge._analytics.record_keystroke.assert_not_called()
        assert h.bridge._current_word == ""

    def test_with_the_pointer_elsewhere_nothing_reads_ahead(self, harness_factory):
        # The residual, stated: no pointer over the keyboard (a switch
        # scanner's Invoke) and a provider slower than the 25 ms budget.
        h = harness_factory(FakeDetector(delay_s=0.08), probe_kwargs=dict(QUIET_PROBE))
        self._setup(h)
        _go_quiet(h)
        h.detector.is_password = True
        _settle(0.3)
        assert h.bridge.privacyMode is False  # nothing read ahead
        h.bridge.pressKey("h")
        # No content is learned: the word is wiped when the late reading lands.
        assert h.wait_for(lambda: h.bridge.privacyMode is True)
        assert h.bridge._current_word == ""


class TestShutdownStopsTheProbe:
    def test_the_thread_ends_and_the_detector_closes_on_it(self, harness_factory):
        det = FakeDetector()
        h = harness_factory(det)
        probe = h.probe
        assert probe is not None and probe.running
        thread = probe._thread
        h.bridge.shutdown()
        assert not probe.running
        assert thread is not None and det.closed_on == thread.ident
        assert h.bridge._focus_probe is None

    def test_a_reading_in_flight_at_shutdown_lands_nowhere(self, harness_factory):
        det = FakeDetector(is_password=True, delay_s=STALL_S)
        h = harness_factory(det)
        h.bridge.pressKey("h")  # the read is in flight
        h.bridge.shutdown()
        _settle(STALL_S + 0.2)
        QTest.qWait(50)
        assert h.bridge.privacyMode is False


class TestDetectionAvailabilityComesFromTheProbe:
    def test_an_available_probe_reports_available(self, harness_factory):
        h = harness_factory(FakeDetector())
        assert h.bridge.passwordDetectionAvailable is True

    def test_without_a_probe_the_direct_answer_stands(self, qapp, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "src.keyboard_bridge.start_focus_probe", lambda on_reading=None, awake=None: None
        )
        monkeypatch.setattr("src.keyboard_bridge.detection_available", lambda: False)
        with patch("src.keyboard_bridge.create_key_synthesizer") as factory:
            synth = MagicMock()
            synth.busy = False
            synth.is_available.return_value = True
            factory.return_value = synth
            bridge = KeyboardBridge()
        try:
            assert bridge._focus_probe is None
            assert bridge.passwordDetectionAvailable is False
        finally:
            bridge.shutdown()


# ---------------------------------------------------------------------- #
#  A module-scoped bridge never gets the real probe or the real config dir
# ---------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def module_scoped_bridge():
    """Built before any function-scoped stub, like the fixtures that leaked.

    Yields the bridge and the config directory it was built against.
    """
    import src.platform

    config_dir = src.platform.get_config_dir()
    with patch("src.keyboard_bridge.create_key_synthesizer") as factory:
        synth = MagicMock()
        synth.is_available.return_value = True
        synth.backend_name.return_value = "MockSynth"
        factory.return_value = synth
        bridge = KeyboardBridge()
    yield bridge, config_dir
    bridge.shutdown()


class TestAModuleScopedBridgeIsIsolated:
    def test_the_session_stub_covers_module_fixtures(self, module_scoped_bridge):
        bridge, _ = module_scoped_bridge
        assert bridge._focus_probe is None

    def test_it_stays_off_the_real_config_dir(self, module_scoped_bridge, tmp_path_factory):
        """Module fixtures run before the per-test config redirect too."""
        _, config_dir = module_scoped_bridge
        assert Path(config_dir).is_relative_to(tmp_path_factory.getbasetemp())
