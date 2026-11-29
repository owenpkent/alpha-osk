"""The speech-to-text provider seam, and the Deepgram implementation.

There is one provider today.  It still sits behind a named contract
(:class:`TranscriptionStream`) because the interesting part of this
feature, the state machine in :mod:`~src.dictation.controller` and the
insert path in the bridge, has nothing to do with Deepgram, and a second
provider should not require touching either.  The contract is four
signals and three methods; MacroVox arrived at the same
``{transcript, is_final}`` shape from the other direction, in
``docs/PLAN_ELEVENLABS_STT.md``.

Transport is ``QWebSocket`` on the Qt event loop.  No thread, no asyncio
loop, no queue between the audio callback and the socket: a slice of PCM
arrives on the UI thread from :class:`~src.dictation.audio.MicrophoneCapture`
and is written straight out.

**There is deliberately no automatic reconnect.**  A dropped socket
mid-utterance means the audio spoken during the gap is gone, and a
reconnect that hides that produces a transcript with an invisible hole in
it: words the user said, believes they said, and cannot see are missing.
For dictation that is worse than a visible failure, so a drop ends the
run and says so.  (MacroVox has no reconnect either, though by omission
rather than by argument.)
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any
from urllib.parse import quote

from PySide6.QtCore import QObject, Signal

from .audio import CHANNELS, SAMPLE_BYTES, SAMPLE_RATE

_logger = logging.getLogger(__name__)

DEEPGRAM_HOST = "wss://api.deepgram.com/v1/listen"

#: How long to keep the socket open after asking the provider to finish,
#: waiting for the flushed final transcript.  Deepgram answers a
#: ``CloseStream`` in well under a second; this is the ceiling before the
#: socket is dropped anyway so a wedged server cannot pin the UI in
#: "finishing".  Running out of it is reported through ``failed`` with
#: :data:`FLUSH_TIMEOUT_MESSAGE` rather than as a quiet close, because the
#: tail of the last phrase may be missing and the user should hear so.
#: (MacroVox waits eight seconds here; a slow but healthy flush must not
#: read as a failure, so this is generous without pinning the bar.)
FLUSH_GRACE_MS = 5000

#: How long the upgrade request may take before the run is called off.  A
#: firewall that drops packets, or a proxy that never answers, would
#: otherwise leave the button spinning in "connecting" with the mic open
#: until the OS gave up, which can be a minute.
CONNECT_TIMEOUT_MS = 10000

#: Speech captured while the socket is still opening is held and sent once
#: it is up, so the first words of a run are not lost.  Bounded by the
#: connect window: past that the run is called off anyway, and the oldest
#: audio is dropped first if it ever overflows.
MAX_PENDING_AUDIO_BYTES = CONNECT_TIMEOUT_MS * SAMPLE_RATE * CHANNELS * SAMPLE_BYTES // 1000
#: The held audio goes out in pieces of a quarter second (live capture
#: sends 100 ms chunks, so a few of them), never as one message of up to
#: ten seconds, which could pass a frame limit.
PENDING_AUDIO_CHUNK_BYTES = SAMPLE_RATE * CHANNELS * SAMPLE_BYTES // 4

#: Deepgram's documented ceiling: "Deepgram allows audio to be streamed at a
#: maximum of 1.25x realtime" (docs: recovering from connection errors and
#: timeouts when live streaming audio).  Held speech flushed at connect is a
#: backlog the service works through at this rate, so a stop soon after must
#: wait for it as well as for the usual flush.
SERVICE_MAX_RATE = 1.25
#: Live audio arrives at realtime, so it gains only the difference.
LIVE_RATE = 1.0
_BYTES_PER_SECOND = SAMPLE_RATE * CHANNELS * SAMPLE_BYTES


def flush_deadline_ms(held_seconds: float, since_flush_s: float) -> int:
    """How long to wait for the flush: the grace plus the backlog still queued.

    `held_seconds` of audio went out at connect; `since_flush_s` later (live
    audio streaming at 1x, so the service gained 0.25x) the user stopped, and
    from then the rest clears at 1.25x.  Finite because the hold is capped.
    """
    outstanding = max(0.0, held_seconds - (SERVICE_MAX_RATE - LIVE_RATE) * since_flush_s)
    return FLUSH_GRACE_MS + int(outstanding / SERVICE_MAX_RATE * 1000)


FLUSH_TIMEOUT_MESSAGE = (
    "The dictation service did not finish in time: the last phrase may be missing."
)
CONNECT_TIMEOUT_MESSAGE = "The dictation service did not respond in time: check your connection."


class TranscriptionStream(QObject):
    """What the controller requires of a provider.

    Subclasses emit :attr:`interim` for revisable text, :attr:`final` for
    text the provider will not revise, :attr:`opened` once audio may be
    sent, :attr:`closed` when the stream is finished, and :attr:`failed`
    with a sentence fit to show a user.
    """

    interim = Signal(str)
    final = Signal(str)
    opened = Signal()
    closed = Signal()
    failed = Signal(str)

    def start(self) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def send_audio(self, pcm: bytes) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def finish(self) -> None:  # pragma: no cover - abstract
        """Ask for any buffered audio to be transcribed, then close."""
        raise NotImplementedError

    def abort(self) -> None:  # pragma: no cover - abstract
        """Drop the connection now, discarding anything in flight."""
        raise NotImplementedError


class DeepgramStream(TranscriptionStream):
    """Streaming Deepgram over a websocket.

    Parameters mirror the set MacroVox has in production
    (``model``/``punctuate``/``smart_format``/``interim_results``, with
    ``keyterm`` for custom vocabulary, which is what nova-3 takes in place
    of the legacy ``keywords``).  ``encoding``, ``sample_rate`` and
    ``channels`` are constants here rather than device properties, because
    :mod:`~src.dictation.audio` fixes the capture format.
    """

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "nova-3",
        language: str = "en",
        keyterms: list[str] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._api_key = api_key
        self._model = model
        self._language = language
        self._keyterms = keyterms or []
        self._socket: Any = None
        self._flush_timer: Any = None
        self._connect_timer: Any = None
        self._connected = False
        self._pending = bytearray()
        self._backlog_seconds = 0.0
        self._backlog_flushed_at = 0.0
        self._finishing = False
        self._flush_acknowledged = False
        self._reported = False

    # --- URL -----------------------------------------------------------

    def _url(self) -> str:
        params = [
            f"model={quote(self._model)}",
            f"language={quote(self._language)}",
            "punctuate=true",
            "smart_format=true",
            "interim_results=true",
            "encoding=linear16",
            f"sample_rate={SAMPLE_RATE}",
            f"channels={CHANNELS}",
        ]
        # nova-3 rejects the legacy `keywords` parameter; `keyterm` is its
        # replacement, one occurrence per term.
        params.extend(f"keyterm={quote(term)}" for term in self._keyterms)
        return f"{DEEPGRAM_HOST}?{'&'.join(params)}"

    # --- lifecycle -----------------------------------------------------

    def start(self) -> None:
        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtNetwork import QNetworkRequest
            from PySide6.QtWebSockets import QWebSocket
        except ImportError:
            self._fail("This build has no network support for dictation.")
            return

        if not self._api_key:
            self._fail("Add your Deepgram API key in Settings to use dictation.")
            return

        request = QNetworkRequest(QUrl(self._url()))
        # Deepgram authenticates the upgrade request itself, so the key
        # rides in a header rather than the query string, where it would
        # end up in any proxy or server access log along the way.
        request.setRawHeader(b"Authorization", f"Token {self._api_key}".encode())

        socket = QWebSocket()
        socket.setParent(self)
        socket.connected.connect(self._on_connected)
        socket.disconnected.connect(self._on_disconnected)
        socket.textMessageReceived.connect(self._on_text)
        socket.errorOccurred.connect(self._on_error)
        self._socket = socket
        socket.open(request)
        self._connect_timer = self._single_shot(CONNECT_TIMEOUT_MS, self._on_connect_timeout)

    def _single_shot(self, interval_ms: int, slot: Any) -> Any:
        from PySide6.QtCore import QTimer

        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(interval_ms)
        timer.timeout.connect(slot)
        timer.start()
        return timer

    @staticmethod
    def _stop_timer(timer: Any) -> None:
        if timer is not None:
            try:
                timer.stop()
            except RuntimeError:
                pass

    def send_audio(self, pcm: bytes) -> None:
        if self._socket is None or self._finishing:
            return
        if not self._connected:
            self._pending += pcm
            overflow = len(self._pending) - MAX_PENDING_AUDIO_BYTES
            if overflow > 0:
                del self._pending[:overflow]
            return
        try:
            self._socket.sendBinaryMessage(pcm)
        except RuntimeError:  # pragma: no cover - socket torn down mid-send
            pass

    def finish(self) -> None:
        """Flush: tell Deepgram to transcribe what it has, then close.

        The socket stays open afterwards on purpose.  The final fragment
        for the last thing said arrives *after* this message, so closing
        here would throw away the tail of the user's sentence, which is
        the part they are most likely to be watching for.
        """
        if self._socket is None or self._finishing:
            return
        self._finishing = True
        if not self._connected:
            # Stopped while still connecting: the held audio and the flush
            # request both go out in order once the socket opens
            # (`_on_connected`); the connect timer still bounds the wait.
            return
        self._send_close_stream()

    def _send_close_stream(self) -> None:
        socket = self._socket
        try:
            socket.sendTextMessage(json.dumps({"type": "CloseStream"}))
        except RuntimeError:  # pragma: no cover
            self.abort()
            return
        if self._socket is not socket:  # the write failed and tore us down
            return
        since = time.monotonic() - self._backlog_flushed_at if self._backlog_seconds else 0.0
        self._flush_timer = self._single_shot(
            flush_deadline_ms(self._backlog_seconds, since), self._on_flush_timeout
        )

    def _on_flush_timeout(self) -> None:
        # Whatever finals arrived before now have already been emitted; what
        # has not arrived is the tail.  Say so, then drop the socket.
        self._fail(FLUSH_TIMEOUT_MESSAGE)

    def _on_connect_timeout(self) -> None:
        self._fail(CONNECT_TIMEOUT_MESSAGE)

    def abort(self) -> None:
        # Before anything else: audio held for a socket that never opened (or
        # was cancelled, as privacy mode does) must never be sent.
        self._pending.clear()
        flush, self._flush_timer = self._flush_timer, None
        connect, self._connect_timer = self._connect_timer, None
        self._stop_timer(flush)
        self._stop_timer(connect)
        socket, self._socket = self._socket, None
        if socket is not None:
            for signal, slot in (
                (socket.connected, self._on_connected),
                (socket.disconnected, self._on_disconnected),
                (socket.textMessageReceived, self._on_text),
                (socket.errorOccurred, self._on_error),
            ):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
            try:
                socket.abort()
            except RuntimeError:
                pass
            try:
                socket.deleteLater()
            except RuntimeError:
                pass
        if not self._reported:
            self._reported = True
            self.closed.emit()

    # --- socket handlers -----------------------------------------------

    def _on_connected(self) -> None:
        if self._socket is None:  # aborted while connecting: nothing may be sent
            return
        connect, self._connect_timer = self._connect_timer, None
        self._stop_timer(connect)
        self._connected = True
        # Held speech goes out first and in order, before `opened` and
        # before any chunk captured after it.
        held, self._pending = bytes(self._pending), bytearray()
        socket = self._socket
        self._backlog_seconds = len(held) / _BYTES_PER_SECOND
        self._backlog_flushed_at = time.monotonic()
        try:
            for start in range(0, len(held), PENDING_AUDIO_CHUNK_BYTES):
                socket.sendBinaryMessage(held[start : start + PENDING_AUDIO_CHUNK_BYTES])
                if self._socket is not socket:
                    # A failed write reports its error from inside the call,
                    # and that handler has already torn the stream down.
                    return
        except RuntimeError:  # pragma: no cover - socket torn down mid-send
            pass
        if self._finishing:
            self._send_close_stream()
            if self._socket is not socket:
                return
        self.opened.emit()

    def _on_disconnected(self) -> None:
        if self._finishing and not self._flush_acknowledged:
            # A close after CloseStream but before its Metadata: the flush
            # never finished, so the tail (or the whole transcript) may be
            # missing.  Only `failed` keeps the audio; a quiet `closed`
            # here would end the run as if nothing were lost.
            self._fail("Dictation stopped: the connection was lost.")
            return
        if self._connected and not self._finishing:
            # We never asked for this close: speech after it is lost, so it
            # is a failure.  Quiet, it would end the run as a success and
            # the controller would discard what was heard so far.  (Before
            # the socket connects a close is a refused key, which the
            # controller words itself.)
            self._fail("Dictation stopped: the connection was lost.")
            return
        # Expected once the flush has been acknowledged, or a close during
        # the handshake, which the controller words itself.
        self.abort()

    def _on_text(self, message: str) -> None:
        try:
            payload = json.loads(message)
        except (ValueError, TypeError):
            return
        if not isinstance(payload, dict):
            return
        if payload.get("type") == "Metadata":
            # Deepgram's answer to CloseStream is the last results, then this
            # summary, then a close: only now has the flush finished.
            if self._finishing:
                self._flush_acknowledged = True
            return
        channel = payload.get("channel")
        if not isinstance(channel, dict):
            return
        alternatives = channel.get("alternatives")
        if not isinstance(alternatives, list) or not alternatives:
            return
        first = alternatives[0]
        if not isinstance(first, dict):
            return
        text = first.get("transcript")
        if not isinstance(text, str) or not text.strip():
            return
        if payload.get("is_final"):
            self.final.emit(text)
        else:
            self.interim.emit(text)

    def _on_error(self, error: Any) -> None:
        # The enum name carries no content, unlike errorString(), and is
        # the one detail that tells a refusal from a drop after the fact.
        _logger.warning(
            "Dictation socket error: %s (finishing=%s)",
            getattr(error, "name", error),
            self._finishing,
        )
        if self._flush_acknowledged and _is_remote_close(error):
            # Deepgram answers CloseStream with the last finals and a
            # Metadata summary, and then hangs up.  Qt sometimes reports
            # that hang-up as an error ("The TLS/SSL connection has been
            # closed") rather than a plain disconnect; it is the same
            # expected end either way.  A close before the Metadata is not:
            # the tail, or the whole transcript, may be missing, and the
            # controller keeps the audio only on `failed`.
            self.abort()
            return
        message = ""
        if self._socket is not None:
            try:
                message = self._socket.errorString() or ""
            except RuntimeError:
                message = ""
        self._fail(_friendly_error(message))

    def _fail(self, message: str) -> None:
        if self._reported:
            return
        self._reported = True
        # The raw string can name the host and the failure but never the
        # key: the header is not part of errorString(), and nothing here
        # interpolates self._api_key.
        _logger.warning("Dictation transport error: %s", message)
        self.failed.emit(message)
        self.abort()


def _is_remote_close(error: Any) -> bool:
    try:
        from PySide6.QtNetwork import QAbstractSocket
    except ImportError:  # pragma: no cover - the socket could not exist either
        return False
    return bool(error == QAbstractSocket.SocketError.RemoteHostClosedError)


def _friendly_error(raw: str) -> str:
    """Turn a Qt socket error string into a sentence with a next step.

    Kept deliberately coarse.  The user cannot act on "QAbstractSocket::
    RemoteHostClosedError"; they can act on "check your key" and on "check
    your connection", and those two cover essentially every real failure.
    """
    lowered = raw.lower()
    # Qt reports a 401 carrying a WWW-Authenticate header (Deepgram sends
    # one) as "Unsupported WWW-Authenticate challenges", with no status code.
    refused = ("401", "403", "unauthor", "forbidden", "www-authenticate")
    if any(marker in lowered for marker in refused):
        return "Dictation was refused: check your API key in Settings."
    # A hang-up after the connection was made: "The TLS/SSL connection has
    # been closed" or "The remote host closed the connection".  Checked
    # before the TLS and host markers, which both strings also contain, so
    # a drop is not blamed on a handshake or an unreachable host.
    if "closed" in lowered:
        return "Dictation stopped: the connection was lost."
    # Qt's SslHandshakeFailedError reads "SSL handshake failed"; a proxy or
    # an inspecting firewall is the usual cause.  ("handshake" alone is not
    # a marker: Qt also says "processHandshake" for plain HTTP refusals.)
    if "ssl" in lowered or "tls" in lowered or "certificate" in lowered:
        return "Could not make a secure connection to the dictation service: check your connection."
    if "host" in lowered or "resolve" in lowered or "network" in lowered or "unreach" in lowered:
        return "Could not reach the dictation service: check your connection."
    if "timed out" in lowered or "timeout" in lowered:
        return "The dictation service did not respond in time."
    if not raw:
        return "Dictation stopped: the connection was lost."
    return f"Dictation stopped: {raw}"
