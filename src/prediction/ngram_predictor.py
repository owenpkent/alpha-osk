"""
N-gram based word prediction engine.

Fast, lightweight prediction using word frequency and context.
This is the "instant" layer of the hybrid approach.
"""

from __future__ import annotations

import bisect
import hashlib
import heapq
import itertools
import json
import logging
import math
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import (
    Any,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypeVar,
    cast,
    overload,
)

from ..atomic_write import atomic_write_text, load_failed, load_succeeded
from .language import ENGLISH, LanguageProfile
from .pointer_model import PointerModel
from .token_predictor import TokenPredictor

_logger = logging.getLogger("NgramPredictor")

#: Context key standing for "the start of a sentence", borrowed from the ARPA
#: convention.  It is deliberately a shape ``_tokenize`` cannot produce (the
#: word regex has no ``<`` or ``>``), so a row stored under it is unreachable
#: unless something asks for it by name, and no amount of typing can collide
#: with it.
SENTENCE_START = "<s>"

#: Characters that end a sentence, so the next word starts one.
_SENTENCE_ENDERS = ".!?"
_MISSING = object()
_DefaultT = TypeVar("_DefaultT")


class _VersionedCounts(dict[str, int]):
    """Integer counts with defaultdict behavior and a mutation version."""

    def __init__(self) -> None:
        super().__init__()
        self.version = 0

    def __missing__(self, key: str) -> int:
        self[key] = 0
        return 0

    def __setitem__(self, key: str, value: int) -> None:
        previous = self.get(key)
        if key not in self or previous != value:
            self.version += 1
        super().__setitem__(key, value)

    def __delitem__(self, key: str) -> None:
        super().__delitem__(key)
        self.version += 1

    def clear(self) -> None:
        if self:
            super().clear()
            self.version += 1

    def update(self, *args: object, **kwargs: int) -> None:
        if len(args) > 1:
            raise TypeError(f"update expected at most 1 argument, got {len(args)}")
        entries: Dict[str, int] = {}
        if args:
            entries.update(dict(cast(Any, args[0])))
        entries.update(kwargs)
        for key, value in entries.items():
            self[key] = value

    def setdefault(self, key: str, default: int = 0) -> int:
        if key in self:
            return self[key]
        self[key] = default
        return default

    @overload
    def pop(self, key: str) -> int: ...

    @overload
    def pop(self, key: str, default: _DefaultT) -> int | _DefaultT: ...

    def pop(self, key: str, default: object = _MISSING) -> object:
        if key not in self:
            if default is _MISSING:
                raise KeyError(key)
            return default
        value = super().pop(key)
        self.version += 1
        return value

    def popitem(self) -> Tuple[str, int]:
        item = super().popitem()
        self.version += 1
        return item

    # Typeshed couples dict.__ior__ to dict.__or__'s generic return overloads,
    # while this internal count map deliberately stays str-to-int.
    def __ior__(self, other: object, /) -> _VersionedCounts:  # type: ignore[override,misc]
        self.update(other)
        return self


#: Validated extra-vocabulary words, keyed on the file and the profile
#: rules that validate it. One entry: in practice a process runs one
#: language profile, and an entry holds 64,000 strings.
_EXTRA_VOCABULARY_CACHE: Dict[Tuple[object, ...], Tuple[str, ...]] = {}


