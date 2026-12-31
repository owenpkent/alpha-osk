"""
Hybrid word prediction engine.

Combines fast n-gram predictions with LLM re-ranking for
the best balance of speed and accuracy.

Architecture:
1. N-gram provides instant predictions (<10ms)
2. Transformer re-ranks in background (~100ms)
3. UI updates with refined predictions when ready
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from PySide6.QtCore import QObject, Signal

from ..atomic_write import forget_failed_load
from .autocorrect import CommonMisspellings
from .fuzzy_recognizer import FuzzyRecognizer
from .language import ENGLISH, LanguageProfile
from .ngram_predictor import NgramPredictor
from .ppm_predictor import PPMPredictor, PPMWordPredictor
from .transformer_predictor import TransformerPredictor
from .vocabulary_pack import PackManager

_logger = logging.getLogger("HybridPredictor")

#: Repository data directory, holding the wordlists and the base context
#: seeds. One constant because three separate rebuild paths read it.
_DATA_DIR = Path(__file__).parent.parent.parent / "data"


def _short_word_allowed(word: str, profile: LanguageProfile = ENGLISH) -> bool:
    """True if *word* may be offered as a next-word prediction.

    Anything three characters or longer passes untouched; shorter words
    have to be real, which is decided by the language profile's existing
    short-word allow-list rather than by a second list living here.

    This filter used to be a blanket ``len(word) <= 2`` with "i" as the
    only exception, which discarded most of what next-word prediction is
    *best* at: after "I want" the useful pills are "to", "it", "my",
    "us"; after "one" they are "of" and "or".  Those are also the
    highest-frequency words in English, so the bar was withholding its
    strongest guesses and offering the fourth-best instead.

    It stays an allow-list rather than a relaxed length rule because the
    engine learns whatever the user types: stray two-character fragments
    ("th", "ap", "sm") left by a typo or an interrupted word accumulate
    in the model, and a bare length change would let every one of them
    compete for a pill.  Words, not lengths.

    Reusing the profile's ``short_words`` is deliberate.  It is already
    the project's answer to "is this short string a real word or a
    keyboard slip" (it gates the dictionary-load fragment filter), so a
    second copy here would be one more list to keep in sync and one more
    place for the two to disagree.  Extend that set to extend this
    filter.

    Case-insensitive, so a capitalised "To" at a sentence start is judged
    on the word rather than on its casing.
    """
    if len(word) > 2:
        return True
    return profile.is_short_word(word)


class LoadAborted(Exception):
    """Raised inside ``HybridPredictor.__init__`` when ``abort_check`` says stop.

    The startup loader builds the engine on a worker thread and the user may
    close the keyboard before it finishes.  Cancelling only the *publication*
    leaves the worker constructing an object nobody will use, and finishing
    that construction during Qt teardown is what crashed early quits.  The
    constructor asks ``abort_check`` between its phases and raises this, so a
    cancel is honoured within about one phase rather than at the end.
    """


class HybridPredictor(QObject):
    """
    Hybrid prediction engine combining multiple approaches:

    1. N-gram: Instant word-level predictions (<10ms)
    2. PPM: Character-level context modeling (Dasher algorithm)
    3. Fuzzy: Spatial error correction for motor challenges
    4. Transformer: LLM re-ranking for accuracy (~100ms)

    Emits Qt signals for integration with QML UI.
    """

    # Signals for QML integration
    predictionsReady = Signal(list)  # Instant predictions
    predictionsRefined = Signal(list)  # LLM-refined predictions
    modelLoading = Signal(bool)  # True when LLM is loading
    llmAvailableChanged = Signal(bool)  # LLM availability changed
    autocorrectSuggested = Signal(str, str)  # (typed, correction)
    packsChanged = Signal()  # Vocabulary packs enabled/disabled

    def __init__(
        self,
        model_dir: Optional[Path] = None,
        enable_llm: bool = True,
        parent: Optional[QObject] = None,
        profile: LanguageProfile = ENGLISH,
        abort_check: Optional[Callable[[], bool]] = None,
    ):
        """
        Initialize the hybrid predictor.

        Args:
            model_dir: Directory for storing model files
            enable_llm: Whether to enable LLM re-ranking (can disable for speed)
            parent: Qt parent object
            profile: Language profile driving tokenization, word shapes
                and which wordlists load.  See language.py.
            abort_check: Polled between the constructor's phases; returning
                True raises ``LoadAborted``.  Only the startup loader passes
                one.  Each poll also yields the GIL for a moment, which is
                what keeps a UI thread responsive while this pure-Python
                build runs beside it.
        """
        super().__init__(parent)
        self._abort_check = abort_check

        # Set up model directory (cross-platform: AppData on Windows, .config on Linux)
        if model_dir is None:
            from ..platform import get_model_dir

            model_dir = get_model_dir()
        self._model_dir = model_dir
        self._model_dir.mkdir(parents=True, exist_ok=True)

        # Initialize n-gram predictor (always available)
        ngram_path = self._model_dir / "ngram_model.json"
        self._ngram = NgramPredictor(ngram_path if ngram_path.exists() else None, profile)
        self._checkpoint()

        # Load base dictionary for better initial predictions
        self._ngram.load_base_dictionary()
        self._checkpoint()
        # Load common bigrams and trigrams for next-word prediction
        self._ngram.load_common_bigrams()
        self._ngram.load_common_trigrams()
        # The generated seeds go on last so the curated pairs are what a
        # context appearing in both is anchored to; both are additive, so
        # the order does not change the result, only which file is the
        # one you go and edit when a pair is wrong.
        self._ngram.load_seed_ngrams()
        self._ngram.load_seed_ngrams(_DATA_DIR / "seed_trigrams.txt")
        self._checkpoint()
        _logger.info("N-gram predictor initialized")

        # Initialize PPM predictor (character-level, Dasher algorithm)
        ppm_path = self._model_dir / "ppm_model.json"
        self._ppm = PPMPredictor(model_path=ppm_path if ppm_path.exists() else None)
        self._ppm_word = PPMWordPredictor(ppm=self._ppm)
        self._checkpoint()
        self._enable_ppm = True
        # The character model keeps training and persisting, but its word
        # candidates no longer enter the merge.  Measured with the prefix
        # beam in place (scripts/bench/ksr.py, conditions full vs
        # ppm-merge): taking it out raised keystroke savings 53.6 -> 55.0%
        # and next-word hits 30.7 -> 32.6% while cutting the per-keystroke
        # cost from 21 ms to 3 ms, because its word path was a character
        # beam with no dictionary (the dictionary argument was never
        # wired) that emitted fragments like "ing", and the one thing a
        # character model could add, surfacing a word before its third
        # sighting, never reached the bar: _is_valid_word gates on the
        # unigram table either way.  The model stays so a later fusion
        # inside the prefix beam has it; the bench flips this on for the
        # before/after.
        self._ppm_in_merge = False
        _logger.info("PPM predictor initialized")

        # Suspends every model mutation.  Off in normal use, and the only
        # thing that turns it on is a research session (see
        # docs/research/STUDY_PROTOCOL.md section 5.2): without it the
        # prediction-on block trains the model that same block is scored
        # on, which inflates that condition and does so more the later it
        # runs, so counterbalancing spreads the error around rather than
        # removing it.  It also keeps a participant's own vocabulary
        # untouched by a study, which is what makes withdrawal able to
        # leave no residue.
        self._learning_frozen = False

        # Initialize fuzzy recognizer (spatial error correction)
        self._fuzzy = FuzzyRecognizer()
        # One click-offset table, persisted with the n-gram model.
        self._fuzzy.pointer = self._ngram.pointer
        data_dir = _DATA_DIR
        self._fuzzy.load_dictionary(profile.dictionary)
        self._checkpoint()
        # Load common-misspellings fast-path table for autocorrect.
        self._misspellings = CommonMisspellings()
        self._misspellings.load(data_dir / "common_misspellings.txt")
        _logger.info("Fuzzy recognizer initialized")

        # Load training corpus for better predictions
        self._load_training_corpus()
        self._checkpoint()
        # Inject n-gram unigram frequencies so candidate ranking prefers
        # common words ("the") over rare ones ("tha").  Learning during a
        # session pushes each changed word through
        # _refresh_fuzzy_frequencies (for a long time that method was
        # named here and did not exist, so the fuzzy dictionary was frozen
        # at startup); the events that replace the vocabulary wholesale go
        # through _rebuild_fuzzy_dictionary instead.
        #
        # Injected *once*, and after the corpus rather than before it.
        # There used to be a second call above `_load_training_corpus`,
        # on the reasoning that we wanted the snapshot at startup, but
        # the corpus expands the unigram counts, so this call replaced
        # that snapshot wholesale four lines later, and
        # `_load_training_corpus` never reads `self._fuzzy` at all.  The
        # discarded half was not free: `set_frequencies` ends in
        # `SymSpell.prepare()`, which walks every dictionary word
        # generating deletion variants, so the wasted build was ~0.5 s of
        # the ~1.5 s this constructor took, paid on every launch, and on
        # every one of the ~1300 tests that builds a bridge.
        # Explicit-content filter. Defaults on: the words stay in the
        # dictionary either way, so this decides only whether the bar
        # volunteers them, and a fresh install should not.
        self._explicit_words = self._load_explicit_words()
        self._filter_explicit = True

        self._fuzzy.set_frequencies(self._fuzzy_frequencies())
        self._checkpoint()
        # Build the packed prefix index now rather than on the first typed
        # prefix: it is the same work either way, and paying it here keeps
        # it off the keystroke path, where a stall is felt.
        self._fuzzy.prepare_prefix_index()
        self._checkpoint()

        # Initialize vocabulary pack manager
        self._pack_manager = PackManager()
        _logger.info(
            "Pack manager initialized: %d packs available",
            len(self._pack_manager.get_available_packs()),
        )

        # Initialize transformer predictor (lazy loaded)
        self._enable_llm = enable_llm
        self._transformer: Optional[TransformerPredictor] = None
        self._llm_available = False

        if enable_llm:
            # Load LLM in background
            self._load_llm_async()

        # What loaded, plus the base tables, is what an idle session holds:
        # record it so the first periodic save writes nothing.  Serialised
        # here, on the loader thread, never on the UI thread.
        if self._ngram.loaded:
            try:
                self._ngram.mark_saved()
            except Exception:  # noqa: BLE001 - only the idle skip is lost
                _logger.warning("Could not take the model's save baseline")
            self._checkpoint()

        # Current context for tracking
        self._current_context = ""
        self._pending_refinement = False

        # Active merge strategy.  Default "rank" preserves byte-identical
        # behaviour with prior versions; "rrf", "linear", "loglinear" are
        # opt-in alternatives surfaced via Settings → Smart Typing → Suggestion Engine.
        # See ``docs/architecture/HYBRID_MERGING.md`` for the trade-offs.
        self._merge_strategy: str = "rank"

    def _checkpoint(self) -> None:
        """Between two construction phases: yield the GIL, then honour a cancel.

        ``time.sleep(0)`` releases the GIL so a UI thread waiting on it gets
        a turn at a predictable cadence (the phases are each a few hundred
        milliseconds of pure Python).  The abort check comes second so a
        cancel that arrived during the phase is seen before the next one
        starts.
        """
        time.sleep(0)
        if self._abort_check is not None and self._abort_check():
            raise LoadAborted()

    def _load_llm_async(self) -> None:
        """Load the LLM in a background thread."""

        def loader():
            self.modelLoading.emit(True)
            try:
                self._transformer = TransformerPredictor(lazy_load=False)
                self._llm_available = self._transformer.is_available()
                if self._llm_available:
                    _logger.info("LLM predictor loaded and available")
                else:
                    _logger.warning("LLM predictor not available (missing dependencies?)")
            except Exception as e:
                _logger.error("Failed to load LLM: %s", e)
                self._llm_available = False
            finally:
                self.modelLoading.emit(False)
                # Notify QML of availability change
                self.llmAvailableChanged.emit(self._llm_available)

        thread = threading.Thread(target=loader, daemon=True)
        thread.start()

    def predict(
        self,
        context: str,
        n: int = 5,
        *,
        offsets: Optional[Sequence[Optional[Tuple[float, float]]]] = None,
    ) -> List[str]:
        """
        Get instant predictions combining n-gram, PPM, fuzzy, and vocabulary packs.

        Args:
            context: Text typed so far
            n: Number of predictions

        Returns:
            List of predicted words
        """
        self._current_context = context
        is_next_word = context.endswith(" ")

        # Get predictions from multiple sources, with their per-source
        # raw scores.  Each source's scores live in a different scale
        # (n-gram = interpolated probability, PPM = chained char prob,
        # fuzzy = log-spatial); the merge strategies normalise per
        # source before combining, so we propagate raw scores here.
        ngram_preds = self._ngram.predict_with_scores(context, n * 2)
        _logger.debug(
            "N-GRAM preds (next=%s): %s",
            is_next_word,
            [w for w, _ in ngram_preds[:5]],
        )

        # PPM word candidates, only when explicitly put back into the merge
        # (see the constructor note).
        ppm_preds: List[Tuple[str, float]] = []
        if self._enable_ppm and self._ppm_in_merge:
            ppm_preds = self._ppm_word.predict_with_scores(context, n * 2)
            _logger.debug("PPM preds: %s", [w for w, _ in ppm_preds[:5]])

        # A live two-letter prefix with only a few exact completions is
        # still worth a correction: "ww" has "wwe" and "wwii", and should
        # offer "we" beside them.  Decided against a fixed floor, never
        # against `n`: pill position is muscle memory, so whether the
        # rescue fires (and with it which word sits in slot 1) must not
        # change when the user raises the max-suggestions setting.  Only
        # candidates that can reach the bar count, so a suppressed word
        # cannot block the rescue.  Computed only where it can matter, a
        # two-character current word; the next-word and one-character
        # paths never consult it.
        allow_short_prefix = self._short_prefix_needs_rescue(context, ngram_preds, is_next_word)
        fuzzy_preds = self._fuzzy.get_fuzzy_predictions(
            context, n, offsets=offsets, allow_short_prefix=allow_short_prefix
        )
        if fuzzy_preds:
            _logger.debug("FUZZY preds: %s", [w for w, _ in fuzzy_preds[:5]])

        # Merge predictions with the active strategy
        predictions = self._merge_predictions(ngram_preds, ppm_preds, fuzzy_preds, n)

        _logger.debug("MERGED result: %s", predictions)
        return predictions

    # A live two-letter prefix is rescued when fewer than this many of its
    # exact completions can reach the bar.  Five is the benchmark's pill
    # count, so every measured figure describes exactly this rule, and it
    # is a constant rather than the requested count so that the rescue,
    # and the pill order it can change, is a property of the prefix and
    # not of the max-suggestions setting.
    SHORT_PREFIX_RESCUE_FLOOR = 5

    def _short_prefix_needs_rescue(
        self,
        context: str,
        ngram_preds: List[Tuple[str, float]],
        is_next_word: bool,
    ) -> bool:
        """Should the fuzzy source complete a live two-letter prefix?

        Only a two-character current word can qualify (the beam's
        ``MIN_TYPED_DEAD_PREFIX``; one character is never acted on and
        three is the ordinary floor), so the count is skipped everywhere
        else rather than computed and discarded.  When the caller asked
        for fewer candidates than the floor, the n-gram is asked once
        more for enough to decide, so a small ``n`` cannot make a
        plentiful prefix look sparse.
        """
        if is_next_word:
            return False
        words = context.split()
        current_word = words[-1] if words else ""
        if len(current_word) != 2:
            return False
        floor = self.SHORT_PREFIX_RESCUE_FLOOR
        if len(ngram_preds) < floor:
            ngram_preds = self._ngram.predict_with_scores(context, floor)
        valid = 0
        for word, _ in ngram_preds:
            if self._candidate_passes(word, is_next_word):
                valid += 1
                if valid >= floor:
                    return False
        return True

    def _is_valid_word(self, word: str) -> bool:
        """Check if word is in our vocabulary and not blacklisted."""
        word_lower = word.lower()
        # Blacklisted words never appear
        if self._ngram.is_suppressed(word_lower):
            return False
        # Check n-gram vocabulary (includes Google 10K) and the corpus
        # prior, which is deliberately not in the merged table.
        if self._ngram.in_vocabulary(word_lower):
            return True
        # Check if it's a common short word (pronouns, articles, etc.)
        if word_lower in {
            "i",
            "a",
            "an",
            "am",
            "as",
            "at",
            "be",
            "by",
            "do",
            "go",
            "he",
            "if",
            "in",
            "is",
            "it",
            "me",
            "my",
            "no",
            "of",
            "on",
            "or",
            "so",
            "to",
            "up",
            "us",
            "we",
        }:
            return True
        return False

    def _last_context_word(self) -> str:
        """Return the lowercase last word of the current context, or "".

        Used by the fuzzy-prediction bigram bonus.  Splits on
        whitespace and takes the trailing token; an empty context or a
        context that ends with whitespace and nothing else returns "".
        """
        parts = self._current_context.strip().split()
        return parts[-1].lower() if parts else ""

    def _load_explicit_words(self) -> frozenset:
        """The flag list, or an empty set if it is missing or unreadable.

        Failing open is deliberate and is the same trade
        ``_load_extra_vocabulary`` makes one layer down: this runs during
        construction, and an unreadable data file must not be the reason a
        keyboard somebody depends on fails to start.

        The cost is that the filter then silently does nothing, and the
        setting still reads as on. :attr:`explicit_filter_available`
        reports that, but **nothing in the UI consults it yet**: there is
        no bridge slot and the toggle has no unavailable state, so today
        this shows up only in the log. ``passwordDetectionAvailable`` is
        the pattern to copy when that is wired up. Said plainly here
        because an earlier version of this docstring claimed a
        ``getExplicitFilterAvailable`` slot that was never written, which
        is the same trap as the constructor comment that once named a
        ``_refresh_fuzzy_frequencies`` that did not exist.
        """
        path = self._ngram.profile.explicit_words
        if path is None:
            return frozenset()
        try:
            return frozenset(
                line.strip().lower()
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")
            )
        except Exception:  # noqa: BLE001 - see the docstring
            _logger.warning("Could not load the explicit-word list; the filter is inert")
            return frozenset()

    def _explicit_suppressed(self, word: str) -> bool:
        """Whether the filter should keep ``word`` off the bar.

        Three things this deliberately is not. It does not stop the word
        being **typed**: every character still reaches the app, and this is
        consulted only where suggestions are assembled. It does not stop
        the word being **learned**, so turning the filter off later brings
        back everything the user has since typed. And it does not apply to
        a word the user has typed enough for it to reach ``user_vocab``,
        because at that point the keyboard has direct evidence of their own
        register and imposing one over it is the behaviour this setting
        exists to let them switch off.
        """
        if not self._filter_explicit or not self._explicit_words:
            return False
        lowered = word.lower()
        if lowered not in self._explicit_words:
            return False
        return lowered not in self._ngram.user_vocab

    def set_explicit_filter(self, enabled: bool) -> None:
        """Turn the explicit-content filter on or off. See the QML setting."""
        self._filter_explicit = bool(enabled)

    @property
    def explicit_filter_available(self) -> bool:
        """False when the flag list is missing, so the toggle governs nothing."""
        return bool(self._explicit_words)

    def _merge_predictions(
        self,
        ngram: List[Tuple[str, float]],
        ppm: List[Tuple[str, float]],
        fuzzy: List[Tuple[str, float]],
        n: int,
    ) -> List[str]:
        """Merge candidate lists from each predictor into a final ranking.

        Dispatches to the active strategy (``_merge_strategy``) — see
        ``docs/architecture/HYBRID_MERGING.md`` for the menu.  Each strategy returns
        a ``Dict[str, float]`` of combined scores (and populates
        ``sources`` for debug logging); the shared ``_finalize_scores``
        applies dispreference penalty, short-word filter, sentence-start
        capitalisation, and caps to ``n`` results.

        For next-word prediction (context ends with space), every
        strategy weights n-gram heavily over PPM/fuzzy — that ratio is
        the dominant behaviour and shouldn't depend on the merge
        formula.
        """
        is_next_word = self._current_context.endswith(" ")
        sources: Dict[str, List[str]] = {}

        strategy = self._merge_strategy
        if strategy == "rrf":
            scores = self._score_rrf(ngram, ppm, fuzzy, is_next_word, sources)
        elif strategy == "linear":
            scores = self._score_linear(ngram, ppm, fuzzy, is_next_word, sources)
        elif strategy == "loglinear":
            scores = self._score_loglinear(ngram, ppm, fuzzy, is_next_word, sources)
        else:  # "rank" — default, byte-identical to pre-strategy behaviour
            scores = self._score_rank(ngram, ppm, fuzzy, is_next_word, sources)

        return self._finalize_scores(scores, sources, n, is_next_word)

    # --- Per-strategy scorers --------------------------------------------

    def _score_rank(
        self,
        ngram: List[Tuple[str, float]],
        ppm: List[Tuple[str, float]],
        fuzzy: List[Tuple[str, float]],
        is_next_word: bool,
        sources: Dict[str, List[str]],
    ) -> Dict[str, float]:
        """Original rank-based fusion: ``score = weight / (rank + 1)``.

        Default strategy.  Discards each predictor's confidence and
        ranks purely by positional contribution, weighted per source.
        """
        scores: Dict[str, float] = {}
        ngram_weight, ppm_weight, fuzzy_weight = self._source_weights(is_next_word)

        for i, (word, _) in enumerate(ngram):
            if not self._candidate_passes(word, is_next_word):
                continue
            scores[word] = scores.get(word, 0.0) + ngram_weight / (i + 1)
            sources.setdefault(word, []).append("ng")

        for i, (word, _) in enumerate(ppm):
            if not self._candidate_passes(word, is_next_word):
                continue
            scores[word] = scores.get(word, 0.0) + ppm_weight / (i + 1)
            sources.setdefault(word, []).append("ppm")

        bigram_table = self._fuzzy_bigram_table()
        for i, (word, _) in enumerate(fuzzy):
            if not self._is_valid_word(word):
                continue
            bonus = self._bigram_bonus(word, bigram_table)
            scores[word] = scores.get(word, 0.0) + (fuzzy_weight / (i + 1)) * bonus
            sources.setdefault(word, []).append("fz")

        return scores

    def _score_rrf(
        self,
        ngram: List[Tuple[str, float]],
        ppm: List[Tuple[str, float]],
        fuzzy: List[Tuple[str, float]],
        is_next_word: bool,
        sources: Dict[str, List[str]],
        *,
        k: int = 60,
    ) -> Dict[str, float]:
        """Reciprocal Rank Fusion (Cormack et al. 2009).

        ``score = weight / (k + rank + 1)`` with ``k = 60`` — the
        IR-standard smoothing constant that ships in elasticsearch,
        Vespa, and Azure AI Search.  Same shape as the rank strategy
        but the rank-1 vs rank-2 ratio is ~1.02 instead of 2× — so
        consensus across sources matters far more than positional
        dominance within any one source.
        """
        scores: Dict[str, float] = {}
        ngram_weight, ppm_weight, fuzzy_weight = self._source_weights(is_next_word)

        for i, (word, _) in enumerate(ngram):
            if not self._candidate_passes(word, is_next_word):
                continue
            scores[word] = scores.get(word, 0.0) + ngram_weight / (k + i + 1)
            sources.setdefault(word, []).append("ng")

        for i, (word, _) in enumerate(ppm):
            if not self._candidate_passes(word, is_next_word):
                continue
            scores[word] = scores.get(word, 0.0) + ppm_weight / (k + i + 1)
            sources.setdefault(word, []).append("ppm")

        bigram_table = self._fuzzy_bigram_table()
        for i, (word, _) in enumerate(fuzzy):
            if not self._is_valid_word(word):
                continue
            bonus = self._bigram_bonus(word, bigram_table)
            scores[word] = scores.get(word, 0.0) + (fuzzy_weight / (k + i + 1)) * bonus
            sources.setdefault(word, []).append("fz")

        return scores

    def _score_linear(
        self,
        ngram: List[Tuple[str, float]],
        ppm: List[Tuple[str, float]],
        fuzzy: List[Tuple[str, float]],
        is_next_word: bool,
        sources: Dict[str, List[str]],
    ) -> Dict[str, float]:
        """Probability-space linear interpolation (Presage-style).

        Each source's raw scores are normalised into a per-source
        sum-to-1 distribution; the merged score is
        ``Σ w_i · P_i(w)``.  Words missing from a source contribute
        zero from that source (additive, not multiplicative).  This
        is what Presage's ``MeritocracyCombiner`` ships, with full
        awareness of the calibration risk between predictors that
        produce probabilities at different scales.
        """
        ngram_weight, ppm_weight, fuzzy_weight = self._source_weights(is_next_word)
        bigram_table = self._fuzzy_bigram_table()

        p_ngram = self._normalise_source(ngram, is_next_word)
        p_ppm = self._normalise_source(ppm, is_next_word)
        p_fuzzy = self._normalise_source(fuzzy, is_next_word, fuzzy_bigram_table=bigram_table)

        scores: Dict[str, float] = {}
        for word, p in p_ngram.items():
            scores[word] = scores.get(word, 0.0) + ngram_weight * p
            sources.setdefault(word, []).append("ng")
        for word, p in p_ppm.items():
            scores[word] = scores.get(word, 0.0) + ppm_weight * p
            sources.setdefault(word, []).append("ppm")
        for word, p in p_fuzzy.items():
            scores[word] = scores.get(word, 0.0) + fuzzy_weight * p
            sources.setdefault(word, []).append("fz")

        return scores

    def _score_loglinear(
        self,
        ngram: List[Tuple[str, float]],
        ppm: List[Tuple[str, float]],
        fuzzy: List[Tuple[str, float]],
        is_next_word: bool,
        sources: Dict[str, List[str]],
        *,
        floor: float = 1e-6,
    ) -> Dict[str, float]:
        """Log-linear / multiplicative mixture (Google patent style).

        Equivalent to ``Π P_i(w)^w_i`` — the per-source weights become
        exponents on the probabilities.  Klakow (1998) showed log-linear
        outperforms linear interpolation by ~20% relative perplexity on
        n-gram smoothing; the failure mode is "single zero kills the
        candidate," mitigated here by floor-smoothing missing words at
        ``1e-6`` (every shipping log-linear system has the same fix).

        Output is converted back to linear space (with a max-shift to
        avoid underflow) so dispreference and sort behave identically
        to the other strategies.
        """
        ngram_weight, ppm_weight, fuzzy_weight = self._source_weights(is_next_word)
        bigram_table = self._fuzzy_bigram_table()

        p_ngram = self._normalise_source(ngram, is_next_word)
        p_ppm = self._normalise_source(ppm, is_next_word)
        p_fuzzy = self._normalise_source(fuzzy, is_next_word, fuzzy_bigram_table=bigram_table)

        candidates = set(p_ngram) | set(p_ppm) | set(p_fuzzy)
        if not candidates:
            return {}

        log_floor = math.log(floor)
        log_scores: Dict[str, float] = {}
        for word in candidates:
            log_score = 0.0
            if word in p_ngram:
                log_score += ngram_weight * math.log(p_ngram[word])
                sources.setdefault(word, []).append("ng")
            else:
                log_score += ngram_weight * log_floor
            if word in p_ppm:
                log_score += ppm_weight * math.log(p_ppm[word])
                sources.setdefault(word, []).append("ppm")
            else:
                log_score += ppm_weight * log_floor
            if word in p_fuzzy:
                log_score += fuzzy_weight * math.log(p_fuzzy[word])
                sources.setdefault(word, []).append("fz")
            else:
                log_score += fuzzy_weight * log_floor
            log_scores[word] = log_score

        # Convert log → linear space so dispreference (multiplicative)
        # and sort behave the same as other strategies.  Subtract max
        # before exp to keep the largest score at 1.0 and avoid
        # underflowing very-negative scores to 0 unnecessarily.
        max_log = max(log_scores.values())
        return {w: math.exp(s - max_log) for w, s in log_scores.items()}

    # --- Shared helpers --------------------------------------------------

    def _normalise_source(
        self,
        items: List[Tuple[str, float]],
        is_next_word: bool,
        *,
        fuzzy_bigram_table: Optional[Dict[str, int]] = None,
    ) -> Dict[str, float]:
        """Per-source filter + sum-to-1 normalisation.

        Used by the linear and log-linear strategies to bring each
        predictor's raw scores onto a comparable probability scale.
        Filters words first (short-word + vocabulary gates for
        ngram/ppm; vocabulary-only for fuzzy), then divides by the
        sum so the result is a probability distribution over the
        surviving candidates.

        For fuzzy specifically, applies the bigram bonus *before*
        normalisation so the context signal flows through the
        resulting distribution rather than being applied
        post-mixture.  Pass ``fuzzy_bigram_table`` to opt into this
        path; ``None`` means "this is ngram or ppm — short-word
        filter, no bigram bonus."

        Returns an empty dict when no candidates survive or all
        scores are zero.
        """
        is_fuzzy = fuzzy_bigram_table is not None
        filtered: List[Tuple[str, float]] = []
        for word, raw_score in items:
            if is_fuzzy:
                if not self._is_valid_word(word):
                    continue
                bonus = self._bigram_bonus(word, fuzzy_bigram_table)
                filtered.append((word, raw_score * bonus))
            else:
                if not self._candidate_passes(word, is_next_word):
                    continue
                filtered.append((word, raw_score))

        total = sum(score for _, score in filtered)
        if total <= 0:
            return {}
        return {word: score / total for word, score in filtered}

    def _source_weights(self, is_next_word: bool) -> Tuple[float, float, float]:
        """Per-source merge weights, dependent on next-word vs completion.

        These weights are shared across every strategy — the formula
        differs, but the relative trust between predictors does not.
        """
        ngram_weight = 3.0 if is_next_word else 1.0
        ppm_weight = 0.3 if is_next_word else 0.8
        fuzzy_weight = self._fuzzy.prediction_weight
        return ngram_weight, ppm_weight, fuzzy_weight

    def _next_word_allowed(self, word: str) -> bool:
        """The short-word gate, plus the taught-acronym exemption.

        The profile's allow-list answers "is this short string a real
        word", which it cannot do for something the user invented the
        need for: "pr" is two characters and will never be in a shipped
        English list.  A form the user taught by shifting each letter
        individually (:meth:`NgramPredictor.is_taught_acronym`) is the
        one other kind of evidence that a short string is a word here,
        so it is checked alongside rather than added to the profile.

        Both gates in the merge go through this, because they are the
        same rule read twice and the pair drifting apart would show up
        as an acronym that reaches one strategy's pills and not
        another's.
        """
        if _short_word_allowed(word, self._ngram.profile):
            return True
        return self._ngram.is_taught_acronym(word)

    def _candidate_passes(self, word: str, is_next_word: bool) -> bool:
        """Combined short-word filter + vocabulary validation gate.

        Mirrors the inline checks the rank strategy applied before
        adding a word to ``scores``.  Used by every strategy that
        iterates per-source predictions before merging.
        """
        if is_next_word and not self._next_word_allowed(word):
            return False
        return self._is_valid_word(word)

    def _fuzzy_bigram_table(self) -> Dict[str, int]:
        """Bigram-count table for the previous context word.

        Returned dict is empty when there's no preceding word.  Strategy
        scorers consult it to compute the fuzzy bigram bonus that lets
        confident context override positional ranking — fuzzy candidates
        are otherwise context-blind.
        """
        prev_word = self._last_context_word()
        if not prev_word:
            return {}
        return self._ngram.bigrams.get(prev_word, {})

    @staticmethod
    def _bigram_bonus(word: str, bigram_table: Optional[Dict[str, int]]) -> float:
        """Multiplicative bonus for fuzzy candidates with bigram support.

        ``1 + log1p(count) / 2`` when the previous word frequently
        precedes ``word``; ``1.0`` (no bonus) otherwise.  The /2 slope
        is generous on purpose — fuzzy has no other context signal, so
        a confident bigram should be able to outrank a positional
        leader.  Accepts ``None`` so the caller can pass through the
        optional bigram-table parameter without a wrapping guard.
        """
        if not bigram_table:
            return 1.0
        count = bigram_table.get(word, 0)
        if count <= 0:
            return 1.0
        return 1.0 + math.log1p(count) / 2.0

    def _finalize_scores(
        self,
        scores: Dict[str, float],
        sources: Dict[str, List[str]],
        n: int,
        is_next_word: bool,
    ) -> List[str]:
        """Apply dispreference penalty, sort, capitalise, return top n.

        Shared post-processing for every strategy.  Sentence-start
        detection only fires on actual punctuation (`.!?`); empty
        context is **not** a sentence start — see the n-gram path's
        comment for why (terminal/REPL backspace, app switch).
        """
        for word in list(scores):
            dp = self._ngram.get_dispreference(word)
            if dp > 0:
                scores[word] /= 1 + dp * 0.5

        sorted_words = sorted(scores.items(), key=lambda x: -x[1])

        ctx = self._current_context.rstrip()
        sentence_start = bool(ctx) and ctx[-1] in ".!?"

        results: List[str] = []
        for word, score in sorted_words:
            # Final short-word guard — catches any short word that
            # slipped past the per-source filter (e.g. fuzzy, which
            # the rank strategy historically didn't filter).
            if is_next_word and not self._next_word_allowed(word):
                continue
            if self._explicit_suppressed(word):
                continue
            capped = self._ngram.get_capitalized(word, sentence_start)
            results.append(capped)
            src = "+".join(sources.get(word, ["?"]))
            _logger.debug("  %s (%.2f) [%s]", capped, score, src)
            if len(results) >= n:
                break

        return results

    def predict_with_refinement(
        self,
        context: str,
        n: int = 5,
        *,
        offsets: Optional[Sequence[Optional[Tuple[float, float]]]] = None,
    ) -> List[str]:
        """
        Get instant predictions and trigger async LLM refinement.

        Emits predictionsReady immediately, then predictionsRefined
        when LLM finishes.

        Args:
            context: Text typed so far
            n: Number of predictions

        Returns:
            Instant hybrid predictions (n-gram + PPM + fuzzy)
        """
        self._current_context = context

        # Get instant hybrid predictions (n-gram + PPM + fuzzy)
        predictions = self.predict(context, n, offsets=offsets)
        self.predictionsReady.emit(predictions)

        # Trigger async LLM refinement if available
        if self._llm_available and self._transformer and len(context) > 3:
            self._refine_async(context, predictions, n)

        return predictions

    def _refine_async(self, context: str, candidates: List[str], n: int) -> None:
        """Trigger async LLM re-ranking."""
        if self._pending_refinement:
            return  # Don't queue multiple refinements

        self._pending_refinement = True

        def on_refined(refined: List[str]):
            self._pending_refinement = False
            # This path does not go through _finalize_scores, so the
            # explicit filter has to be applied here too. It is the one
            # place in the engine that emits a pill row without passing
            # through that choke point, which is exactly how a second
            # emit site escapes a filter everybody believes is central.
            refined = [word for word in refined if not self._explicit_suppressed(word)]
            # Only emit if context hasn't changed
            if context == self._current_context and refined:
                self.predictionsRefined.emit(refined)

        # Get more candidates for re-ranking
        extended_candidates = self._ngram.predict(context, n * 3)
        assert self._transformer is not None  # Guarded by caller
        self._transformer.rerank_async(context, extended_candidates, on_refined, n)

    # ------------------------------------------------------------------
    #  Learning freeze
    #
    #  The implicit-learning methods below return early while the freeze
    #  is on.  Gating each one individually rather than at a single choke
    #  point is deliberate: there is no single choke point, they reach
    #  four different stores between them, and a gate that only covered
    #  the obvious one would leave the study measuring a model that was
    #  still quietly moving underneath it.
    #
    #  That is exactly how this shipped incomplete once.  The list was
    #  written from the methods with "learn" in the name, so
    #  ``observe_press`` and ``record_typed_word``, both mutations on the
    #  keystroke path, were missed, and the pointer bias one of them
    #  feeds is read back on the very next prediction.  Do not extend
    #  this class with a mutation without adding it to the inventory in
    #  tests/test_learning_freeze.py, which fails on any public method it
    #  has not been told about.
    #
    #  Not covered, deliberately and pending a decision: the explicit
    #  user actions (``blacklist_word``, ``unblacklist_word``,
    #  ``mark_bad_suggestion``, ``remove_dispreference``, ``unprefer``,
    #  ``clear_user_data``).  Silently swallowing a pill right-click
    #  would read as a click that failed to register.  That set is pinned
    #  by TestTheOutstandingLeaksAreStated.
    # ------------------------------------------------------------------

    @property
    def learning_frozen(self) -> bool:
        """Whether model mutation is currently suspended."""
        return self._learning_frozen

    @contextmanager
    def frozen_learning(self) -> Iterator[None]:
        """Suspend every model mutation for the duration of the block.

        A context manager rather than a pair of setters, for the same reason
        the bridge's ``_without_held_modifiers`` is one: the restore has to
        happen on the exception path too, and a study session that raised
        part way through would otherwise leave the participant's keyboard
        permanently unable to learn, with nothing on screen to say so.
        Nesting restores the previous value rather than thawing outright.
        """
        previous = self._learning_frozen
        self._learning_frozen = True
        try:
            yield
        finally:
            self._learning_frozen = previous

    def learn(self, text: str) -> List[str]:
        """
        Learn from user's text to improve predictions.

        Args:
            text: Text to learn from

        Returns:
            List of words that were new to user vocabulary.
        """
        if self._learning_frozen:
            return []
        new_words = self._ngram.learn(text)
        self._after_learning(text, text)
        return new_words

    def learn_next(
        self, text: str, tail: Sequence[Optional[str]] = ()
    ) -> Tuple[List[str], Tuple[Optional[str], ...]]:
        """Learn the next words of a sentence being streamed; see
        :meth:`NgramPredictor.learn_next`.

        Frozen, it learns nothing, and each word of ``text`` enters the
        tail as ``None``: it was never accepted, so it is not a predecessor,
        and it also stands between the words on either side of it.  Handing
        the tail back unchanged linked the word before a freeze to the word
        after it, two words that were never adjacent.
        PPM is character-level and gets ``text`` alone, behind the space
        that separated it from what came before.
        """
        if self._learning_frozen:
            skipped: Tuple[Optional[str], ...] = (None,) * len(self._ngram._tokenize(text))
            return [], (tuple(tail) + skipped)[-2:]
        new_words, new_tail = self._ngram.learn_next(text, tail)
        self._after_learning(text, " " + text if tail else text)
        return new_words, new_tail

    def context_entries(self, text: str) -> Tuple[Optional[str], ...]:
        """Tail entries for words that join a sentence unlearned (reads only)."""
        return self._ngram.context_entries(text)

    def _after_learning(self, text: str, ppm_text: str) -> None:
        self._refresh_fuzzy_frequencies(self._ngram._tokenize(text))

        # Also train PPM model
        if self._enable_ppm:
            self._ppm.learn_text(ppm_text)
            self._ppm_word.learn(ppm_text)

    def observe_press(self, char: str, dx: float, dy: float) -> None:
        """Record where inside its key a press landed; see ``pointer_model``.

        Frozen with the rest, and this is the one that shows why the freeze
        has to reach the keystroke path and not just the obvious learning
        calls.  The bias it accumulates is read straight back by
        ``FuzzyRecognizer.positions_for`` on the next prediction, so an
        unfrozen press does not merely leave residue after the session: it
        moves the pills *inside* the block being measured, and it does so
        further the longer the block runs, which is the one error shape
        counterbalancing cannot spread out.
        """
        if self._learning_frozen:
            return
        self._fuzzy.observe_press(char, dx, dy)

    def _refresh_fuzzy_frequencies(self, words: Optional[Iterable[str]] = None) -> None:
        """Push vocabulary changes into the fuzzy recognizer.

        With ``words``, each is looked up in the unigram table and pushed
        through ``FuzzyRecognizer.update_word``, which is cheap (SymSpell
        indexes a new word in place, the prefix index adjusts the word's
        own prefixes), so every learning path can afford it.  With ``None``
        the whole table is merged, for a pack enable, where the words are
        many and the moment is the user's.  Neither removes anything; a
        vocabulary that shrank needs ``_rebuild_fuzzy_dictionary``.
        """
        if words is None:
            self._fuzzy.set_frequencies(self._fuzzy_frequencies())
            return
        for word in words:
            freq = self._fuzzy_frequency(word.lower())
            if freq > 0.0:
                self._fuzzy.update_word(word, freq)

    def _fuzzy_frequency(self, word: str) -> float:
        """The frequency the fuzzy recognizer should rank ``word`` by.

        The fuzzy dictionary used to take the merged unigram count, which
        puts a base word at its rank-derived count (up to 9,885) and a
        personal word typed three times at 3.  On that scale the beam's
        frequency term buys four slips' worth of spatial cost, so a typed
        ``zorb`` ranked ``spent`` above the ``zorblat`` the user had just
        taught it.  The n-gram does not have this problem: its
        ``P(w) = alpha * P_user + (1 - alpha) * P_base`` makes a personal
        word far likelier than a base word.  This maps that same belief
        onto the base count's scale. The shipped corpus contributes its
        weak prior through the same helpers the n-gram uses; words with
        neither personal nor corpus evidence keep their base count.
        """
        ng = self._ngram
        # A vocabulary pack writes into the merged table only, so a word in
        # neither the base nor the user table takes its merged count.
        base = ng._base_unigrams.get(word, 0) or ng.unigrams.get(word, 0)
        user = ng._effective_typing_count(word)
        user_total = ng._effective_typing_total()
        if not user or not user_total or not ng._base_total:
            return float(base)
        # `personal_weight` is a plain attribute with no clamp of its own,
        # and at 1.0 the base-scale mapping below divides by zero on the
        # keystroke path (this runs inside `learn`), so bound it here.
        alpha = min(max(ng.personal_weight, 0.0), 0.99)
        p_user = alpha * user / user_total
        p_base = (1.0 - alpha) * base / ng._base_total
        return (p_user + p_base) * ng._base_total / (1.0 - alpha)

    def _fuzzy_frequencies(self) -> Dict[str, float]:
        """``_fuzzy_frequency`` over every word the n-gram knows.

        ``vocabulary()`` rather than ``unigrams``: the corpus prior is not
        in the merged table, and a rebuild that walked only that table
        would leave every corpus-only word out of the fuzzy dictionary.
        """
        return {word: self._fuzzy_frequency(word) for word in self._ngram.vocabulary_ordered()}

    def _rebuild_fuzzy_dictionary(self) -> None:
        """Rebuild the fuzzy dictionary from scratch after the vocabulary shrank.

        ``set_frequencies`` only adds or raises, so Clear Learned Data and a
        Data Backup import, which replace the vocabulary wholesale, reset
        first and re-run the startup sequence: the profile's wordlist, then
        the n-gram's counts.  About half a second, at a moment the user
        asked for.
        """
        self._fuzzy.reset_dictionary()
        self._fuzzy.load_dictionary(self._ngram.profile.dictionary)
        self._fuzzy.set_frequencies(self._fuzzy_frequencies())
        self._fuzzy.prepare_prefix_index()

    def learn_word(self, word: str) -> None:
        """Learn a single word (e.g., when user types it)."""
        if self._learning_frozen:
            return
        self._ngram.learn_word(word)
        self._refresh_fuzzy_frequencies([word])

    def unlearn_word(self, word: str) -> bool:
        """Reverse one sighting of a word — see ``NgramPredictor.unlearn_word``."""
        if self._learning_frozen:
            return False
        return self._ngram.unlearn_word(word)

    # ------------------------------------------------------------------
    #  Structured tokens (numbers, emails, phone numbers)
    #
    #  Deliberately *not* merged into the pill ranking below.  These are
    #  verbatim strings matched on a raw prefix that the word engine
    #  never sees (it resets at "@" and at every dot), and they compete
    #  for the same bar rather than alongside words: while the user is
    #  part-way through an email address, no English word is a plausible
    #  suggestion.  The bridge picks which of the two is showing.
    # ------------------------------------------------------------------

    def learn_token(self, token: str) -> bool:
        """Record a completed structured token.  False if it didn't qualify."""
        if self._learning_frozen:
            return False
        return self._ngram.tokens.learn(token)

    def predict_tokens(self, prefix: str, n: int = 5) -> List[str]:
        """Learned tokens continuing *prefix*."""
        return self._ngram.tokens.predict(prefix, n)

    def predict_email_domains(self, prefix: str, n: int = 5) -> List[str]:
        """Email domains continuing *prefix* (learned first, then common ones)."""
        return self._ngram.tokens.domains(prefix, n)

    def learn_from_selection(
        self, context: str, selected_word: str, *, explicit: bool = False
    ) -> None:
        """
        Learn when user selects a prediction.

        Routes the selected word through
        :meth:`NgramPredictor.learn_from_pill_click` — known words get
        the immediate +5 boost, unknown words pass through the
        3-sighting candidate gate. Without the gate, a single click on
        a fuzzy/PPM-generated pill for a never-typed word would inject
        it permanently into ``user_vocab``.

        ``explicit`` is reserved for a *correction* in the prediction
        editor, a Save whose spelling differs from the pill it opened on.
        That is a stronger signal than tapping a generated pill, so each
        word token is sent through ``learn_word`` immediately while the
        ordinary pill path keeps its candidate gate.  A Save that left the
        spelling alone is not explicit: it confirms the displayed word,
        which is what a tap does, and routing it here would let opening
        the editor on a fuzzy-generated pill inject a never-typed word
        permanently, which is exactly what the gate exists to prevent.

        The explicit path still applies the shape filter and the
        blacklist.  ``learn_word`` on its own applies neither, and
        ``load()`` strips implausible words on the way back in, so an
        unfiltered explicit learn was a word (and a persisted context
        edge that nothing strips) taught at edit time and silently
        forgotten at the next launch.  Refusing it here is the same rule
        at the same moment the user can see it.  The taught-acronym
        exemption applies as it does everywhere else.  A blacklisted word
        is one the user removed; typing it three times or un-removing it
        from the dashboard are the routes back, not the editor.

        Trailing bigram / trigram edges are still reinforced
        immediately via :meth:`NgramPredictor.reinforce_context`. The
        context edge was validated by *this* click; deferring it would
        delay legitimate context learning. A bigram pointing into a
        not-yet-promoted unigram surfaces the word only when that same
        context recurs, which is exactly the loop we want for "click
        more times to promote."

        Args:
            context: The context when prediction was made
            selected_word: The word the user selected
        """
        if self._learning_frozen:
            return
        if explicit:
            words = self._ngram._tokenize(selected_word)
            if not words:
                return
            learned: List[str] = []
            running_context = context
            for word in words:
                if not self._ngram._is_plausible_word(word) or self._ngram.is_suppressed(word):
                    # No edge across a refused token either, the rule
                    # `learn()` keeps through `_link_context`.
                    running_context = ""
                    continue
                self._ngram.learn_word(word)
                self._ngram.reinforce_context(running_context, word)
                if running_context.strip():
                    running_context = running_context.rstrip() + " "
                running_context += word + " "
                learned.append(word)
            if learned:
                self._refresh_fuzzy_frequencies(learned)
            return
        self._ngram.learn_from_pill_click(selected_word)
        self._ngram.reinforce_context(context, selected_word)
        self._refresh_fuzzy_frequencies([selected_word])

    def save(self) -> None:
        """Save all models to disk."""
        ngram_path = self._model_dir / "ngram_model.json"
        self._ngram.save(ngram_path)

        # Save PPM model
        if self._enable_ppm:
            ppm_path = self._model_dir / "ppm_model.json"
            self._ppm.save(ppm_path)

        _logger.info("Models saved")

    def save_learned(self) -> bool:
        """Save what the user taught, if any of it is new.  Returns whether it wrote.

        The save for a timer: n-gram learning only.  The character model
        learns from typing too, but it is out of the merge, so serialising
        its trie on the UI thread buys no suggestion; it is saved on quit.
        """
        return self._ngram.save(self._model_dir / "ngram_model.json", only_if_changed=True)

    def reload_from_disk(self) -> None:
        """Re-read ngram + ppm models from disk and re-discover packs.

        Used after :func:`src.data_export.import_user_data` has
        replaced the on-disk model files and the packs directory in
        place. ``NgramPredictor.load`` already replaces (not merges)
        the in-memory tables, so this is a straight swap of the
        snapshot. The pack manager is reset and re-scans the now-
        replaced packs directory so the Settings panel reflects the
        imported state.

        Enabled-pack state is reset — packs come back disabled and
        the user re-enables what they want. Re-enabling persists
        application-side via the Qt settings layer.
        """
        ngram_path = self._model_dir / "ngram_model.json"
        if ngram_path.exists():
            self._ngram.load(ngram_path)
            self._reseed_context()
            self._rebuild_fuzzy_dictionary()
        ppm_path = self._model_dir / "ppm_model.json"
        if self._enable_ppm and ppm_path.exists():
            self._ppm.load(ppm_path)
        self._pack_manager._packs.clear()
        self._pack_manager._discover_packs()
        self.packsChanged.emit()
        _logger.info("Predictor reloaded from disk")

    @staticmethod
    def _read_training_corpus() -> str:
        """The shipped training corpus with comment lines removed, or ""."""
        corpus_path = Path(__file__).parent.parent.parent / "data" / "training_corpus.txt"
        if not corpus_path.exists():
            _logger.info("No training corpus found at %s", corpus_path)
            return ""
        try:
            text = corpus_path.read_text(encoding="utf-8", errors="ignore")
        except OSError as e:
            _logger.error("Failed to read training corpus: %s", e)
            return ""
        lines = [line for line in text.split("\n") if line.strip() and not line.startswith("#")]
        return "\n".join(lines)

    def _reseed_context(self) -> None:
        """Re-apply the shipped context seeds after the user half was replaced.

        The n-gram model persists only the user's bigram / trigram counts;
        the curated pairs and the training corpus are re-read from the
        data files on every launch.  A reload from disk swaps the user
        half and, without this, would leave the tables holding nothing
        else until the next restart.  It used to work by accident: the
        persisted merged table already carried the seeds, inflated by one
        copy per launch.
        """
        self._ngram.load_common_bigrams()
        self._ngram.load_common_trigrams()
        # The generated seeds go on last so the curated pairs are what a
        # context appearing in both is anchored to; both are additive, so
        # the order does not change the result, only which file is the
        # one you go and edit when a pair is wrong.
        self._ngram.load_seed_ngrams()
        self._ngram.load_seed_ngrams(_DATA_DIR / "seed_trigrams.txt")
        text = self._read_training_corpus()
        if text:
            # Rebuilt against the replacement user history, so an import
            # cannot keep a rare corpus word the old history admitted.
            self._ngram.load_corpus_prior(text)
            self._ngram.learn_corpus_context(text)

    def _load_training_corpus(self) -> None:
        """Load default training corpus for better predictions."""
        clean_text = self._read_training_corpus()
        if not clean_text:
            return

        try:
            # Keep the shipped corpus out of persisted user history. Its
            # context rows remain base evidence, while its unigram counts
            # are a weak in-memory personal prior.
            self._ngram.load_corpus_prior(clean_text)
            self._ngram.learn_corpus_context(clean_text)
            if self._enable_ppm:
                self._ppm.train(clean_text)

            _logger.info("Training corpus loaded: %d characters", len(clean_text))
        except Exception as e:
            _logger.error("Failed to load training corpus: %s", e)

    def load_corpus(self, corpus_path: Path) -> None:
        """
        Load a text corpus for initial training.

        Args:
            corpus_path: Path to text file
        """
        if not corpus_path.exists():
            _logger.warning("Corpus not found: %s", corpus_path)
            return

        text = corpus_path.read_text(encoding="utf-8", errors="ignore")
        self._ngram.load_corpus(text)

        # Also train PPM
        if self._enable_ppm:
            self._ppm.train(text)

        self.save()

    @property
    def llm_available(self) -> bool:
        """Check if LLM is available for refinement."""
        return self._llm_available

    @property
    def enable_llm(self) -> bool:
        """Check if LLM is enabled."""
        return self._enable_llm

    @enable_llm.setter
    def enable_llm(self, value: bool) -> None:
        """Enable/disable LLM refinement."""
        self._enable_llm = value
        if value and self._transformer is None:
            self._load_llm_async()

    def get_stats(self) -> dict:
        """Get prediction engine statistics."""
        stats = self._ngram.get_stats()
        stats["llm_enabled"] = self._enable_llm
        stats["llm_available"] = self._llm_available
        stats["ppm_enabled"] = self._enable_ppm
        stats["ppm_in_merge"] = self._ppm_in_merge
        stats["merge_strategy"] = self._merge_strategy
        stats["ppm"] = self._ppm.get_stats()
        stats["fuzzy"] = self._fuzzy.get_stats()
        return stats

    # --- Merge strategy selection ---

    _VALID_MERGE_STRATEGIES = ("rank", "rrf", "linear", "loglinear")

    @property
    def merge_strategy(self) -> str:
        """The active merge strategy name.

        One of ``"rank"`` (default), ``"rrf"``, ``"linear"``,
        ``"loglinear"``.  See ``docs/architecture/HYBRID_MERGING.md`` for the
        trade-offs between them.
        """
        return self._merge_strategy

    def set_merge_strategy(self, strategy: str) -> bool:
        """Switch the active merge strategy.

        Returns True if the strategy was recognised and applied,
        False otherwise (the previous strategy is preserved).  Unknown
        strategies are logged but never raise — keeps the QML/bridge
        slot defensive against typos.
        """
        if strategy not in self._VALID_MERGE_STRATEGIES:
            _logger.warning(
                "Unknown merge strategy %r; keeping %r",
                strategy,
                self._merge_strategy,
            )
            return False
        self._merge_strategy = strategy
        _logger.info("Merge strategy set to %r", strategy)
        return True

    def set_key_positions(self, positions: Dict[str, Tuple[float, float]]) -> None:
        """Tell the fuzzy recogniser which physical key grid is on screen.

        Public forwarder so the bridge doesn't reach through the
        private ``_fuzzy`` attribute, matching ``get_unigram_freqs``
        below.  Derive the argument with
        ``fuzzy_recognizer.positions_from_layout``.
        """
        self._fuzzy.set_key_positions(positions)

    # --- Public API for callers that previously reached through to _ngram ---

    def get_unigram_freqs(self) -> Dict[str, int]:
        """Merged unigram counts (base + user).

        Public forwarder so callers don't reach through the private
        ``_ngram`` attribute.
        """
        return self._ngram.unigrams

    def get_capitalized(self, word: str, sentence_start: bool = False) -> str:
        """Return the preferred capitalisation for ``word``.

        See :meth:`NgramPredictor.get_capitalized` for the three-tier
        model.  Exposed publicly so external callers don't have to
        reach into ``_ngram``.
        """
        return self._ngram.get_capitalized(word, sentence_start)

    # --- PPM Control ---

    @property
    def enable_ppm(self) -> bool:
        """Check if PPM is enabled."""
        return self._enable_ppm

    @enable_ppm.setter
    def enable_ppm(self, value: bool) -> None:
        """Enable/disable PPM predictions."""
        self._enable_ppm = value

    def load_ppm_training_text(self, path: Path) -> bool:
        """
        Load training text for PPM model.

        Args:
            path: Path to text file

        Returns:
            True if loaded successfully
        """
        return self._ppm.load_training_text(path)

    # --- Fuzzy Recognition ---

    def check_autocorrect(self, typed_word: str, context: str = "") -> Optional[str]:
        """Return the corrected spelling for ``typed_word`` or None.

        Two-tier:
        1. **Fast path** — common-misspellings table (``data/common_misspellings.txt``).
           Direct lookup for well-known mistakes that the fuzzy machinery
           would either miss ("definately") or only weakly correct.
        2. **Slow path** — fuzzy ``should_autocorrect``, which uses spatial
           probability + frequency + edit distance.  Only fires if the
           typed word isn't already in the fuzzy dictionary, so we never
           "correct" something the user actually meant.
        """
        if not typed_word:
            return None

        # Fast path: direct table lookup.
        misspell = self._misspellings.lookup(typed_word)
        if misspell and misspell != typed_word.lower():
            self.autocorrectSuggested.emit(typed_word, misspell)
            return misspell

        # Slow path: spatial / edit-distance fuzzy correction.
        correction = self._fuzzy.should_autocorrect(typed_word, context)
        if correction:
            self.autocorrectSuggested.emit(typed_word, correction)
        return correction

    def get_key_alternatives(self, key: str) -> Dict[str, float]:
        """
        Get probability distribution over intended keys.

        Useful for debugging or advanced UI feedback.

        Args:
            key: Pressed key

        Returns:
            Dict mapping key -> probability
        """
        return self._fuzzy.get_key_alternatives(key)

    def clear_user_data(self) -> list[Path]:
        """Clear all user-learned data and rebuild base dictionaries.

        Returns the copies of the model files that could not be deleted.
        """
        self._ngram.clear_user_data()
        left = forget_failed_load(self._model_dir / "ngram_model.json")
        left += forget_failed_load(self._model_dir / "ppm_model.json")
        # Reload base dictionary and common n-grams
        self._ngram.load_base_dictionary()
        self._ngram.load_common_bigrams()
        self._ngram.load_common_trigrams()
        # The generated seeds go on last so the curated pairs are what a
        # context appearing in both is anchored to; both are additive, so
        # the order does not change the result, only which file is the
        # one you go and edit when a pair is wrong.
        self._ngram.load_seed_ngrams()
        self._ngram.load_seed_ngrams(_DATA_DIR / "seed_trigrams.txt")
        # Reset PPM models — reinitialise from scratch
        if self._enable_ppm:
            self._ppm = PPMPredictor(max_order=self._ppm.max_order)
            self._ppm_word = PPMWordPredictor(ppm=self._ppm)
        self._load_training_corpus()
        self._rebuild_fuzzy_dictionary()
        return left

    def reload_dictionary(self) -> bool:
        """Reload the base dictionary."""
        return self._ngram.load_base_dictionary()

    # --- Vocabulary Packs ---

    def get_available_packs(self) -> List[dict]:
        """Get metadata for all available vocabulary packs."""
        return self._pack_manager.get_all_pack_info()

    def get_enabled_packs(self) -> List[str]:
        """Get list of enabled pack IDs."""
        return self._pack_manager.get_enabled_packs()

    def enable_vocabulary_pack(self, pack_id: str) -> bool:
        """
        Enable a vocabulary pack and inject its vocabulary.

        Args:
            pack_id: Pack directory name (the folder the user imported)

        Returns:
            True if pack was found and enabled
        """
        if self._pack_manager.enable_pack(pack_id):
            self._pack_manager.apply_to_predictor(self._ngram)
            self._refresh_fuzzy_frequencies()
            self.packsChanged.emit()
            _logger.info("Vocabulary pack enabled: %s", pack_id)
            return True
        return False

    def disable_vocabulary_pack(self, pack_id: str) -> bool:
        """
        Disable a vocabulary pack.

        Note: Vocabulary already injected remains in the n-gram model
        for this session. It will not be re-injected on next predict.

        Args:
            pack_id: Pack directory name

        Returns:
            True if pack was found and disabled
        """
        if self._pack_manager.disable_pack(pack_id):
            self.packsChanged.emit()
            _logger.info("Vocabulary pack disabled: %s", pack_id)
            return True
        return False

    def import_vocabulary_pack(self, source_dir: str) -> str:
        """
        Import a custom vocabulary pack from a folder.

        Args:
            source_dir: Path to the pack folder (must contain dictionary.txt)

        Returns:
            Pack ID on success, empty string on failure
        """
        from pathlib import Path

        pack_id = self._pack_manager.import_pack(Path(source_dir))
        if pack_id:
            self.packsChanged.emit()
            return pack_id
        return ""

    def get_user_packs_dir(self) -> str:
        """Return the user packs directory path as a string."""
        return str(self._pack_manager.get_user_packs_dir())

    # --- Word Suppression ---

    def blacklist_word(self, word: str) -> None:
        """Remove a word from all future predictions."""
        self._ngram.blacklist_word(word)

    def unblacklist_word(self, word: str) -> None:
        """Restore a previously blacklisted word."""
        self._ngram.unblacklist_word(word)

    def mark_bad_suggestion(self, word: str) -> None:
        """Downweight a word in future predictions."""
        self._ngram.mark_bad(word)

    def mark_good_suggestion(self, word: str) -> None:
        """Boost a word and record the boost for later undo."""
        if self._learning_frozen:
            return
        self._ngram.remove_dispreference(word)
        self._ngram.mark_good(word)
        self._refresh_fuzzy_frequencies([word])

    def remove_dispreference(self, word: str) -> None:
        """Remove dispreference penalty from a word."""
        self._ngram.remove_dispreference(word)

    def unprefer(self, word: str) -> None:
        """Roll back an explicit user boost.

        The boost reached the fuzzy dictionary through the refresh, and
        that path only ever raises, so the rollback is the third event
        (with Clear Learned Data and a Data Backup import) that has to
        rebuild it; otherwise the word kept winning mid-word completions
        as if still boosted until the next restart.
        """
        self._ngram.unprefer(word)
        self._rebuild_fuzzy_dictionary()

    def record_typed_word(self, word: str) -> Optional[str]:
        """Track typed word for auto-rehabilitation of blacklisted words.

        Frozen too: three sightings inside a study block would otherwise
        put a word the participant had removed back on the bar part way
        through, changing the pills mid-condition and outliving the
        session in ``blacklist``.
        """
        if self._learning_frozen:
            return None
        return self._ngram.record_typed_word(word)

    def learn_capitalization(self, word: str, *, allow_uppercase: bool = False) -> bool:
        """Learn preferred capitalization from user typing."""
        if self._learning_frozen:
            return False
        return self._ngram.learn_capitalization(word, allow_uppercase=allow_uppercase)

    def set_capitalization(self, word: str, preferred: str) -> None:
        """Explicitly set preferred capitalization (from user edit)."""
        if self._learning_frozen:
            return
        self._ngram.capitalization[preferred.lower()] = preferred