class NgramPredictor:
    """
    N-gram based predictor for instant word suggestions.

    Uses unigram (word frequency) and bigram (word pairs) models
    to predict the next word based on context.
    """

    #: Whether the first word of a sentence is conditioned on
    #: :data:`SENTENCE_START` rather than falling back to raw unigram
    #: frequency.  A class attribute, like ``FuzzyRecognizer.prefix_completion``
    #: and for the same reason: it exists so the benchmark can measure the
    #: before and after, not as a user setting.  Inert unless the generated
    #: seeds supplied a ``<s>`` row.
    use_sentence_start_context: bool = True

    def __init__(
        self,
        model_path: Optional[Path] = None,
        profile: LanguageProfile = ENGLISH,
    ):
        """
        Initialize the predictor.

        Args:
            model_path: Path to saved model file. If None, starts with empty model.
            profile: Which language's word shapes, wordlists and
                always-capitalise map to use.  Defaults to English, which
                is expressed as a profile like any other rather than as
                the constants this class used to carry inline.
        """
        self.profile = profile
        # Digest of the last text written, for save(only_if_changed=True).
        self._saved_digest: Optional[bytes] = None
        # Whether a saved model has been read in full.
        self.loaded = False
        # Unigram: word -> frequency (MERGED VIEW — base + user).  Kept
        # for backwards compatibility; predict() uses the split tables
        # below.  External callers (hybrid_predictor._is_valid_word) rely
        # on this as a simple "is this word in the vocabulary" set.
        self.unigrams: Dict[str, int] = defaultdict(int)
        # Bigram: (prev_word, word) -> frequency
        self.bigrams: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
        # Trigram: (prev2, prev1, word) -> frequency (optional, more context)
        self.trigrams: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
        # The user's half of the two context tables above.  ``bigrams`` /
        # ``trigrams`` stay the merged view every reader expects; the base
        # share is whatever is left once the user's share is taken out
        # (invariant: ``bigrams[p][w] >= round(_user_bigrams[p][w])``).
        # Keeping the halves apart is what lets the shipped seeds be
        # re-applied on every launch without accumulating, lets recency
        # decay act on the user's typing without erasing the curated
        # corpus, and lets scoring trust the user's phrases in proportion
        # to how often they were typed (see ``_context_probs``).  Floats,
        # so a count decays a little at a time instead of snapping to the
        # int floor of 1, which is how 78% of a matured model's edges
        # ended up parked there permanently.  Only these two tables are
        # persisted; the base half is rebuilt from the data files.
        self._user_bigrams: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
        self._user_trigrams: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))

        # Total word count for probability calculation
        self.total_words = 0

        # Split-table scoring: predictions blend base-dictionary statistics
        # with the user's personal typing counts in probability space, so
        # frequently-typed words (e.g. "Claude") surface above common
        # English words even when the user's raw counts are small.
        #   P(w) = alpha · P_user(w) + (1 - alpha) · P_base(w)
        # alpha ("personal_weight") defaults to 0.7 — personal typing wins
        # on rank but the base dictionary still shapes the long tail.
        self._base_unigrams: Dict[str, int] = _VersionedCounts()
        self._base_total: int = 0
        # The shipped training corpus is a weak prior for the personal
        # distribution.  It lives here and nowhere else: not in
        # `user_vocab`, which it used to inflate by one copy per launch,
        # and not in the merged `unigrams` table either, because `save()`
        # persists that one, and a corpus word written there once stays in
        # the model after a later release drops it from the shipped file.
        # Every reader that needs "is this a word we know" consults
        # `in_vocabulary`, and the scorers add the share at
        # `_CORPUS_PRIOR_WEIGHT` through `_effective_typing_count`.
        self._corpus_unigrams: Dict[str, int] = defaultdict(int)
        self._corpus_total: int = 0
        self.personal_weight: float = 0.7
        # Lexically sorted references into the base dictionary support exact
        # prefix ranges without copying the strings. The versioned count map
        # invalidates both this list and the cached global top rows lazily.
        self._base_candidate_source: object | None = None
        self._base_candidate_version = -1
        self._base_candidate_words: List[str] = []
        self._base_candidate_apostrophe_words: List[Tuple[str, str]] = []
        self._base_candidate_top: Dict[int, Tuple[str, ...]] = {}
        self._base_candidate_counts_nonnegative = True

        # User-typed word counts.  Incremented by learn() / learn_word();
        # feeds P_user in the split-table score.  Recency-decayed.
        self.user_vocab: Dict[str, int] = defaultdict(int)
        # Running sum of user_vocab.values().  Maintained incrementally
        # so predict() doesn't recompute sum() (O(N)) per keystroke.
        self._user_total: int = 0

        # Word suppression: blacklisted words never appear, dispreferred are downweighted
        self.blacklist: set[str] = set()
        self.dispreference: Dict[str, int] = defaultdict(int)
        # Explicit user boosts via the prediction-pill "Show more" menu.
        # Value is the cumulative +5 boosts applied to ``unigrams`` /
        # ``user_vocab``; tracking it lets the dashboard surface the
        # word as boosted AND lets ``unprefer`` roll the boost back.
        self.preferred: Dict[str, int] = defaultdict(int)

        # Auto-rehabilitation: track how many times a blacklisted word is typed
        self._blacklist_type_count: Dict[str, int] = defaultdict(int)
        self._rehabilitate_threshold = 3

        # Capitalization: lowercase → preferred form (e.g. "owen" → "Owen")
        self.capitalization: Dict[str, str] = {}
        # Which of the above the *user* taught us, as opposed to the
        # shipped proper-noun list.  `capitalization` is written by
        # both `_load_proper_nouns` (no guards at all) and
        # `learn_capitalization` (Caps-Lock gated), and
        # `is_taught_acronym` grants an exemption that is only ever
        # safe for the second, so the two cannot share one dict as
        # their only record.  See is_taught_acronym.
        self.taught_capitalization: set[str] = set()
        # Structured tokens (phone numbers, zips, house numbers, emails).
        # `_tokenize` strips every digit and symbol, so these cannot live
        # in the vocabulary above; the store is owned here purely so it
        # rides along in this class's save/load and gets backed up with
        # the rest of what the user taught us.  See token_predictor.py.
        self.tokens = TokenPredictor()
        # Where inside a key the user tends to click, per physical slot.
        # Owned here for the same reason the token store is: it rides in
        # this class's save / load, the backup archive and Clear Learned
        # Data.  The fuzzy recognizer holds a reference to this same
        # object (the hybrid binds it), so it must be mutated in place,
        # never rebound.  See pointer_model.py.
        self.pointer = PointerModel()
        # Words that are ALWAYS capitalized regardless of position.
        # Language data, so it comes from the profile; see language.py.
        self._always_capitalize: Mapping[str, str] = profile.always_capitalize
        # Words that are common English AND names — only capitalize at
        # sentence start, not mid-sentence (avoids "the Jack was loose"
        # or "there are Many reasons").  132 entries.
        self._ambiguous_names: set = {
            # Common words that are also first names
            "art",
            "bar",
            "bell",
            "bill",
            "bird",
            "bob",
            "bud",
            "buddy",
            "cam",
            "candy",
            "carol",
            "carry",
            "chase",
            "cliff",
            "con",
            "dale",
            "dawn",
            "dean",
            "desire",
            "don",
            "dot",
            "drew",
            "earl",
            "faith",
            "fan",
            "fern",
            "flora",
            "frank",
            "gay",
            "gene",
            "glad",
            "glen",
            "grace",
            "grant",
            "guy",
            "happy",
            "heath",
            "honor",
            "hope",
            "hunter",
            "iris",
            "ivy",
            "jack",
            "jade",
            "jan",
            "jean",
            "jerry",
            "jimmy",
            "joe",
            "john",
            "joy",
            "june",
            "junior",
            "kit",
            "lady",
            "lance",
            "lane",
            "lee",
            "lib",
            "lily",
            "lucky",
            "man",
            "many",
            "mark",
            "marine",
            "matt",
            "max",
            "may",
            "mercy",
            "mike",
            "min",
            "miss",
            "nick",
            "norm",
            "olive",
            "pat",
            "pearl",
            "pen",
            "penny",
            "pet",
            "peter",
            "princess",
            "queen",
            "ray",
            "reed",
            "rob",
            "robin",
            "rocky",
            "rose",
            "row",
            "ruby",
            "sandy",
            "see",
            "shell",
            "son",
            "song",
            "soon",
            "sue",
            "sun",
            "terry",
            "thu",
            "tiny",
            "troy",
            "valentine",
            "van",
            "violet",
            "wade",
            "ward",
            "will",
            "winter",
            "young",
            # Common words that overlap with other proper nouns
            "alpha",
            "angel",
            "angeles",
            "angle",
            "brain",
            "delta",
            "echo",
            "edge",
            "else",
            "era",
            "forest",
            "glory",
            "golden",
            "loan",
            "long",
            "love",
            "manual",
            "moon",
            "nova",
            "numbers",
            "season",
        }
        self._load_proper_nouns()

        # Recency decay: every N learn() calls, scale user frequencies down
        # so recent words gradually outweigh older ones
        self._learn_count = 0
        self._decay_interval = 50  # decay every 50 learn() calls
        self._decay_factor = 0.95  # multiply by this on each decay

        # Fragment filter: unknown words must pass a shape check AND be
        # sighted _candidate_threshold times before entering user_vocab.
        # Keeps random consonant clusters and one-off keyboard slips out
        # of predictions.  Gboard / AOSP LatinIME use a similar gate.
        # Parallel _candidate_last_seen tracks the most-recent sighting
        # time so accidental sightings expire if never reinforced — see
        # _sweep_stale_candidates.
        self._candidate_counts: Dict[str, int] = defaultdict(int)
        self._candidate_last_seen: Dict[str, float] = {}
        self._candidate_threshold: int = 3
        # 30 days. A candidate not re-sighted within this window is
        # dropped at the next decay tick. Picks a balance between
        # forgiving slow learners (a word the user uses once a fortnight
        # still gets to 3 sightings before timing out) and not letting
        # stale typos linger forever in the pool.
        self._candidate_max_age_seconds: float = 30 * 86400

        # Load Google 10K wordlist (frequency-ranked) if available
        self._load_frequency_wordlist()

        # Fallback common words if wordlist not available
        if self.total_words == 0:
            self._common_words = [
                "the",
                "be",
                "to",
                "of",
                "and",
                "a",
                "in",
                "that",
                "have",
                "I",
                "it",
                "for",
                "not",
                "on",
                "with",
                "he",
                "as",
                "you",
                "do",
                "at",
                "this",
                "but",
                "his",
                "by",
                "from",
                "they",
                "we",
                "say",
                "her",
                "she",
                "or",
                "an",
                "will",
                "my",
                "one",
                "all",
                "would",
                "there",
                "their",
                "what",
                "so",
                "up",
                "out",
                "if",
                "about",
                "who",
                "get",
                "which",
                "go",
                "me",
                "is",
                "are",
                "was",
                "were",
                "been",
                "being",
                "am",
                "can",
                "could",
                "may",
                "might",
                "must",
                "shall",
                "should",
                "will",
                "would",
                "need",
                "want",
                "like",
                "hello",
                "hi",
                "thanks",
                "thank",
                "please",
                "yes",
                "no",
                "okay",
                "ok",
            ]
            for word in self._common_words:
                self.unigrams[word] = 100
                self._base_unigrams[word] = 100
                self._base_total += 100
            self.total_words = len(self._common_words) * 100

        self._load_extra_vocabulary()

        # Load saved model if provided
        if model_path and model_path.exists():
            self.load(model_path)

    def _load_frequency_wordlist(self) -> None:
        """
        Load Google 10K wordlist as frequency-ranked vocabulary.

        Words are ranked by frequency in Google's Trillion Word Corpus.
        Position in file = frequency rank (line 1 = most common word).
        """
        wordlist_path = self.profile.frequency
        if wordlist_path is None:
            return

        if not wordlist_path.exists():
            _logger.debug("Google 10K wordlist not found: %s", wordlist_path)
            return

        try:
            with open(wordlist_path, "r") as f:
                words = [line.strip().lower() for line in f if line.strip()]

            # The Google 10K list is scraped from web search corpora and
            # contains every letter of the alphabet plus ~370 two-letter
            # abbreviations / state codes / fragments (pm, cd, uk, tx,
            # th, re, de, etc.). Each lands at frequency ~9700, so a
            # one-letter prefix surfaces all 26 letters in the pills.
            # Apply the same plausibility filter we use for learned
            # words so the OSK doesn't suggest "c", "x", "tv", "uk".
            kept = 0
            max_freq = len(words)
            for rank, word in enumerate(words):
                if not self._is_plausible_word(word):
                    continue
                frequency = max_freq - rank
                self.unigrams[word] = frequency
                self._base_unigrams[word] = frequency
                self._base_total += frequency
                self.total_words += frequency
                kept += 1

            _logger.info(
                "Google 10K wordlist loaded: %d words (%d filtered as fragments)",
                kept,
                len(words) - kept,
            )
        except Exception as e:
            _logger.warning("Failed to load Google 10K wordlist: %s", e)

        # Load supplementary 20K wordlist (lower frequency tier)
        supplement_path = (
            Path(__file__).parent.parent.parent / "data" / "google-20000-supplement.txt"
        )
        if supplement_path.exists():
            try:
                with open(supplement_path, "r") as f:
                    supplement = [line.strip().lower() for line in f if line.strip()]
                kept = 0
                for rank, word in enumerate(supplement):
                    if not self._is_plausible_word(word):
                        continue
                    if word not in self.unigrams:
                        # Lower frequency tier: these words rank below the 10K list
                        frequency = max(1, 500 - rank // 20)
                        self.unigrams[word] = frequency
                        self._base_unigrams[word] = frequency
                        self._base_total += frequency
                        self.total_words += frequency
                    kept += 1
                _logger.info(
                    "Supplement wordlist loaded: %d words (%d filtered as fragments)",
                    kept,
                    len(supplement) - kept,
                )
            except Exception as e:
                _logger.warning("Failed to load supplement wordlist: %s", e)

    def _load_proper_nouns(self) -> None:
        """Load built-in proper nouns for auto-capitalization."""
        path = Path(__file__).parent.parent.parent / "data" / "proper_nouns.txt"
        if not path.exists():
            return
        try:
            with open(path, "r") as f:
                for line in f:
                    word = line.strip()
                    if word and not word.startswith("#"):
                        self.capitalization[word.lower()] = word
            _logger.info("Proper nouns loaded: %d entries", len(self.capitalization))
        except Exception as e:
            _logger.warning("Failed to load proper nouns: %s", e)

    def learn_capitalization(self, word: str, *, allow_uppercase: bool = False) -> bool:
        """Learn preferred capitalization from user typing.

        Only stores non-trivial capitalization (not all-lower or first-letter-upper
        for words that aren't already known proper nouns).  Single-character
        words are skipped (handled by _always_capitalize).

        All-uppercase typings ("HELLO", "WORLD") are skipped by default —
        those almost always come from Caps Lock being on, not a deliberate
        signal that the word is canonically uppercase. Without this
        guard, every word the user types with caps lock on would
        pollute the capitalisation table, and predictions would come
        back shouty. Genuine acronyms (HBO, IBM, NASA) are loaded via
        `_load_proper_nouns` directly into ``self.capitalization``,
        bypassing this learn path, so they still work.

        Pass ``allow_uppercase=True`` when the caller has positive
        evidence that the user typed all-caps deliberately (e.g.
        Caps Lock was off for every char of the word — the user
        right-clicked / shifted each letter individually). The bridge
        gates this on its `_word_typed_under_caps_lock` flag.

        Returns True if a new or updated capitalization was saved.
        """
        if not word or len(word) < 2:
            return False
        if word.isupper() and not allow_uppercase:
            return False
        lower = word.lower()
        existing = self.capitalization.get(lower)
        # Always learn if user typed something with mixed case like "iPhone"
        # or capitalized a word that isn't in our proper nouns list
        if word != lower and word != lower.capitalize():
            # Unusual casing like "iPhone", "McDonald" — always learn
            self.capitalization[lower] = word
            self.taught_capitalization.add(lower)
        elif word[0].isupper() and word[1:].islower():
            # Standard proper noun casing: "Owen", "Paris"
            # Learn it (may override existing entry with user preference)
            self.capitalization[lower] = word
            self.taught_capitalization.add(lower)
        else:
            return False
        return self.capitalization.get(lower) != existing

    def get_capitalized(self, word: str, sentence_start: bool = False) -> str:
        """Return capitalization for a word.

        Only the "I" family ("I", "I'm", "I'll", "I'd", "I've") is
        auto-capitalized. Sentence-start auto-cap and the proper-noun /
        learned-capitalization tiers were removed because they fired on
        too many common English words ("hope", "rose", "may", "mark",
        and the post-period word in any sentence). The user's intent —
        capitalize when shift / caps lock is engaged — is captured
        downstream by the typed-prefix mirror in
        ``KeyboardBridge._display_cased``.

        ``self.capitalization`` is otherwise still populated by
        ``_load_proper_nouns`` and ``learn_capitalization`` and persisted
        with the model, but is intentionally not consulted here. Keeping
        it lets a future opt-in switch re-enable proper-noun cap without
        losing the accumulated user preferences.

        The **one** entry it does consult is a taught acronym (see
        :meth:`is_taught_acronym`), under two further guards, and that is
        not the removed Tier 3 creeping back.  Tier 3 was wrong because
        it fired on ordinary words ("will", "may", "rose", "hope") and
        on mixed-case forms the user had typed lowercase, so both are
        excluded here:

        - **not a shipped word** (``_base_unigrams``): "us", "ok", "it"
          and "no" stay lowercase however the user once typed them.
          "pr", "prs", "qml" are not words at all, so the taught form is
          the only casing they have ever had.
        - **acronym-shaped**, i.e. all caps but for a plural "s".
          "ZigZaqCorp" is a brand rather than an acronym and stays
          lowercase, because ``_display_cased`` already renders it
          correctly from the typed prefix: the user types those capitals
          on the way in.  An acronym is the case that mirror cannot
          reach, since every capital after the first falls outside any
          prefix short enough to still want a pill, so "PR" comes back
          "Pr" and gets retyped by hand.  That is the whole complaint
          this exemption answers.

        Args:
            word: The word to capitalize (usually lowercase).
            sentence_start: Kept for API compatibility; ignored.
        """
        lower = word.lower()
        if lower in self._always_capitalize:
            return self._always_capitalize[lower]
        taught = self.capitalization.get(lower, "")
        if (
            lower not in self._base_unigrams
            and self.is_taught_acronym(lower)
            and taught.rstrip("s").isupper()
        ):
            return taught
        return word

    # Linear-interpolation weights for next-word scoring.  Mirrors the
    # classic Presage / LatinIME recipe: trigram evidence dominates,
    # bigram is the main fallback, unigram is the long-tail anchor.
    # All three probabilities live in [0, 1] so the weighted sum is
    # itself a probability — no SCALE-vs-raw-count mismatch.
    _LAMBDA_TRI = 0.5
    _LAMBDA_BI = 0.3
    _LAMBDA_UNI = 0.2

    # How far to trust the user's own context counts against the base
    # corpus, per prefix.  The user's distribution gets weight
    # ``U / (U + prior)`` where ``U`` is how many times the user has typed
    # anything after this prefix and ``prior`` is
    # ``_CONTEXT_PRIOR_FLOOR + _CONTEXT_BASE_TRUST * (base count for the
    # prefix)``.  Two things this shape buys, and both were measured
    # failures of the single merged table: a phrase typed once after a
    # word with a rich seed table (2,600 seed mass behind "the") needed
    # 55 typings to reach the pills, and a phrase typed once after a word
    # with no seeds at all was scored as a certainty (P = 1.0).  With the
    # seeds loaded at 50 per curated pair, a trust of 0.02 makes one
    # curated pair worth one user typing; the floor keeps a prefix with
    # no base evidence from handing a single sighting the whole
    # distribution (one typing gets 1 / 6, five get 1 / 2).  With no user
    # evidence the formula collapses to the base distribution exactly, so
    # a fresh model scores byte-for-byte as it did before the split.
    _CONTEXT_PRIOR_FLOOR = 5.0
    _CONTEXT_BASE_TRUST = 0.02
    # Shipped corpus evidence is a weak prior in the personal distribution.
    _CORPUS_PRIOR_WEIGHT = 0.1
    # A user context count below this after decay is dropped.  At the
    # 0.95 decay factor a single typing survives about 45 decay ticks,
    # roughly a week of ordinary typing, before it is forgotten.
    _USER_CONTEXT_MIN = 0.1

    def predict(self, context: str, n: int = 5) -> List[str]:
        """
        Predict next words based on context.

        Thin wrapper around :meth:`predict_with_scores` that strips the
        scores.  Kept for callers (and external integrations) that only
        need the ranked word list.

        Args:
            context: The text typed so far (full or partial word at end)
            n: Number of predictions to return

        Returns:
            List of predicted words, most likely first
        """
        return [word for word, _ in self.predict_with_scores(context, n)]

    def predict_with_scores(self, context: str, n: int = 5) -> List[Tuple[str, float]]:
        """
        Predict next words with their interpolated probability scores.

        Scoring is a linear interpolation of conditional probabilities:

            score(w) = λ₃·P(w | w₋₂, w₋₁) + λ₂·P(w | w₋₁) + λ₁·P_uni(w)

        where P_uni is the split-table personal/base mix
        (``alpha·P_user + (1−alpha)·P_base``).  When there is no
        preceding context (pure partial-word completion), the weighted
        formula collapses to P_uni so the long-tail unigram ranking
        isn't artificially depressed.

        Returned scores are unnormalised — they're the raw interpolated
        values used internally for ranking.  Callers that need
        comparable probabilities across predictors (e.g. the merge
        strategies in :class:`HybridPredictor`) must normalise per
        source before combining.

        Args:
            context: The text typed so far (full or partial word at end)
            n: Number of predictions to return

        Returns:
            List of ``(word, score)`` tuples, most likely first
        """
        # IMPORTANT: Check for trailing space BEFORE stripping
        # Trailing space = user finished word, predict NEXT word
        # No trailing space = user typing, complete CURRENT word
        ends_with_space = context.endswith(" ")

        context_clean = context.lower().strip()

        # Check if user is mid-word (no trailing space in original)
        partial_word = ""
        if not context_clean:
            words: List[str] = []
        else:
            words = self._tokenize(context_clean)
            if not ends_with_space and words:
                partial_word = words[-1]
                words = words[:-1]
            # else: user finished word (space at end) — predict next word

        # A word that begins a sentence is conditioned on the sentence
        # boundary, not on the tail of the previous sentence: after "i am
        # tired." the useful pills are sentence openers, and "tired" is
        # actively misleading.  The empty context is the same case (the first
        # word of anything), and it used to fall straight through to raw
        # unigram frequency, which offers "the, of, and, to" to a user about
        # to type "i" or "can".  Both are routed to the SENTENCE_START row
        # instead, which is an ordinary bigram row and so needs no special
        # scoring.  Guarded because the row only exists when the generated
        # seeds are present, and gated by the attribute so the benchmark can
        # measure with and without.
        if self.use_sentence_start_context and not partial_word:
            starting = not words or (
                ends_with_space and context_clean and context_clean[-1] in _SENTENCE_ENDERS
            )
            if starting and self.bigrams.get(SENTENCE_START):
                words = [SENTENCE_START]

        if not words and not partial_word:
            return self._top_unigrams_with_scores(n)

        # Conditional trigram probabilities for this 2-word prefix.
        # Normalising by the prefix-total turns raw counts into
        # P(w | w₋₂, w₋₁), which is what the interpolation expects.
        trigram_probs: Dict[str, float] = {}
        if len(words) >= 2:
            key = f"{words[-2]} {words[-1]}"
            trigram_probs = self._context_probs(
                self.trigrams.get(key), self._user_trigrams.get(key)
            )

        # Conditional bigram probabilities for the 1-word prefix.
        bigram_probs: Dict[str, float] = {}
        if len(words) >= 1:
            prev_word = words[-1]
            bigram_probs = self._context_probs(
                self.bigrams.get(prev_word), self._user_bigrams.get(prev_word)
            )

        alpha = self.personal_weight
        user_total = self._effective_typing_total()
        base_total = self._base_total
        # Decide the per-component weights.  When there's no context to
        # condition on, use unigram at full strength instead of λ₁·P_uni
        # — the trigram/bigram terms are identically zero, and down-
        # weighting unigram in that case would needlessly flatten
        # ranking.  Same logic when the user has typed a preceding word
        # the model has never seen (no bigram context): fall back to
        # unigram-at-full-weight rather than λ₁·P_uni.
        has_context = bool(trigram_probs) or bool(bigram_probs)
        if has_context:
            w_tri = self._LAMBDA_TRI
            w_bi = self._LAMBDA_BI
            w_uni = self._LAMBDA_UNI
        else:
            w_tri = 0.0
            w_bi = 0.0
            w_uni = 1.0

        # Sparse sources are always retained. Under ordinary nonnegative
        # weights, a base-only word's score is a fixed nonnegative multiple
        # of its base frequency. Therefore no base word below the top ``n``
        # matching frequencies can enter the final top ``n``. Lexical order
        # resolves the equal-score boundary exactly. Unusual weights fall
        # back to the full base scan so this optimization cannot change them.
        seen_words: set[str] = set()
        seen_words.update(trigram_probs.keys())
        seen_words.update(bigram_probs.keys())
        seen_words.update(self.user_vocab.keys())
        # Corpus-prior words carry their own effective personal count. They
        # must always be present, because base-frequency pruning only bounds
        # words scored from the base distribution alone.
        seen_words.update(self._corpus_unigrams.keys())
        if self._can_prune_base_candidates(
            n=n,
            alpha=alpha,
            weights=(w_tri, w_bi, w_uni),
            trigram_probs=trigram_probs,
            bigram_probs=bigram_probs,
        ):
            seen_words.update(self._top_base_candidates(partial_word, n))
        else:
            seen_words.update(self._base_unigrams.keys())

        candidates: Dict[str, float] = {}
        for word in seen_words:
            if not self._matches_partial(word, partial_word):
                continue
            p_tri = trigram_probs.get(word, 0.0)
            p_bi = bigram_probs.get(word, 0.0)
            base_freq = self._base_unigrams.get(word, 0)
            user_freq = self._effective_typing_count(word)
            p_base = (base_freq / base_total) if base_total else 0.0
            p_user = (user_freq / user_total) if user_total else 0.0
            p_uni = alpha * p_user + (1.0 - alpha) * p_base

            score = w_tri * p_tri + w_bi * p_bi + w_uni * p_uni
            if score > 0:
                candidates[word] = score

        sorted_candidates = sorted(candidates.items(), key=lambda item: (-item[1], item[0]))
        return sorted_candidates[:n]

    def _matches_partial(self, word: str, partial: str) -> bool:
        """Check if word matches partial input.

        The apostrophe in a contraction is optional in the *typed* prefix,
        so "ill" reaches "i'll", "hes" reaches "he's" and "im" reaches
        "i'm".  This is not a fuzzy correction and deliberately does not
        live in the fuzzy source: a user who types "ill" for "I'll" has
        not mis-clicked, they have skipped a character that costs an extra
        click here (and a layer hop on the compact layouts), which is the
        same reasoning `_APOSTROPHE_INSERTION_PROB` already encodes for the
        whole-word path.  Matching here lets the contraction compete on its
        own count against the other exact completions, which is the only
        way it can win: "ill" is a live prefix of eight ordinary words, so
        the prefix beam's apostrophe path (an omitted click at -2.5, past
        `FREQUENCY_MAY_BUY`) is clamped below every one of them and never
        reaches the bar at all.

        Only when the user has typed no apostrophe themselves.  Once they
        have, "don'" already matches "don't" exactly, and stripping would
        make the prefix mean less than what was typed rather than more.
        """
        if not partial:
            return True
        if word.startswith(partial):
            return True
        if "'" in word and "'" not in partial:
            return word.replace("'", "").startswith(partial)
        return False

    def _can_prune_base_candidates(
        self,
        *,
        n: int,
        alpha: float,
        weights: Tuple[float, float, float],
        trigram_probs: Mapping[str, float],
        bigram_probs: Mapping[str, float],
    ) -> bool:
        """Whether base-frequency pruning has its nonnegative guarantees."""
        if n <= 0 or not 0.0 <= alpha <= 1.0:
            return False
        if any(not 0.0 <= weight <= 1.0 for weight in weights):
            return False
        if self._base_total < 0 or self._user_total < 0:
            return False
        if any(count < 0 for count in self.user_vocab.values()):
            return False
        if self._corpus_total < 0:
            return False
        if any(self._effective_typing_count(word) < 0.0 for word in self._corpus_unigrams):
            return False
        if any(probability < 0.0 for probability in trigram_probs.values()):
            return False
        if any(probability < 0.0 for probability in bigram_probs.values()):
            return False
        self._ensure_base_candidate_index()
        return self._base_candidate_counts_nonnegative

    def _ensure_base_candidate_index(self) -> None:
        """Refresh sorted base references after any base-count mutation.

        ``_VersionedCounts`` covers every internal writer and ordinary direct
        test mutation. If a caller replaces the mapping with an unversioned
        dict, rebuilding on every call preserves correctness for that unusual
        case instead of trusting a stale cache.
        """
        counts = self._base_unigrams
        version = counts.version if isinstance(counts, _VersionedCounts) else None
        if (
            version is not None
            and self._base_candidate_source is counts
            and self._base_candidate_version == version
        ):
            return
        self._base_candidate_words = sorted(counts)
        self._base_candidate_apostrophe_words = sorted(
            (word.replace("'", ""), word) for word in counts if "'" in word
        )
        self._base_candidate_top.clear()
        self._base_candidate_counts_nonnegative = all(count >= 0 for count in counts.values())
        self._base_candidate_source = counts if version is not None else None
        self._base_candidate_version = version if version is not None else -1

    @staticmethod
    def _prefix_successor(prefix: str) -> Optional[str]:
        """Smallest string above every string beginning with ``prefix``."""
        characters = list(prefix)
        for index in range(len(characters) - 1, -1, -1):
            codepoint = ord(characters[index])
            if codepoint < sys.maxunicode:
                characters[index] = chr(codepoint + 1)
                return "".join(characters[: index + 1])
        return None

    def _top_base_candidates(self, partial: str, n: int) -> Tuple[str, ...]:
        """Best ``n`` matching base words by ``(-frequency, word)``.

        Prefix ranges come from the lexically sorted pointer list. The empty
        prefix is the next-word hot path, so its small top row is cached by
        requested size until a versioned base mutation invalidates it.
        """
        self._ensure_base_candidate_index()
        cache_result = not partial and n <= 32
        if not partial:
            cached = self._base_candidate_top.get(n)
            if cached is not None:
                return cached
            start = 0
            stop = len(self._base_candidate_words)
        else:
            start = bisect.bisect_left(self._base_candidate_words, partial)
            successor = self._prefix_successor(partial)
            stop = (
                len(self._base_candidate_words)
                if successor is None
                else bisect.bisect_left(self._base_candidate_words, successor, start)
            )

        words: itertools.chain[str] | itertools.islice[str]
        words = itertools.islice(self._base_candidate_words, start, stop)
        if partial and "'" not in partial:
            apostrophe_start = bisect.bisect_left(
                self._base_candidate_apostrophe_words, (partial, "")
            )
            apostrophe_successor = self._prefix_successor(partial)
            apostrophe_stop = (
                len(self._base_candidate_apostrophe_words)
                if apostrophe_successor is None
                else bisect.bisect_left(
                    self._base_candidate_apostrophe_words,
                    (apostrophe_successor, ""),
                    apostrophe_start,
                )
            )
            apostrophe_words = (
                word
                for _, word in self._base_candidate_apostrophe_words[
                    apostrophe_start:apostrophe_stop
                ]
            )
            words = itertools.chain(words, apostrophe_words)

        ranked = tuple(
            heapq.nsmallest(
                n,
                dict.fromkeys(words),
                key=lambda word: (-self._base_unigrams[word], word),
            )
        )
        if cache_result:
            self._base_candidate_top[n] = ranked
        return ranked

    def _top_unigrams(self, n: int) -> List[str]:
        """Get top n words by frequency."""
        return [word for word, _ in self._top_unigrams_with_scores(n)]

    def _top_unigrams_with_scores(self, n: int) -> List[Tuple[str, float]]:
        """Top n words by frequency, with the raw frequency as score.

        Used by :meth:`predict_with_scores` when there is no context to
        condition on.  The raw integer frequency stands in for the
        unigram probability (callers normalise per source before
        combining).  The corpus prior joins at its own weight, the same
        `_CORPUS_PRIOR_WEIGHT` the context path applies, rather than at
        full count: it is not in `unigrams` at all (see `in_vocabulary`).
        """
        scores: Dict[str, float] = {word: float(freq) for word, freq in self.unigrams.items()}
        weight = self._CORPUS_PRIOR_WEIGHT
        for word, freq in self._corpus_unigrams.items():
            scores[word] = scores.get(word, 0.0) + weight * freq
        sorted_words = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return sorted_words[:n]

    def _tokenize(self, text: str) -> List[str]:
        """Split text into words, per the active language's word shape."""
        return self.profile.word_re.findall(text.lower())

    def in_vocabulary(self, word: str) -> bool:
        """Is *word* one the model knows: merged table or corpus prior.

        The corpus prior is deliberately absent from ``unigrams`` (see the
        constructor note), so a membership test on that table alone would
        call every corpus-only word unknown and the hybrid would refuse to
        show it.  The base table is consulted too: ``load()`` replaces the
        merged table with the file's, so a hand-built or partial model
        file can leave a shipped word out of ``unigrams`` while it is
        still scored from ``_base_unigrams``.  This is the one test for
        "known word" that every half satisfies.
        """
        return word in self.unigrams or word in self._base_unigrams or word in self._corpus_unigrams

    def _validated_extra_words(self) -> Tuple[str, ...]:
        """The wordlist, parsed and validated, shared across instances.

        Validation is re-run on load rather than trusted from the
        generator, the same rule the token store follows: the file can be
        hand-edited, or arrive in an imported archive, and the generator's
        guarantees say nothing about the bytes actually on disk. But the
        work is a pure function of the file and the profile's rules, so
        every instance after the first was redoing it: about 125 ms and a
        per-character scan of 64,000 words, on every construction, which is
        roughly 1,300 times in the test suite.

        The key covers everything the validation reads, including the
        file's mtime and size, so an edited file is re-validated rather
        than served from the cache.

        **The taught-acronym override is why this takes a guard rather
        than an ordering assumption.** ``_is_plausible_word`` can admit a
        word it would otherwise reject through ``is_taught_acronym``, which
        reads ``taught_capitalization``. Note which table that is: proper
        nouns fill ``capitalization`` and leave ``taught_capitalization``
        empty, and only ``load`` and ``learn_capitalization`` add to it,
        both of which run after this. So the set is empty here today on
        both call paths, and the two paths do not even agree on their
        order: the constructor loads proper nouns first, ``clear_user_data``
        loads them last. Rather than depend on any of that, an instance
        that already has a taught acronym skips the cache and does the full
        pass, so reordering can cost time but cannot cost correctness.
        """
        path = self.profile.extra_vocabulary
        if path is None:
            return ()

        if self.taught_capitalization:
            return self._parse_extra_words(path)

        stat = path.stat()
        key = (
            str(path),
            stat.st_mtime_ns,
            stat.st_size,
            self.profile.word_re.pattern,
            frozenset(self.profile.short_words),
            frozenset(self.profile.vowels),
            frozenset(self.profile.semivowels),
        )
        cached = _EXTRA_VOCABULARY_CACHE.get(key)
        if cached is not None:
            return cached

        words = self._parse_extra_words(path)
        _EXTRA_VOCABULARY_CACHE.clear()  # one profile per process in practice
        _EXTRA_VOCABULARY_CACHE[key] = words
        return words

    def _parse_extra_words(self, path: Path) -> Tuple[str, ...]:
        """Read and validate the wordlist. See :meth:`_validated_extra_words`."""
        words: List[str] = []
        with path.open(encoding="utf-8") as source:
            for line in source:
                word = line.strip().lower()
                if (
                    not word
                    or word.startswith("#")
                    or not self.profile.word_re.fullmatch(word)
                    or not self._is_plausible_word(word)
                ):
                    continue
                words.append(word)
        return tuple(words)

    def _load_slurs(self) -> frozenset[str]:
        """The profile's slur list, or an empty set if it cannot be read.

        Fails open for the reason ``_load_extra_vocabulary`` does: this runs
        on the load path, and a missing data file must not stop the keyboard
        starting. The shipped wordlists already exclude these words, so the
        only cost of failing is that an old saved model keeps them a while.
        """
        path = self.profile.slurs
        if path is None:
            return frozenset()
        try:
            text = path.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001 - see the docstring
            _logger.warning("Could not read slur list %s; not stripping", path)
            return frozenset()
        return frozenset(
            line.strip().lower()
            for line in text.splitlines()
            if line.strip() and not line.startswith("#")
        )

    def _load_extra_vocabulary(self) -> None:
        """Add the profile's unranked vocabulary to the base prior only.

        A spelling list supplies coverage, not conversational frequencies.
        One count each makes the words available without promoting the tail
        above existing common words, and keeps the whole list out of
        ``user_vocab``, so none of it reads as personal history.

        **Every exception is caught, and the breadth is deliberate.** This
        runs inside ``__init__``, so anything escaping it stops the keyboard
        starting, and the user whose only input device is this keyboard
        cannot then go and repair the file. Catching ``OSError`` alone left
        a decode error, or any surprise in the file's shape, propagating out
        of construction. Failing the other way costs a smaller vocabulary,
        which is what a fresh install has anyway.
        """
        if self.profile.extra_vocabulary is None:
            return
        try:
            words = self._validated_extra_words()
        except Exception:  # noqa: BLE001 - see the docstring
            _logger.warning(
                "Could not load extra vocabulary %s; continuing without it",
                self.profile.extra_vocabulary,
            )
            return

        # The membership test stays per instance: what is already known
        # depends on the saved model and on which packs are enabled, so it
        # is not a property of the file.
        for word in words:
            if word in self._base_unigrams:
                continue
            self._base_unigrams[word] = 1
            self._base_total += 1
            self.unigrams[word] += 1
            self.total_words += 1

    def vocabulary(self) -> Set[str]:
        """Every word the model knows: merged table, base table and corpus prior."""
        return set(self.unigrams) | set(self._base_unigrams) | set(self._corpus_unigrams)

    def vocabulary_ordered(self) -> Iterable[str]:
        """:meth:`vocabulary` in a stable order, for the packed indexes.

        The same three layers, deduplicated by first appearance instead of
        collapsed into a set, because a set's iteration order is salted per
        process and the packed prefix index breaks equal scores by insertion
        order. Kept beside ``vocabulary`` rather than inlined at the call
        site so what counts as the model's vocabulary is still stated once:
        the corpus prior in particular lives outside the merged table, and a
        caller walking only ``unigrams`` silently drops it.
        """
        return dict.fromkeys(
            itertools.chain(self.unigrams, self._base_unigrams, self._corpus_unigrams)
        )

    def _effective_typing_count(self, word: str) -> float:
        """Return one word's effective personal count, including corpus prior."""
        return self.user_vocab.get(word, 0) + self._CORPUS_PRIOR_WEIGHT * self._corpus_unigrams.get(
            word, 0
        )

    def _effective_typing_total(self) -> float:
        """Return the denominator shared by n-gram and fuzzy scoring."""
        return self._user_total + self._CORPUS_PRIOR_WEIGHT * self._corpus_total

    def is_taught_acronym(self, word: str) -> bool:
        """True if the user has taught us *word* as a multi-capital form.

        This is the one exemption from the shape filter below, and it
        exists because that filter cannot tell a vowel-less acronym from
        a vowel-less keyboard slip: "PR", "PRs", "QML" and "npm" fail it
        for exactly the reason "xqz", "th" and "sm" do.  The signal that
        separates them is what the user paid to type it.

        ``learn_capitalization`` stores the display form of a word typed
        with deliberate casing, and the bridge only lets an all-caps one
        through when Caps Lock was off for every character, meaning the
        user right-clicked or shifted each letter individually.  Two
        capitals is therefore several deliberate clicks on this
        keyboard, which no slip pays.

        **Two capitals, not one**, and that is the load-bearing half: a
        single leading capital is what every word at a sentence start
        carries, so "Th" left by an interrupted word would otherwise buy
        itself an exemption and land back in the vocabulary, which is
        the fragment class the filter exists to reject.

        **The entry has to be one the user taught**, which is why
        this consults ``taught_capitalization`` and not the dict
        alone.  ``_load_proper_nouns`` writes the shipped
        ``proper_nouns.txt`` into ``self.capitalization`` with none
        of the guards above, so that dict on its own cannot tell
        'the user right-clicked every letter' from 'it came with
        the app'.  Today the shipped file's only acronym-shaped
        entries (HBO, IBM, LG, NASA) are all base-dictionary words
        and get excluded downstream by accident rather than by
        design; the next one that is not (ATM, USA, URL) would
        capitalise itself for every user having been taught
        nothing, which is the proper-noun tier this project removed
        on purpose.  An entry of unknown provenance therefore reads
        as *not* taught: the cost is re-teaching an acronym after an
        upgrade, set against silently reinstating that tier.
        """
        lower = word.lower()
        if lower not in self.taught_capitalization:
            return False
        stored = self.capitalization.get(lower)
        if not stored:
            return False
        return sum(1 for c in stored if c.isupper()) >= 2

    def _is_plausible_word(self, word: str) -> bool:
        """Reject obvious keyboard-slip fragments.

        Rules:
          - length ≤ 2: must be on the profile's short-word allow-list
          - length ≥ 3: must contain at least one vowel AND at least one
            letter that is not a strict vowel.  The two-sided check
            rejects both all-consonant clusters ("xqz") and vowel mashing
            ("aaaa", "iii").  A *semivowel* counts on both sides, which
            in English is 'y': it passes the vowel half (so "cry",
            "rhythm" survive) and the consonant half (so "eye", "aye"
            still do too).

        Either rule can be overridden by :meth:`is_taught_acronym`, the
        only way a word the profile calls implausible gets in.  It is
        checked last rather than first so the common case stays one
        length test or one pass over the characters.

        All three sets come from ``self.profile``; see language.py for
        why they are not literals here any more.
        """
        n = len(word)
        if n == 0:
            return False
        if n <= 2:
            if self.profile.is_short_word(word):
                return True
            return self.is_taught_acronym(word)
        vowels = self.profile.vowels
        semivowels = self.profile.semivowels
        has_vowel = False
        has_consonant = False
        for c in word:
            if c in vowels:
                has_vowel = True
            elif c in semivowels:
                has_vowel = True
                has_consonant = True
            elif c.isalpha():
                has_consonant = True
        if has_vowel and has_consonant:
            return True
        return self.is_taught_acronym(word)

    def learn(self, text: str, *, corpus: bool = False) -> List[str]:
        """
        Learn from new text, updating n-gram frequencies.

        ``corpus=True`` marks the text as shipped training data rather
        than the user's typing: the bigram / trigram pairs then go to the
        base share of the context tables, which is re-read from the data
        files on every launch and never persisted, instead of to the
        user's share, which is.  The unigram side is unchanged either way.

        Unknown words pass through a two-stage filter:
          1. Shape check — rejects all-consonant clusters and untrusted
             1-/2-letter fragments outright.
          2. Repetition gate — surviving unknown words must be sighted
             ``_candidate_threshold`` times (default 3) before entering
             user_vocab. Known base-dict words, corpus-prior words, and
             words already in user_vocab skip the gate.

        Bigrams and trigrams are only formed between words that actually
        land in the vocabulary on this call, so a gated fragment never
        produces a "the xqz" context edge.

        Returns:
            List of words that were new to user_vocab (first time learned).
        """
        return self._learn_text(text, corpus=corpus, tail=())[0]

    def learn_next(
        self, text: str, tail: Sequence[Optional[str]] = ()
    ) -> Tuple[List[str], Tuple[Optional[str], ...]]:
        """Learn ``text`` as the next words of a sentence being streamed.

        ``tail`` is what this method returned last time (or
        :meth:`context_entries` for words that joined without being learned):
        the last one or two entries of the sentence so far, each the word
        if that occurrence was accepted when it was processed and ``None``
        if not.  Counts and links come out exactly as one ``learn`` of the
        whole sentence would give, because eligibility belongs to the
        occurrence: the first two sightings of an unknown word were
        gated when they happened, and re-reading them as known after the
        third promoted the word would link a repetition ``learn`` never
        accepted.  Returns ``(new words of text, new tail)``.
        """
        new_words, learned = self._learn_text(text, corpus=False, tail=tuple(tail))
        return new_words, (tuple(tail) + tuple(learned))[-2:]

    def context_entries(self, text: str) -> Tuple[Optional[str], ...]:
        """Tail entries for words that join a sentence without being learned.

        A tapped pill or dictated text: each word of ``text`` as it may act
        as a predecessor now (plausible and known), else ``None``.  Counts
        nothing.  Judged once, as the words join; unlike a typed word's
        entry this is the only moment they are classified.
        """
        return tuple(self._known_for_context(w) for w in self._tokenize(text))

    def _learn_text(
        self, text: str, *, corpus: bool, tail: Sequence[Optional[str]]
    ) -> Tuple[List[str], List[Optional[str]]]:
        words = self._tokenize(text)
        if not words:
            return [], []

        new_words: List[str] = []
        # Parallel to `words`; entry is the word iff it was accepted into
        # the vocabulary on this call, else None.  Drives bigram/trigram
        # updates so filtered/gated words don't seed context edges.
        learned: List[Optional[str]] = []

        for word in words:
            if not self._is_plausible_word(word):
                learned.append(None)
                continue

            if (
                word in self._base_unigrams
                or word in self.user_vocab
                or word in self._corpus_unigrams
            ):
                # Known word — learn immediately, bypass the gate.
                was_new = word not in self.user_vocab
                self.unigrams[word] += 1
                self.user_vocab[word] += 1
                self._user_total += 1
                self.total_words += 1
                if was_new:
                    new_words.append(word)
                learned.append(word)
                continue

            # Unknown but plausible — accumulate sightings in the
            # candidate pool and only promote once the threshold is hit.
            self._candidate_counts[word] += 1
            self._candidate_last_seen[word] = time.time()
            if self._candidate_counts[word] >= self._candidate_threshold:
                count = self._candidate_counts.pop(word)
                self._candidate_last_seen.pop(word, None)
                self.unigrams[word] += count
                self.user_vocab[word] += count
                self._user_total += count
                self.total_words += count
                new_words.append(word)
                learned.append(word)
            else:
                learned.append(None)

        lead = list(tail)[-2:]
        self._link_context(lead + learned, base=corpus, first=len(lead))

        # Periodic recency decay so old words don't dominate
        self._learn_count += 1
        if self._learn_count >= self._decay_interval:
            self._apply_decay()
            self._learn_count = 0

        return new_words, learned

    def _known_for_context(self, word: str) -> Optional[str]:
        """``word`` if it may act as a predecessor, else None (never counted)."""
        if not self._is_plausible_word(word):
            return None
        known = word in self._base_unigrams or word in self.user_vocab
        return word if known or word in self._corpus_unigrams else None

    def _link_context(self, learned: List[Optional[str]], *, base: bool, first: int = 0) -> None:
        """Record the bigram / trigram pairs of one accepted word sequence.

        ``learned`` is parallel to the tokenised text; a ``None`` marks a
        word that did not make it into the vocabulary, and no pair is
        formed across one, so a gated fragment never seeds a context edge.
        Base pairs go straight into the merged tables; user pairs go
        through ``_bump_user_context`` so the user's share is tracked.
        Only pairs whose last word sits at index ``first`` or later are
        made: the words before it are context for a call that counts the
        rest.
        """
        for i in range(max(1, first), len(learned)):
            prev_word, curr_word = learned[i - 1], learned[i]
            if prev_word and curr_word:
                if base:
                    self.bigrams[prev_word][curr_word] += 1
                else:
                    self._bump_user_context(self._user_bigrams, self.bigrams, prev_word, curr_word)
        for i in range(max(2, first), len(learned)):
            w2, w1, curr = learned[i - 2], learned[i - 1], learned[i]
            if w2 and w1 and curr:
                key = f"{w2} {w1}"
                if base:
                    self.trigrams[key][curr] += 1
                else:
                    self._bump_user_context(self._user_trigrams, self.trigrams, key, curr)

    def learn_corpus_context(self, text: str) -> None:
        """Add a corpus's bigram / trigram pairs to the base share only.

        The unigram side is deliberately left alone.  ``reload_from_disk``
        uses this after a Data Backup import: the file it re-reads holds
        only the user's half of the context tables, so the shipped seeds
        and corpus have to be re-applied, and re-learning the corpus in
        full would add one more copy of its words to the unigram counts.

        Which words may form a pair is decided exactly as :meth:`learn`
        decides it for the same text: a known word always, an unknown one
        only from its third sighting (the candidate pool, read here but
        not written).  Without that gate a reload linked context for
        every rare corpus word that a launch withholds, so the base share
        differed between a fresh start and a post-import reload.
        """
        # The sighting gate is local to this text.  It neither reads nor
        # writes the user's candidate pool: the launch path and the reload
        # path both come through here since the corpus prior split, so
        # they agree by construction, and a rare corpus word gets in on
        # the corpus's own evidence or not at all.
        sightings: Dict[str, int] = defaultdict(int)
        learned: List[Optional[str]] = []
        for word in self._tokenize(text):
            if not self._is_plausible_word(word):
                learned.append(None)
            elif word in self._base_unigrams or word in self.user_vocab:
                learned.append(word)
            else:
                sightings[word] += 1
                learned.append(word if sightings[word] >= self._candidate_threshold else None)
        self._link_context(learned, base=True)

    def load_corpus_prior(self, text: str) -> None:
        """Rebuild the in-memory unigram prior from shipped corpus text.

        This follows the same plausibility and local three-sighting gate as
        :meth:`learn`, but never touches user counts, candidate state, or the
        decay clock. Context rows are loaded separately by the HybridPredictor.

        Nothing here writes ``unigrams``.  A first version installed the
        accepted words there so that membership tests would find them, and
        since ``save()`` persists that table, a corpus-only word survived
        the corpus that shipped it: dropped from the next release's file, it
        stayed in the saved model, kept passing the hybrid's validity check
        and was rebuilt into the fuzzy dictionary on every launch.  The
        readers consult :meth:`in_vocabulary` instead, and a launch whose
        corpus no longer carries a word is the last time that word is seen.
        """
        self._corpus_unigrams.clear()
        self._corpus_total = 0
        sightings: Dict[str, int] = defaultdict(int)
        for word in self._tokenize(text):
            if not self._is_plausible_word(word):
                continue
            if word in self._base_unigrams or word in self.user_vocab:
                self._corpus_unigrams[word] += 1
                self._corpus_total += 1
                continue
            sightings[word] += 1
            if sightings[word] < self._candidate_threshold:
                continue
            if sightings[word] == self._candidate_threshold:
                self._corpus_unigrams[word] += self._candidate_threshold
                self._corpus_total += self._candidate_threshold
            else:
                self._corpus_unigrams[word] += 1
                self._corpus_total += 1

    @staticmethod
    def _ri(value: float) -> int:
        """Round half up; ``round()`` rounds half to even."""
        return int(value + 0.5)

    def _bump_user_context(
        self,
        user_table: Dict[str, Dict[str, float]],
        merged_table: Dict[str, Dict[str, int]],
        prefix: str,
        word: str,
        delta: float = 1.0,
    ) -> None:
        """Add ``delta`` to a user context count, keeping the merged view in step."""
        old = user_table[prefix].get(word, 0.0)
        new = old + delta
        user_table[prefix][word] = new
        merged_table[prefix][word] += self._ri(new) - self._ri(old)

    def _decay_user_context(
        self,
        user_table: Dict[str, Dict[str, float]],
        merged_table: Dict[str, Dict[str, int]],
        factor: float,
    ) -> None:
        """Scale the user's share of a context table down, dropping the dust.

        The merged view loses exactly what the user's share loses, so the
        base share underneath is untouched: a curated pair keeps its seed
        count however long the session runs.
        """
        for prefix in list(user_table):
            row = user_table[prefix]
            merged_row = merged_table.get(prefix)
            for word in list(row):
                old = row[word]
                new = old * factor
                if new < self._USER_CONTEXT_MIN:
                    del row[word]
                    new = 0.0
                else:
                    row[word] = new
                if merged_row is not None:
                    merged_row[word] -= self._ri(old) - self._ri(new)
                    if merged_row[word] <= 0:
                        del merged_row[word]
            if not row:
                del user_table[prefix]
            if merged_row is not None and not merged_row:
                del merged_table[prefix]

    def _context_probs(
        self,
        merged_ctx: Optional[Dict[str, int]],
        user_ctx: Optional[Dict[str, float]],
    ) -> Dict[str, float]:
        """P(w | prefix), blending the base and user shares of one prefix row.

        With no user evidence this is the merged row normalised, exactly
        the pre-split computation.  Otherwise the user's distribution is
        trusted with weight ``U / (U + prior)``; see the constants above
        for why the prior scales with the base evidence.  When the prefix
        has no base evidence at all the remaining ``1 - w`` mass goes
        nowhere, which is the point: it falls through to the lower-order
        terms of the interpolation rather than crowning a single sighting.
        """
        user_evidence = sum(user_ctx.values()) if user_ctx else 0.0
        if user_evidence <= 0.0 or user_ctx is None:
            if not merged_ctx:
                return {}
            total = sum(merged_ctx.values())
            if total <= 0:
                return {}
            return {word: count / total for word, count in merged_ctx.items()}
        # The merged row may already be gone while the user row is not:
        # decay drops a merged count the moment it rounds to zero, but
        # the user's float share lives on down to _USER_CONTEXT_MIN, and
        # for a prefix with no base evidence that leaves nothing merged
        # for most of the pair's remaining lifetime.  The user row alone
        # still scores it at U / (U + prior), as the docstring promises.
        merged_ctx = merged_ctx or {}
        base_counts: Dict[str, int] = {}
        base_total = 0
        for word, count in merged_ctx.items():
            base = count - self._ri(user_ctx.get(word, 0.0))
            if base > 0:
                base_counts[word] = base
                base_total += base
        prior = self._CONTEXT_PRIOR_FLOOR + self._CONTEXT_BASE_TRUST * base_total
        w_user = user_evidence / (user_evidence + prior)
        probs: Dict[str, float] = {}
        for word in set(merged_ctx) | set(user_ctx):
            p = w_user * (user_ctx.get(word, 0.0) / user_evidence)
            if base_total > 0:
                p += (1.0 - w_user) * (base_counts.get(word, 0) / base_total)
            if p > 0.0:
                probs[word] = p
        return probs

    def _learn_base(self, text: str) -> None:
        """Learn from a base corpus / built-in dictionary.

        Unlike :meth:`learn`, counts go into ``_base_unigrams`` (not
        ``user_vocab``), so loading the shipped dictionary does not mask
        the user's genuine typing signal.  Bigrams and trigrams go to the
        base share of the context tables for the same reason.
        """
        words = self._tokenize(text)
        if not words:
            return

        for word in words:
            self._base_unigrams[word] += 1
            self.unigrams[word] += 1
            self._base_total += 1
            self.total_words += 1

        for i in range(1, len(words)):
            self.bigrams[words[i - 1]][words[i]] += 1
        for i in range(2, len(words)):
            key = f"{words[i - 2]} {words[i - 1]}"
            self.trigrams[key][words[i]] += 1

    def _apply_decay(self) -> None:
        """Scale down user-learned frequencies so recent words outweigh old ones."""
        factor = self._decay_factor
        min_freq = 1

        # Decay user vocab boost
        to_remove = []
        new_total = 0
        for word in self.user_vocab:
            self.user_vocab[word] = int(self.user_vocab[word] * factor)
            if self.user_vocab[word] < min_freq:
                to_remove.append(word)
            else:
                new_total += self.user_vocab[word]
        for word in to_remove:
            del self.user_vocab[word]
        self._user_total = new_total

        # Decay the user's share of both context tables.  This used to
        # scale every bigram in the merged table, seeds included, floored
        # at 1: on a fresh model the curated corpus was flat within about
        # 2,500 learns, and on a matured one the seeds instead inflated,
        # because every launch re-added them on top of the decayed file.
        # Trigrams were never decayed at all, so a user trigram typed once
        # sat at 1 against seeds that grew by 50 per launch.
        self._decay_user_context(self._user_bigrams, self.bigrams, factor)
        self._decay_user_context(self._user_trigrams, self.trigrams, factor)

        # Time-based sweep: drop candidates not seen within the max-age
        # window before applying the multiplicative decay. An accidental
        # pill click on a typo shouldn't sit in the pool indefinitely
        # just because the user types fast enough to keep the
        # learn-call decay sparse.
        self._sweep_stale_candidates()

        # Multiplicative decay: a word seen once long ago shouldn't
        # slowly accumulate toward promotion across sessions even if
        # within the time window.
        for word in list(self._candidate_counts):
            decayed = int(self._candidate_counts[word] * factor)
            if decayed < 1:
                del self._candidate_counts[word]
                self._candidate_last_seen.pop(word, None)
            else:
                self._candidate_counts[word] = decayed

        _logger.debug("Applied recency decay (factor=%.2f)", factor)

    def _sweep_stale_candidates(self) -> None:
        """Drop candidate entries older than ``_candidate_max_age_seconds``.

        Called from :meth:`_apply_decay`. Entries lacking a timestamp
        (e.g. loaded from a pre-timestamp save file) are stamped with
        the current time on first sweep so they get the full age
        window from that point rather than being instantly expired.
        """
        now = time.time()
        cutoff = now - self._candidate_max_age_seconds
        for word in list(self._candidate_counts):
            last = self._candidate_last_seen.get(word)
            if last is None:
                # Backfill: stamp now and re-check next sweep.
                self._candidate_last_seen[word] = now
                continue
            if last < cutoff:
                del self._candidate_counts[word]
                self._candidate_last_seen.pop(word, None)

    def blacklist_word(self, word: str) -> None:
        """Permanently suppress a word from predictions."""
        self.blacklist.add(word.lower())
        self._blacklist_type_count.pop(word.lower(), None)
        _logger.info("Blacklisted a word (len=%d)", len(word))

    def unblacklist_word(self, word: str) -> None:
        """Re-enable a previously blacklisted word."""
        self.blacklist.discard(word.lower())
        self._blacklist_type_count.pop(word.lower(), None)
        _logger.info("Unblacklisted a word (len=%d)", len(word))

    def mark_bad(self, word: str) -> None:
        """Downweight a word in future predictions."""
        self.dispreference[word.lower()] += 1
        _logger.info(
            "Marked a word bad (len=%d, weight now %d)",
            len(word),
            self.dispreference[word.lower()],
        )

    def remove_dispreference(self, word: str) -> None:
        """Remove dispreference penalty from a word."""
        word_lower = word.lower()
        if word_lower in self.dispreference:
            del self.dispreference[word_lower]
            _logger.info("Removed a dispreference (len=%d)", len(word))

    def mark_good(self, word: str) -> None:
        """Boost a word and record the boost so it can be undone.

        Bumps ``unigrams`` / ``user_vocab`` by +5 (same magnitude as
        :meth:`learn_word` and the prediction-click reinforcement) and
        increments ``preferred[word]`` so the dashboard can surface
        the word and :meth:`unprefer` can roll the boost back later.
        """
        word_lower = word.lower().strip()
        if not word_lower:
            return
        self.learn_word(word_lower)
        self.preferred[word_lower] += 5
        _logger.info(
            "Marked a word good (len=%d, boost now %d)",
            len(word),
            self.preferred[word_lower],
        )

    def unprefer(self, word: str) -> None:
        """Roll back an explicit user boost.

        Decrements ``unigrams`` / ``user_vocab`` / ``_user_total`` /
        ``total_words`` by the cumulative boost amount, then drops the
        ``preferred`` entry. Capped at the current counter values so a
        word that was also organically learned still keeps its
        organic count after the boost is removed.
        """
        word_lower = word.lower().strip()
        if not word_lower or word_lower not in self.preferred:
            return
        amount = self.preferred[word_lower]
        rollback = min(amount, self.user_vocab.get(word_lower, 0))
        if rollback > 0:
            self.user_vocab[word_lower] -= rollback
            self._user_total = max(0, self._user_total - rollback)
            self.unigrams[word_lower] = max(0, self.unigrams.get(word_lower, 0) - rollback)
            self.total_words = max(0, self.total_words - rollback)
            if self.user_vocab[word_lower] <= 0:
                del self.user_vocab[word_lower]
            if self.unigrams.get(word_lower, 0) <= 0:
                self.unigrams.pop(word_lower, None)
        del self.preferred[word_lower]
        _logger.info("Unpreferred a word (len=%d, rolled back %d)", len(word), rollback)

    def get_preference(self, word: str) -> int:
        """Get the explicit boost count for a word (0 if not boosted)."""
        return self.preferred.get(word.lower(), 0)

    def is_suppressed(self, word: str) -> bool:
        """Check if a word is blacklisted."""
        return word.lower() in self.blacklist

    def get_dispreference(self, word: str) -> int:
        """Get the dispreference weight for a word."""
        return self.dispreference.get(word.lower(), 0)

    def record_typed_word(self, word: str) -> Optional[str]:
        """Track typed words for auto-rehabilitation of blacklisted words.

        If a blacklisted word is manually typed enough times, it is
        automatically restored to predictions.

        Returns the word if rehabilitated, None otherwise.
        """
        word_lower = word.lower()
        if word_lower in self.blacklist:
            self._blacklist_type_count[word_lower] += 1
            if self._blacklist_type_count[word_lower] >= self._rehabilitate_threshold:
                self.unblacklist_word(word_lower)
                _logger.info(
                    "Auto-rehabilitated a word (len=%d, typed %d times)",
                    len(word_lower),
                    self._rehabilitate_threshold,
                )
                return word_lower
        return None

    def learn_word(self, word: str) -> None:
        """Learn a single word (boost its frequency).

        Bypasses the candidate gate — used for explicit user actions
        (right-click → Show more, vocab pack import) where the user has
        deliberately signalled "boost this word." For implicit signals
        like a prediction pill click, route through
        :meth:`learn_from_pill_click` instead so an accidental click on a
        brand-new word doesn't permanently inflate the model.
        """
        word = word.lower().strip()
        if word:
            self.unigrams[word] += 5
            self.user_vocab[word] += 5
            self._user_total += 5
            self.total_words += 5
            # The word is in user_vocab now, so a sighting record for it is
            # stale: every later learn() takes the known-word branch and
            # never reaches the pop, and the entry would otherwise be
            # persisted under candidate_counts until decay retired it.
            self._candidate_counts.pop(word, None)
            self._candidate_last_seen.pop(word, None)

    # Per-click weight when promoting a candidate through the pill-click
    # path. Matches the +5 that :meth:`learn_word` applies for known
    # words, so a word that promotes at the threshold lands with
    # threshold * 5 weight rather than a single sighting.
    _PILL_CLICK_WEIGHT: int = 5

    def learn_from_pill_click(self, word: str) -> None:
        """Reinforce a word the user selected from the prediction bar.

        Known words (base dict, corpus prior, or already in user_vocab) get the same
        +5 boost :meth:`learn_word` applies. Unknown words route through
        the candidate gate: each click is one sighting, recorded in
        ``_candidate_counts`` / ``_candidate_last_seen``; promotion
        only happens after ``_candidate_threshold`` clicks. Without
        this gate a single click on a fuzzy- or PPM-generated pill
        would inject a never-typed word into ``user_vocab`` permanently
        with weight 5.
        """
        word = word.lower().strip()
        if not word:
            return
        if word in self._base_unigrams or word in self.user_vocab or word in self._corpus_unigrams:
            # Known word — reinforce immediately, no gate.
            self.unigrams[word] += self._PILL_CLICK_WEIGHT
            self.user_vocab[word] += self._PILL_CLICK_WEIGHT
            self._user_total += self._PILL_CLICK_WEIGHT
            self.total_words += self._PILL_CLICK_WEIGHT
            return
        # Plausibility filter: a brand-new word coming via a pill click
        # already cleared a higher bar than free-typing (an engine
        # generated it from the user's prefix), but the same shape
        # filter learn() uses still applies for defence in depth.
        if not self._is_plausible_word(word):
            return
        self._candidate_counts[word] += 1
        self._candidate_last_seen[word] = time.time()
        if self._candidate_counts[word] >= self._candidate_threshold:
            count = self._candidate_counts.pop(word)
            self._candidate_last_seen.pop(word, None)
            weight = count * self._PILL_CLICK_WEIGHT
            self.unigrams[word] += weight
            self.user_vocab[word] += weight
            self._user_total += weight
            self.total_words += weight

    def reinforce_context(self, context: str, selected_word: str) -> None:
        """Add +1 to the trailing edges into ``selected_word``.

        Strengthens the (prev_word, selected_word) bigram and the
        (prev2, prev1, selected_word) trigram, where prev1/prev2 are the
        last 1/2 tokens of ``context``. Earlier bigrams in the context
        are deliberately NOT touched — they were already counted when
        the user typed those words, and re-incrementing them on every
        prediction click would inflate them in proportion to how many
        predictions the user picks per sentence.

        Used by :meth:`HybridPredictor.learn_from_selection` so picking a
        prediction strengthens the context→word edge that was just
        validated, without polluting the rest of the running buffer.
        """
        if not selected_word:
            return
        sel = selected_word.lower().strip()
        if not sel:
            return
        prev_tokens = self._tokenize(context)
        if not prev_tokens:
            return
        prev_word = prev_tokens[-1]
        self._bump_user_context(self._user_bigrams, self.bigrams, prev_word, sel)
        if len(prev_tokens) >= 2:
            prev2 = prev_tokens[-2]
            self._bump_user_context(self._user_trigrams, self.trigrams, f"{prev2} {prev_word}", sel)

    def unlearn_word(self, word: str) -> bool:
        """Reverse one sighting of a word — backspace-as-negative-signal.

        When the user backspaces past a space and starts editing a word
        whose ``learn()`` call already fired, retract that sighting so a
        typo typed once and immediately corrected doesn't accumulate
        toward the candidate-gate threshold.

        Decrement priority:
          - ``_candidate_counts[word]`` if present (most common — typo
            never made it into ``user_vocab`` yet);
          - else ``user_vocab[word]`` together with ``unigrams[word]``,
            ``_user_total`` and ``total_words``, if the word was already
            promoted.

        Bigrams/trigrams are intentionally left alone. One backspace
        shouldn't crater multi-word context history, and the magnitude
        of context pollution from a single retracted sighting is small
        compared to the user_vocab pollution this guard prevents.

        Returns True if anything was decremented, False if the word was
        unknown to the user-side tables (e.g. base-dict word with no
        user-typed signal yet).
        """
        word = word.lower().strip()
        if not word:
            return False
        if word in self._candidate_counts:
            self._candidate_counts[word] -= 1
            if self._candidate_counts[word] <= 0:
                del self._candidate_counts[word]
            return True
        if word in self.user_vocab:
            self.user_vocab[word] -= 1
            self._user_total = max(0, self._user_total - 1)
            self.unigrams[word] = max(0, self.unigrams.get(word, 0) - 1)
            self.total_words = max(0, self.total_words - 1)
            if self.user_vocab[word] <= 0:
                del self.user_vocab[word]
            if self.unigrams.get(word, 0) <= 0:
                self.unigrams.pop(word, None)
            return True
        return False

    def save(self, path: Path, *, only_if_changed: bool = False) -> bool:
        """Save model to JSON file.  Returns whether it was written.

        *only_if_changed* skips the write when nothing was learned since
        the last save, so a periodic save costs an idle disk nothing.
        """
        text = self._serialize()
        digest = self._digest(text)
        if only_if_changed and digest == self._saved_digest:
            return False
        atomic_write_text(path, text)
        self._saved_digest = digest
        _logger.info("Model saved to %s", path)
        return True

    def mark_saved(self) -> None:
        """Treat the current state as saved, so only later learning is written."""
        self._saved_digest = self._digest(self._serialize())

    @staticmethod
    def _digest(text: str) -> bytes:
        return hashlib.blake2b(text.encode("ascii")).digest()

    def _serialize(self) -> str:
        data = {
            "unigrams": dict(self.unigrams),
            # Only the user's half of the context tables is written.  The
            # base half is re-read from the data files on every launch,
            # and persisting the merged view is what made the seeds grow
            # by 50 per launch (a live model was found at 1,037 for a
            # pair shipped at 50, and 3,848 for a trigram shipped at 53).
            "user_bigrams": self._user_context_to_json(self._user_bigrams),
            "user_trigrams": self._user_context_to_json(self._user_trigrams),
            "user_vocab": dict(self.user_vocab),
            "total_words": self.total_words,
            "blacklist": sorted(self.blacklist),
            "dispreference": dict(self.dispreference),
            "preferred": dict(self.preferred),
            "blacklist_type_count": dict(self._blacklist_type_count),
            "capitalization": dict(self.capitalization),
            # Which of those the user taught, so the acronym exemption
            # survives a restart without the shipped proper nouns
            # inheriting it.  See is_taught_acronym.
            "taught_capitalization": sorted(self.taught_capitalization),
            "tokens": self.tokens.to_dict(),
            "pointer": self.pointer.to_dict(),
            "candidate_counts": dict(self._candidate_counts),
            "candidate_last_seen": dict(self._candidate_last_seen),
        }
        # A NaN is refused here for the reason atomic_write_json refuses it.
        return json.dumps(data, allow_nan=False)

    # Defensive bounds on saved-model shape.  A legitimate model grown
    # through normal typing stays well under these limits; values beyond
    # them suggest a corrupt or crafted file and are refused rather than
    # risking OOM at startup.
    _MAX_MODEL_FILE_BYTES = 50 * 1024 * 1024  # 50 MB on disk
    _MAX_UNIGRAMS = 500_000
    _MAX_BIGRAMS_PREFIXES = 500_000
    _MAX_CAPITALIZATIONS = 100_000

    @staticmethod
    def _user_context_to_json(table: Dict[str, Dict[str, float]]) -> Dict[str, Dict[str, float]]:
        return {
            prefix: {word: round(count, 3) for word, count in row.items() if count > 0}
            for prefix, row in table.items()
            if row
        }

    def _adopt_user_context(
        self, raw: object
    ) -> Tuple[Dict[str, Dict[str, float]], Dict[str, Dict[str, int]], bool]:
        """Build (user, merged) context tables from a persisted mapping.

        The third value says whether anything malformed was skipped.

        Accepts both the current ``user_*`` form and a legacy merged
        table, which is adopted wholesale as user history: its counts
        cannot be separated after the fact, treating them as the user's
        keeps every ranking exactly as it was, and recency decay retires
        the inherited seed mass over the following weeks while the base
        share underneath is re-seeded cleanly from the data files.
        Malformed entries are skipped one at a time rather than failing
        the file, the same rule the token store applies.
        """
        user: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
        merged: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
        if not isinstance(raw, dict):
            return user, merged, True
        lost = False
        for prefix, row in raw.items():
            if not isinstance(prefix, str) or not isinstance(row, dict):
                lost = True
                continue
            for word, value in row.items():
                if not isinstance(word, str) or isinstance(value, bool):
                    lost = True
                    continue
                try:
                    count = float(value)
                except (TypeError, ValueError, OverflowError):
                    lost = True
                    continue
                if not math.isfinite(count) or count < 0.0:
                    lost = True
                    continue
                if count == 0.0:  # a count decayed away, as we write it
                    continue
                user[prefix][word] = count
                rounded = self._ri(count)
                if rounded > 0:
                    merged[prefix][word] = rounded
        return user, merged, lost

    @staticmethod
    def _clean_counts(raw: object, table_name: str) -> Dict[str, int]:
        """Keep only string-keyed, non-negative, finite counts.

        A Data Backup archive is a file the user picked off disk, not
        something this process wrote, so ``ngram_model.json`` inside it
        is untrusted input despite living in the config directory. The
        load used to validate only a table's *keys* (``_is_plausible_word``
        strips fragment-shaped ones) and stored whatever value sat next
        to them, so a crafted ``{"hello": "boom"}`` loaded without
        complaint and then blew up the first arithmetic that touched it
        -- the corpus-prior loader, ``predict()``'s slicing, ``learn()``'s
        ``self.unigrams[word] += 1`` -- on the very next keystroke, well
        after the app looked like it had started cleanly. Bad entries are
        dropped one at a time, the same rule the token store and the
        pointer model already apply to their own persisted tables, rather
        than failing the whole file over one poisoned key. Only the
        number dropped is ever logged; the words themselves are typed
        content and must not reach the log at WARNING or above.
        """
        cleaned: Dict[str, int] = {}
        if not isinstance(raw, dict):
            return cleaned
        dropped = 0
        for key, value in raw.items():
            if (
                not isinstance(key, str)
                or isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
            ):
                dropped += 1
                continue
            cleaned[key] = int(value)
        if dropped:
            _logger.warning("Model file dropped %d invalid count(s) from %s.", dropped, table_name)
        return cleaned

    # An antivirus scan or a backup tool can hold the file for a moment.
    # Load runs on the engine's build thread, so waiting costs no typing.
    _READ_ATTEMPTS = 5
    _READ_RETRY_S = 0.2

    @classmethod
    def _read_model_file(cls, path: Path) -> bytes:
        for _ in range(cls._READ_ATTEMPTS - 1):
            try:
                return path.read_bytes()
            except PermissionError:
                time.sleep(cls._READ_RETRY_S)
        return path.read_bytes()

    def load(self, path: Path) -> None:
        """Load model from JSON file."""
        try:
            file_size = path.stat().st_size
            if file_size > self._MAX_MODEL_FILE_BYTES:
                _logger.warning(
                    "Model file %s too large (%d bytes > %d cap); skipping load.",
                    path,
                    file_size,
                    self._MAX_MODEL_FILE_BYTES,
                )
                load_failed(path)
                return

            data = json.loads(self._read_model_file(path))
            # Set wherever something the user's file held is thrown away
            # because it is unusable. Deliberate clean-up does not set it.
            lost = False

            unigrams_raw = data.get("unigrams", {})
            if not isinstance(unigrams_raw, dict):
                unigrams_raw = {}
                lost = True
            if len(unigrams_raw) > self._MAX_UNIGRAMS:
                _logger.warning(
                    "Model file %s has %d unigrams (> %d); skipping load.",
                    path,
                    len(unigrams_raw),
                    self._MAX_UNIGRAMS,
                )
                load_failed(path)
                return
            legacy_context = "user_bigrams" not in data and "bigrams" in data
            bigrams = data.get("user_bigrams", data.get("bigrams", {}))
            trigrams = data.get("user_trigrams", data.get("trigrams", {}))
            for label, table in (("bigram", bigrams), ("trigram", trigrams)):
                # A table of the wrong shape has no length to check; adoption
                # below drops it and reports the load as partial.
                if isinstance(table, dict) and len(table) > self._MAX_BIGRAMS_PREFIXES:
                    _logger.warning(
                        "Model file %s has %d %s prefixes (> %d); skipping load.",
                        path,
                        len(table),
                        label,
                        self._MAX_BIGRAMS_PREFIXES,
                    )
                    load_failed(path)
                    return
            caps = data.get("capitalization", {})
            # The merge below now happens early enough that a malformed
            # field would take the whole load down with it rather than
            # just the tail, so normalise it here the way every sibling
            # loader does: a bad value costs its own key, not the file.
            if not isinstance(caps, dict):
                caps = {}
                lost = True
            if len(caps) > self._MAX_CAPITALIZATIONS:
                _logger.warning(
                    "Model file %s has %d capitalizations (> %d); skipping load.",
                    path,
                    len(caps),
                    self._MAX_CAPITALIZATIONS,
                )
                load_failed(path)
                return
            # Each entry is a word and the form it is shown in, both
            # strings. A plausible key (``i``) survives the fragment strip
            # below whatever its value is, so a NaN there used to reach
            # save(), which refuses non-finite floats.
            usable = {
                k: v
                for k, v in caps.items()
                if isinstance(k, str) and k and isinstance(v, str) and v
            }
            lost = lost or len(usable) < len(caps)
            caps = usable

            # Merge saved capitalization with built-in proper nouns
            # (user overrides win).  This has to happen *before* the
            # strip below, not after it: the strip asks
            # _is_plausible_word, whose one exemption is a taught
            # multi-capital form, so merging afterwards would delete
            # every learned acronym on the way back in and the model
            # could never hold one across a restart.
            self.capitalization.update(caps)

            # Provenance for the above.  A file written before this
            # key existed gets an empty set rather than having its
            # `capitalization` adopted wholesale: that dict is saved
            # with the shipped proper nouns already merged into it,
            # so adopting it would mark all ~8,000 of them as taught
            # and hand every one the acronym exemption.  Failing
            # closed costs an upgrading user a re-teach; failing open
            # reinstates the proper-noun tier wholesale.
            taught = data.get("taught_capitalization", [])
            lost = lost or (
                not isinstance(taught, list)
                or len(taught) > self._MAX_CAPITALIZATIONS
                or not all(isinstance(w, str) and w for w in taught)
            )
            if isinstance(taught, list):
                self.taught_capitalization.update(
                    w.lower()
                    for w in taught[: self._MAX_CAPITALIZATIONS]
                    if isinstance(w, str) and w
                )

            # Strip fragments from older saved models. The dictionary
            # loaders apply this filter at startup so fresh installs
            # are clean, but a long-running user's model.json was
            # saved before the filter existed and still contains every
            # letter of the alphabet plus ~370 two-letter abbreviations
            # at high frequencies. Drop them on load and the next save
            # writes the cleaned model back.
            #
            # Key plausibility and value safety are independent checks
            # (a fragment-shaped key and a poisoned count are different
            # kinds of bad), so both run: _clean_counts first, so a
            # non-numeric value never reaches _is_plausible_word's
            # caller with the expectation that it is one.
            unigrams = self._clean_counts(unigrams_raw, "unigrams")
            lost = lost or len(unigrams) < len(unigrams_raw)
            unigrams = {w: c for w, c in unigrams.items() if self._is_plausible_word(w)}
            # The count tables, cleaned one bad entry at a time.
            counts: Dict[str, Dict[str, int]] = {}
            for name in (
                "user_vocab",
                "dispreference",
                "preferred",
                "blacklist_type_count",
                "candidate_counts",
            ):
                raw = data.get(name, {})
                counts[name] = self._clean_counts(raw, name)
                lost = lost or not isinstance(raw, dict) or len(counts[name]) < len(raw)
            user_vocab_clean = counts["user_vocab"]
            user_vocab_clean = {
                w: c for w, c in user_vocab_clean.items() if self._is_plausible_word(w)
            }
            # The merged table is persisted, so a model saved before a
            # word was dropped from the shipped lists would carry its old
            # base count forward forever (the corpus-prior bug, again).
            # Only the base share goes: a word the user typed themselves
            # is theirs to keep.
            slurs = self._load_slurs()
            if slurs:
                unigrams = {
                    w: c for w, c in unigrams.items() if w not in slurs or w in user_vocab_clean
                }

            self.unigrams = defaultdict(int, unigrams)
            self._user_bigrams, self.bigrams, bigrams_lost = self._adopt_user_context(bigrams)
            self._user_trigrams, self.trigrams, trigrams_lost = self._adopt_user_context(trigrams)
            lost = lost or bigrams_lost or trigrams_lost
            if legacy_context:
                _logger.info(
                    "Adopted a pre-split context table (%d bigram, %d trigram prefixes) "
                    "as user history; base seeds are re-applied from the data files.",
                    len(self.bigrams),
                    len(self.trigrams),
                )
            # Rebuild the incremental running total BEFORE publishing
            # either field.  A non-numeric count in a crafted or corrupt
            # file makes sum() raise, and assigning user_vocab first left
            # it holding the poisoned data while _user_total kept its
            # stale value -- durably breaking the
            # `_user_total == sum(user_vocab.values())` invariant for the
            # rest of the session, since nothing recomputes it.  Computing
            # into a local makes the pair atomic against that raise.
            user_total = sum(user_vocab_clean.values())
            self.user_vocab = defaultdict(int, user_vocab_clean)
            self._user_total = user_total
            raw_total_words = data.get("total_words", 0)
            if (
                isinstance(raw_total_words, (int, float))
                and not isinstance(raw_total_words, bool)
                and math.isfinite(raw_total_words)
                and raw_total_words >= 0
            ):
                self.total_words = int(raw_total_words)
            else:
                # A poisoned scalar would otherwise blow up on the very
                # next `total_words += N` a keystroke or a corpus load
                # triggers. The unigram mass just cleaned above is the
                # best stand-in on hand: it keeps scoring off a real
                # number instead of quietly resetting to zero, which
                # would make every following prediction look like it is
                # scoring against an empty vocabulary.
                self.total_words = sum(unigrams.values())
                lost = True  # an absent total is 0 above, so this one was bad
            raw_blacklist = data.get("blacklist", [])
            if not isinstance(raw_blacklist, list):
                raw_blacklist = []
                lost = True
            self.blacklist = {w for w in raw_blacklist if isinstance(w, str)}
            lost = lost or not all(isinstance(w, str) for w in raw_blacklist)
            self.dispreference = defaultdict(int, counts["dispreference"])
            self.preferred = defaultdict(int, counts["preferred"])
            self._blacklist_type_count = defaultdict(int, counts["blacklist_type_count"])
            self._candidate_counts = defaultdict(int, counts["candidate_counts"])
            # Older saves don't have this key, in which case the sweep
            # backfills the field on first run rather than instantly
            # expiring legacy entries.
            raw_last_seen = data.get("candidate_last_seen", {})
            if not isinstance(raw_last_seen, dict):
                raw_last_seen = {}
                lost = True
            self._candidate_last_seen = {}
            for word, seen in raw_last_seen.items():
                # Infinity parses, and then cannot be written back.
                if (
                    isinstance(seen, bool)
                    or not isinstance(seen, (int, float))
                    or not math.isfinite(seen)
                ):
                    lost = True
                elif word in self._candidate_counts:
                    self._candidate_last_seen[word] = float(seen)
            # Absent from every model saved before the token store existed,
            # which from_dict reads as an empty store rather than an error.
            if not self.tokens.from_dict(data.get("tokens", {})):
                lost = True
            if not self.pointer.from_dict(data.get("pointer", {})):
                lost = True
            _logger.info(
                "Model loaded from %s (%d blacklisted, %d capitalizations)",
                path,
                len(self.blacklist),
                len(self.capitalization),
            )
            if lost:
                _logger.warning("Model file %s was only partly usable", path)
                load_failed(path)
            else:
                load_succeeded(path)
            self.loaded = True
        except Exception as e:
            load_failed(path, e)
            _logger.warning("Failed to load model from %s: %s", path, e)

    def load_corpus(self, text: str) -> None:
        """Load a large corpus for initial training."""
        _logger.info("Loading corpus (%d chars)...", len(text))
        self.learn(text, corpus=True)
        _logger.info("Corpus loaded. Total words: %d", self.total_words)

    def load_base_dictionary(self, dict_path: Optional[Path] = None) -> bool:
        """
        Load base dictionary file to bootstrap predictions.

        Args:
            dict_path: Path to dictionary file. If None, uses default location.

        Returns:
            True if loaded successfully
        """
        if dict_path is None:
            dict_path = self.profile.dictionary

        if not dict_path.exists():
            _logger.warning("Base dictionary not found: %s", dict_path)
            return False

        try:
            with open(dict_path, "r") as f:
                content = f.read()

            # Process each line — route through _learn_base so counts go
            # into _base_unigrams and do NOT inflate the user's personal
            # vocab (which would mask actual personal typing signal).
            #
            # Two line formats accepted:
            #   word                  → +1 to unigrams via _learn_base
            #   word count            → +count, set directly so high-freq
            #                            entries (contractions, etc.) can
            #                            compete with the Google 10K wordlist
            for line in content.split("\n"):
                line = line.strip()
                # Skip comments and empty lines
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    word = parts[0].lower()
                    count = int(parts[1])
                    self.unigrams[word] += count
                    self._base_unigrams[word] += count
                    self._base_total += count
                    self.total_words += count
                else:
                    self._learn_base(line)

            _logger.info("Base dictionary loaded: %d total words", self.total_words)
            return True
        except Exception as e:
            _logger.error("Failed to load base dictionary: %s", e)
            return False

    def load_common_bigrams(self, bigrams_path: Optional[Path] = None) -> bool:
        """
        Load common word pairs for better next-word prediction.

        Args:
            bigrams_path: Path to bigrams file. If None, uses default location.

        Returns:
            True if loaded successfully
        """
        if bigrams_path is None:
            bigrams_path = Path(__file__).parent.parent.parent / "data" / "common_bigrams.txt"

        if not bigrams_path.exists():
            _logger.debug("Common bigrams file not found: %s", bigrams_path)
            return False

        try:
            count = 0
            with open(bigrams_path, "r") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split()
                    if len(parts) >= 2:
                        word1, word2 = parts[0].lower(), parts[1].lower()
                        # High weight for curated bigrams
                        self.bigrams[word1][word2] += 50
                        count += 1

            _logger.info("Common bigrams loaded: %d pairs", count)
            return True
        except Exception as e:
            _logger.warning("Failed to load common bigrams: %s", e)
            return False

    def load_seed_ngrams(self, seeds_path: Optional[Path] = None) -> bool:
        """Load the generated base context seeds (``data/seed_bigrams.txt``).

        The curated ``common_bigrams.txt`` covers a few hundred prefixes; this
        file is derived from a public language model and covers most of the
        vocabulary.  Counts arrive already scaled to the curated weight (each
        context carries the same total mass a single curated pair does), so
        they are added to the base tables exactly as the curated loaders add
        theirs, and a context appearing in both simply accumulates.

        Format and provenance: ``docs/architecture/NGRAM_SEEDS.md``.  The
        generator is ``scripts/gen_seed_ngrams.py``.

        The ``\\backoff:`` section is deliberately skipped.  Nothing scores
        with backoff weights yet, and parsing them would cost load time for a
        table no caller reads.

        Sentence-start rows are kept under the :data:`SENTENCE_START` key,
        which ``_tokenize`` can never produce (it strips ``<`` and ``>``), so
        the row is unreachable unless :meth:`predict_with_scores` asks for it
        by name.  That keeps the data and the behaviour separable.
        """
        if seeds_path is None:
            seeds_path = Path(__file__).parent.parent.parent / "data" / "seed_bigrams.txt"

        if not seeds_path.exists():
            _logger.debug("Seed n-grams file not found: %s", seeds_path)
            return False

        try:
            count = 0
            order = 2
            in_seeds = False
            with open(seeds_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if line.startswith("\\"):
                        # Section marker: only the seed rows are consumed.
                        in_seeds = line == "\\seeds:"
                        continue
                    if not in_seeds:
                        if line.startswith("order="):
                            order = int(line.partition("=")[2] or 2)
                        continue
                    # A row is "<context words...> <continuation> <count>",
                    # so an order-N file has N + 1 fields.
                    parts = line.split()
                    if len(parts) != order + 1:
                        continue
                    try:
                        weight = int(parts[order])
                    except ValueError:
                        continue
                    if weight <= 0:
                        continue
                    context = " ".join(
                        p if p == SENTENCE_START else p.lower() for p in parts[: order - 1]
                    )
                    table = self.trigrams if order == 3 else self.bigrams
                    table[context][parts[order - 1].lower()] += weight
                    count += 1

            _logger.info("Seed %d-grams loaded: %d edges", order, count)
            return True
        except Exception as e:
            _logger.warning("Failed to load seed n-grams: %s", e)
            return False

    def load_common_trigrams(self, trigrams_path: Optional[Path] = None) -> bool:
        """
        Load common three-word sequences for better prediction.

        Args:
            trigrams_path: Path to trigrams file. If None, uses default location.

        Returns:
            True if loaded successfully
        """
        if trigrams_path is None:
            trigrams_path = Path(__file__).parent.parent.parent / "data" / "common_trigrams.txt"

        if not trigrams_path.exists():
            _logger.debug("Common trigrams file not found: %s", trigrams_path)
            return False

        try:
            count = 0
            with open(trigrams_path, "r") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split()
                    if len(parts) >= 3:
                        w1, w2, w3 = parts[0].lower(), parts[1].lower(), parts[2].lower()
                        key = f"{w1} {w2}"
                        # High weight for curated trigrams
                        self.trigrams[key][w3] += 50
                        # Also reinforce the bigrams within the trigram
                        self.bigrams[w1][w2] += 10
                        self.bigrams[w2][w3] += 10
                        count += 1

            _logger.info("Common trigrams loaded: %d sequences", count)
            return True
        except Exception as e:
            _logger.warning("Failed to load common trigrams: %s", e)
            return False

    def clear_user_data(self) -> None:
        """Clear all user-learned data and rebuild from base dictionaries."""
        # Wipe everything — unigrams, bigrams, trigrams all contain
        # user-learned entries that can't be separated in-place.
        self.user_vocab.clear()
        self.unigrams.clear()
        self.bigrams.clear()
        self.trigrams.clear()
        self._user_bigrams.clear()
        self._user_trigrams.clear()
        self._base_unigrams.clear()
        self._base_total = 0
        self._corpus_unigrams.clear()
        self._corpus_total = 0
        self._user_total = 0
        self.total_words = 0
        self.blacklist.clear()
        self.dispreference.clear()
        self.preferred.clear()
        self._blacklist_type_count.clear()
        self._candidate_counts.clear()
        self._candidate_last_seen.clear()
        self._learn_count = 0
        # Clear learned capitalization so user-typed forms don't persist
        self.capitalization.clear()
        self.taught_capitalization.clear()
        # Learned phone numbers / addresses / emails are user data too,
        # and "clear my learned data" has to mean all of it.
        self.tokens.clear()
        self.pointer.clear()

        # Rebuild base vocabulary from wordlists
        self._load_frequency_wordlist()
        self._load_extra_vocabulary()
        self._load_proper_nouns()
        _logger.info("User data cleared, base dictionary reloaded")

    def get_stats(self) -> dict:
        """Get prediction engine statistics."""
        return {
            "total_words": self.total_words,
            "unique_words": len(self.unigrams),
            "bigrams": sum(len(v) for v in self.bigrams.values()),
            "trigrams": sum(len(v) for v in self.trigrams.values()),
            "user_bigrams": sum(len(v) for v in self._user_bigrams.values()),
            "user_trigrams": sum(len(v) for v in self._user_trigrams.values()),
            "user_words": len(self.user_vocab),
        }
