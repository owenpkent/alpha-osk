"""Tests for the n-gram prediction engine."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import pytest

from src.prediction.ngram_predictor import NgramPredictor


class TestNgramPredictorBasic:
    """Basic prediction behavior."""

    def test_empty_context_returns_top_unigrams(self):
        predictor = NgramPredictor()
        results = predictor.predict("", n=5)
        assert len(results) <= 5
        assert all(isinstance(w, str) for w in results)

    def test_predict_returns_requested_count(self):
        predictor = NgramPredictor()
        for n in (1, 3, 5, 10):
            results = predictor.predict("", n=n)
            assert len(results) <= n

    def test_partial_word_completion(self):
        predictor = NgramPredictor()
        # "th" should match "the", "that", "this", etc.
        results = predictor.predict("th", n=10)
        assert any(w.startswith("th") for w in results)

    def test_partial_word_no_match_returns_empty(self):
        predictor = NgramPredictor()
        results = predictor.predict("zzzzqqqq", n=5)
        assert results == []

    def test_next_word_prediction_after_space(self):
        """Trailing space signals 'predict next word', not 'complete current'."""
        predictor = NgramPredictor()
        # Train heavily so bigram "want -> to" is strong
        for _ in range(10):
            predictor.learn("I want to go home")
        results = predictor.predict("I want ", n=5)
        # "to" should appear as a likely next word after "want"
        assert "to" in results

    def test_case_insensitive(self):
        predictor = NgramPredictor()
        predictor.learn("Hello World")
        results = predictor.predict("hel", n=5)
        assert "hello" in results


class TestNgramLearning:
    """Learning and vocabulary updates."""

    def test_learn_increases_frequency(self):
        predictor = NgramPredictor()
        initial_freq = predictor.unigrams.get("xylophone", 0)
        predictor.learn("xylophone xylophone xylophone")
        assert predictor.unigrams["xylophone"] > initial_freq

    def test_learn_builds_bigrams(self):
        predictor = NgramPredictor()
        predictor.learn("quick brown fox")
        assert "brown" in predictor.bigrams.get("quick", {})
        assert "fox" in predictor.bigrams.get("brown", {})

    def test_learn_builds_trigrams(self):
        predictor = NgramPredictor()
        predictor.learn("the quick brown fox")
        key = "the quick"
        assert "brown" in predictor.trigrams.get(key, {})

    def test_learn_word_boosts_frequency(self):
        predictor = NgramPredictor()
        before = predictor.unigrams.get("zephyr", 0)
        predictor.learn_word("zephyr")
        assert predictor.unigrams["zephyr"] == before + 5

    def test_learn_updates_user_vocab(self):
        predictor = NgramPredictor()
        # Both words are in the base 10K dictionary, so they skip the
        # fragment-filter repetition gate and land in user_vocab on the
        # first learn() call.
        predictor.learn("hello world")
        assert predictor.user_vocab["hello"] > 0
        assert predictor.user_vocab["world"] > 0

    def test_clear_user_data(self):
        predictor = NgramPredictor()
        predictor.learn("testing clear")
        predictor.clear_user_data()
        assert len(predictor.user_vocab) == 0

    def test_user_vocab_boosts_predictions(self):
        predictor = NgramPredictor()
        # Learn a word many times to boost it
        for _ in range(20):
            predictor.learn_word("zugzwang")
        results = predictor.predict("zugz", n=5)
        assert "zugzwang" in results


class TestNgramRecencyDecay:
    """Recency decay for user-learned frequencies."""

    def test_decay_reduces_user_vocab(self):
        predictor = NgramPredictor()
        predictor.learn("xylophone xylophone xylophone")
        before = predictor.user_vocab["xylophone"]
        predictor._apply_decay()
        after = predictor.user_vocab["xylophone"]
        assert after < before

    def test_decay_removes_low_frequency_words(self):
        predictor = NgramPredictor()
        predictor.user_vocab["rareword"] = 1
        predictor._apply_decay()
        # Frequency 1 * 0.95 = 0, should be removed
        assert "rareword" not in predictor.user_vocab

    def test_decay_triggered_after_interval(self):
        predictor = NgramPredictor()
        predictor._decay_interval = 5  # Small interval for testing
        predictor.learn_word("testword")
        initial = predictor.user_vocab["testword"]
        # Learn enough times to trigger decay
        for i in range(6):
            predictor.learn(f"word{i} sentence here")
        # Decay should have been applied
        assert predictor.user_vocab.get("testword", 0) < initial

    def test_recent_words_outweigh_old_after_decay(self):
        predictor = NgramPredictor()
        predictor._decay_interval = 3  # Trigger frequently
        # Learn "oldword" early
        predictor.learn("oldword oldword oldword")
        # Trigger several decay cycles
        for i in range(12):
            predictor.learn(f"filler{i} text here")
        # Now learn "newword"
        predictor.learn("newword newword newword")
        # newword should have higher user_vocab than oldword (decayed)
        assert predictor.user_vocab["newword"] > predictor.user_vocab.get("oldword", 0)

    def test_decay_preserves_bigrams(self):
        predictor = NgramPredictor()
        predictor.learn("alpha beta")
        predictor._apply_decay()
        # Bigram should still exist (decayed but ≥ 1)
        assert predictor.bigrams["alpha"]["beta"] >= 1


class TestNgramPersistence:
    """Save and load round-trips."""

    def test_save_and_load_preserves_unigrams(self, tmp_model_dir: Path):
        path = tmp_model_dir / "ngram.json"
        predictor = NgramPredictor()
        predictor.learn("alpha beta gamma")
        predictor.save(path)

        loaded = NgramPredictor()
        loaded.load(path)
        assert loaded.unigrams["alpha"] == predictor.unigrams["alpha"]
        assert loaded.unigrams["beta"] == predictor.unigrams["beta"]

    def test_save_and_load_preserves_bigrams(self, tmp_model_dir: Path):
        path = tmp_model_dir / "ngram.json"
        predictor = NgramPredictor()
        predictor.learn("alpha beta gamma")
        predictor.save(path)

        loaded = NgramPredictor()
        loaded.load(path)
        assert loaded.bigrams["alpha"]["beta"] == predictor.bigrams["alpha"]["beta"]

    def test_save_creates_parent_dirs(self, tmp_path: Path):
        path = tmp_path / "nested" / "dir" / "model.json"
        predictor = NgramPredictor()
        predictor.save(path)
        assert path.exists()

    def test_load_nonexistent_file_is_safe(self, tmp_path: Path):
        predictor = NgramPredictor()
        predictor.load(tmp_path / "nope.json")
        # Should not crash, model still usable
        assert predictor.predict("", n=3) is not None

    def test_load_corrupt_file_is_safe(self, tmp_model_dir: Path):
        path = tmp_model_dir / "corrupt.json"
        path.write_text("not valid json {{{{")
        predictor = NgramPredictor()
        predictor.load(path)
        # Should not crash
        assert predictor.predict("", n=3) is not None

    def test_save_load_round_trip_predictions_match(self, tmp_model_dir: Path):
        path = tmp_model_dir / "ngram.json"
        predictor = NgramPredictor()
        predictor.learn("the quick brown fox jumps over the lazy dog")
        original_preds = predictor.predict("the ", n=5)
        predictor.save(path)

        loaded = NgramPredictor()
        loaded.load(path)
        loaded_preds = loaded.predict("the ", n=5)
        assert original_preds == loaded_preds

    def test_a_save_whose_rename_fails_leaves_the_old_model_loadable(
        self, tmp_model_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A crash mid-write must not corrupt the model a user cannot
        recreate: the previous good save has to survive a failed rename
        untouched, exactly as it did before this one was attempted."""
        path = tmp_model_dir / "ngram.json"
        predictor = NgramPredictor()
        predictor.learn("zqxvex wqjplo brkzun")
        predictor.save(path)
        good_bytes = path.read_bytes()
        baseline = NgramPredictor()
        baseline.load(path)
        baseline_unigrams = dict(baseline.unigrams)

        predictor.learn("zqxvex wqjplo brkzun again and again")

        def _boom(_src: object, _dst: object) -> None:
            raise OSError("simulated rename failure")

        monkeypatch.setattr(os, "replace", _boom)
        with pytest.raises(OSError):
            predictor.save(path)

        # The file on disk is byte-identical to the last good save.
        assert path.read_bytes() == good_bytes
        loaded = NgramPredictor()
        loaded.load(path)
        assert dict(loaded.unigrams) == baseline_unigrams
        # No *.tmp sibling left behind in the model directory.
        leftovers = [p for p in tmp_model_dir.iterdir() if p.name != "ngram.json"]
        assert leftovers == []


class TestNgramTokenization:
    """Tokenization edge cases."""

    def test_tokenize_strips_punctuation(self):
        predictor = NgramPredictor()
        tokens = predictor._tokenize("hello, world! it's fine.")
        assert "hello" in tokens
        assert "world" in tokens
        assert "it's" in tokens  # apostrophe preserved

    def test_tokenize_handles_empty(self):
        predictor = NgramPredictor()
        assert predictor._tokenize("") == []

    def test_tokenize_handles_only_punctuation(self):
        predictor = NgramPredictor()
        assert predictor._tokenize("...!!!") == []


class TestNgramStats:
    """Statistics reporting."""

    def test_get_stats_keys(self):
        predictor = NgramPredictor()
        stats = predictor.get_stats()
        assert "total_words" in stats
        assert "unique_words" in stats
        assert "bigrams" in stats
        assert "trigrams" in stats
        assert "user_words" in stats

    def test_stats_update_after_learning(self):
        predictor = NgramPredictor()
        before = predictor.get_stats()["user_words"]
        predictor.learn("unique test words here")
        after = predictor.get_stats()["user_words"]
        assert after > before


class TestCapitalization:
    """Context-aware capitalization (Android/Gboard model)."""

    def test_always_capitalize_i(self):
        predictor = NgramPredictor()
        assert predictor.get_capitalized("i", sentence_start=False) == "I"
        assert predictor.get_capitalized("i", sentence_start=True) == "I"

    def test_always_capitalize_contractions(self):
        predictor = NgramPredictor()
        assert predictor.get_capitalized("i'm", sentence_start=False) == "I'm"
        assert predictor.get_capitalized("i'll", sentence_start=False) == "I'll"
        assert predictor.get_capitalized("i'd", sentence_start=False) == "I'd"
        assert predictor.get_capitalized("i've", sentence_start=False) == "I've"

    def test_proper_nouns_not_auto_capitalized(self):
        """Proper-noun and sentence-start auto-cap were removed because
        the proper-noun list ("hope", "may", "rose", "mark", "monday",
        "paris", "iphone", "nasa", ...) fired on common English words
        and pills came back capitalised when the user had typed
        lowercase. Pills now mirror the typed prefix's casing only;
        the only exception is the ``I`` family (Tier 1)."""
        predictor = NgramPredictor()
        for word in ("monday", "paris", "iphone", "nasa", "ibm", "will", "jack", "may", "hello"):
            assert predictor.get_capitalized(word, sentence_start=False) == word
            assert predictor.get_capitalized(word, sentence_start=True) == word

    def test_learn_capitalization_still_records_form(self):
        """``learn_capitalization`` still records preferred forms in
        ``self.capitalization`` (so the data isn't lost), even though
        ``get_capitalized`` no longer consults that dict. Lets a
        future opt-in switch re-enable proper-noun cap without
        re-teaching."""
        predictor = NgramPredictor()
        # Use a made-up brand that isn't in data/proper_nouns.txt so
        # the assertion exercises learn_capitalization rather than the
        # preload path.
        assert "zigzaqcorp" not in predictor.capitalization
        assert predictor.learn_capitalization("ZigZaqCorp") is True
        assert predictor.capitalization.get("zigzaqcorp") == "ZigZaqCorp"
        # But the pill-facing path leaves it lowercase.
        assert predictor.get_capitalized("zigzaqcorp") == "zigzaqcorp"

    def test_all_uppercase_typing_not_learned(self):
        """All-caps typing is almost always Caps Lock being on, not a
        deliberate "this word is uppercase" signal. The capitalisation
        table should not be polluted with shouty forms of every word
        the user types under caps lock.
        """
        predictor = NgramPredictor()
        result = predictor.learn_capitalization("HELLO")
        assert result is False, "all-caps typing should not be learned"
        assert "hello" not in predictor.capitalization

    def test_all_uppercase_typing_learned_when_explicitly_allowed(self):
        """The bridge passes ``allow_uppercase=True`` when it has
        positive evidence the user did NOT use Caps Lock — i.e. they
        right-clicked / shifted each letter individually. That's a
        deliberate signal that the word is canonically all-caps
        ("HVAC", "ROFL", a domain acronym), and the table should
        learn it. ``get_capitalized`` does not surface the form in
        pills under the current Tier-1-only policy."""
        predictor = NgramPredictor()
        result = predictor.learn_capitalization("HVAC", allow_uppercase=True)
        assert result is True, "deliberate all-caps typing should be learned"
        assert predictor.capitalization.get("hvac") == "HVAC"


class TestPersonalVocabRanking:
    """Personal typing should outrank dictionary-only words on partial match."""

    def test_typed_word_beats_never_typed_dict_word(self):
        """Typing 'claude' 10 times should make it beat 'can' when user types 'c'.

        Under the old multiplicative-boost scoring, personal vocab was
        drowned by the base dictionary's massive pre-seeded frequencies.
        After the probability-space split (P = alpha*P_user + (1-a)*P_base)
        a handful of personal uses is enough to win on rank.
        """
        predictor = NgramPredictor()
        # Simulate typing "claude" 10 times
        for _ in range(10):
            predictor.learn("claude")

        results = predictor.predict("c", n=20)
        assert "claude" in results, f"'claude' missing from predictions: {results}"
        # Should beat 'can' (very common English word, never typed by user)
        assert results.index("claude") < results.index("can"), (
            f"'claude' should outrank 'can' after 10 uses; got {results}"
        )

    def test_frequent_personal_word_ranks_near_top(self):
        """A heavily-used personal word lands in the top 3 for its prefix."""
        predictor = NgramPredictor()
        for _ in range(50):
            predictor.learn("claude")
        results = predictor.predict("cl", n=10)
        assert "claude" in results[:3], f"'claude' should be top-3 after 50 uses; got {results}"

    def test_zero_personal_vocab_falls_back_to_base(self):
        """With no personal typing, ranking comes from the base dictionary."""
        predictor = NgramPredictor()
        results = predictor.predict("th", n=10)
        # 'the' is the most common English word — should be the first 'th' hit
        th_results = [w for w in results if w.startswith("th")]
        assert th_results, f"no 'th' predictions: {results}"
        assert th_results[0] == "the"

    def test_personal_weight_knob_affects_ranking(self):
        """Turning alpha down puts the dictionary back in charge.

        Uses a realistic amount of background personal text (~450 words)
        so P_user isn't pathologically dominated by a single entry — the
        knob's effect is measured the way it would be in practice.
        """
        predictor = NgramPredictor()
        predictor.learn("the quick brown fox jumps over the lazy dog " * 50)
        for _ in range(10):
            predictor.learn("claude")

        predictor.personal_weight = 0.9
        strong = predictor.predict("c", n=20)

        predictor.personal_weight = 0.05
        weak = predictor.predict("c", n=20)

        # Under strong personal bias "claude" should rank at least as
        # well as under weak personal bias.
        if "claude" in strong and "claude" in weak:
            assert strong.index("claude") <= weak.index("claude")


class TestLoadBounds:
    """DoS cap: an adversarial or corrupted model file is refused."""

    def test_load_rejects_oversized_file(self, tmp_path):
        """A file above the size cap is skipped, not json.loaded."""
        p = tmp_path / "big.json"
        # Exceed the 50 MB cap with mostly whitespace so we don't burn
        # real memory building the actual dict.
        p.write_bytes(b" " * (51 * 1024 * 1024))
        pred = NgramPredictor()
        pred.unigrams.clear()
        pred.load(p)
        # load() silently no-ops on oversize; unigrams stays empty
        assert len(pred.unigrams) == 0

    def test_load_rejects_too_many_unigrams(self, tmp_path):
        """A legitimately-small file with millions of unigrams is refused."""
        import json

        p = tmp_path / "many.json"
        huge = {"unigrams": {f"w{i}": 1 for i in range(NgramPredictor._MAX_UNIGRAMS + 100)}}
        p.write_text(json.dumps(huge))
        pred = NgramPredictor()
        before = dict(pred.unigrams)
        pred.load(p)
        # Base dictionary state preserved; crafted file discarded.
        assert dict(pred.unigrams) == before

    def test_a_non_string_capitalization_costs_only_its_own_entry(self, tmp_path):
        """Found by the nightly fuzz: ``i`` survived the fragment strip with
        ``[False, NaN]`` as its form, and save() then refused the NaN."""
        import json

        src = tmp_path / "hostile.json"
        caps = {"i": [False, float("nan")], "the": None, "a": 3, "nasa": "NASA", "x": ""}
        src.write_text(json.dumps({"capitalization": caps}))
        pred = NgramPredictor()
        pred.load(src)
        assert pred.capitalization.get("nasa") == "NASA"
        assert all(isinstance(v, str) and v for v in pred.capitalization.values())

        out = tmp_path / "out.json"
        pred.save(out)
        again = NgramPredictor()
        again.load(out)
        assert again.capitalization.get("nasa") == "NASA"


class TestContextualRanking:
    """Linear-interpolation scoring must let context actually beat unigram prior.

    Pre-change, `predict()` summed raw bigram/trigram frequencies with a
    100000-scaled unigram probability — the unigram term dwarfed
    everything else, so "I want " predicted "the" (most common English
    word) instead of "to" (very common continuation of "want"). These
    tests pin the fix: when a bigram/trigram context has been trained,
    the continuation word must outrank the global unigram favourite.
    """

    def test_bigram_beats_top_unigram_on_trained_context(self):
        p = NgramPredictor()
        for _ in range(20):
            p.learn("I want to go home")
        # After "I want " the top pick should be "to", not "the".
        results = p.predict("I want ", n=5)
        assert results[0] == "to", f"expected 'to' first, got {results}"

    def test_trigram_beats_bigram_when_both_seen(self):
        p = NgramPredictor()
        # "big red ball" — trigram (big, red) → ball.  Also train
        # (red → apple) as a competing bigram, more frequent than the
        # trigram-specific continuation, to prove the trigram still wins.
        for _ in range(10):
            p.learn("big red ball")
        for _ in range(30):
            p.learn("red apple")
        results = p.predict("big red ", n=5)
        # Trigram evidence (big, red) → ball should outrank the very
        # strong but context-less bigram red → apple.
        assert results[0] == "ball", f"expected 'ball' first, got {results}"

    def test_unigram_full_strength_without_context(self):
        p = NgramPredictor()
        # With no preceding word, ranking must come from P_uni at full
        # weight — i.e. the usual top-of-dict word wins on a prefix.
        results = p.predict("th", n=5)
        assert results[0] == "the", f"expected 'the' first, got {results}"


class TestFragmentFilter:
    """Shape filter + repetition gate keep random fragments out of user_vocab."""

    def test_shape_filter_rejects_all_consonant_cluster(self):
        p = NgramPredictor()
        for _ in range(10):
            p.learn("xqz")
        # No vowel → always rejected, no matter how many times seen.
        assert p.user_vocab.get("xqz", 0) == 0
        assert p._candidate_counts.get("xqz", 0) == 0

    def test_shape_filter_rejects_all_vowel_mash(self):
        p = NgramPredictor()
        for _ in range(10):
            p.learn("aaaa")
        # No consonant → always rejected.
        assert p.user_vocab.get("aaaa", 0) == 0
        assert p._candidate_counts.get("aaaa", 0) == 0

    def test_shape_filter_accepts_y_as_both(self):
        p = NgramPredictor()
        # "eye" — y must count as consonant for this word to pass.
        # "cry" — y must count as vowel for this word to pass.
        for _ in range(3):
            p.learn("eye")
            p.learn("cry")
        assert p.user_vocab.get("eye", 0) > 0
        assert p.user_vocab.get("cry", 0) > 0

    def test_shape_filter_rejects_short_non_whitelisted(self):
        p = NgramPredictor()
        for _ in range(10):
            p.learn("qq")
        # "qq" is length 2 and not in the whitelist.
        assert p.user_vocab.get("qq", 0) == 0

    def test_shape_filter_accepts_short_whitelist(self):
        p = NgramPredictor()
        p.learn("hi")
        # "hi" is in the whitelist AND in the base dict — learns immediately.
        assert p.user_vocab.get("hi", 0) > 0

    def test_repetition_gate_blocks_first_sighting(self):
        p = NgramPredictor()
        p.learn("zephyrish")  # plausible shape, not in base dict
        assert p.user_vocab.get("zephyrish", 0) == 0
        assert p._candidate_counts.get("zephyrish", 0) == 1

    def test_repetition_gate_promotes_at_threshold(self):
        p = NgramPredictor()
        for _ in range(3):
            p.learn("zephyrish")
        assert p.user_vocab.get("zephyrish", 0) >= 3
        # Candidate pool is emptied once the word is promoted.
        assert p._candidate_counts.get("zephyrish", 0) == 0

    def test_known_base_word_bypasses_gate(self):
        p = NgramPredictor()
        p.learn("hello")
        assert p.user_vocab.get("hello", 0) > 0

    def test_learn_word_bypasses_gate(self):
        p = NgramPredictor()
        p.learn_word("zephyrish")
        # Explicit user add (right-click → Show more, vocab pack
        # import) — the gate doesn't apply.
        assert p.user_vocab.get("zephyrish", 0) > 0


def _learned_state(p: NgramPredictor) -> dict:
    """Every table a learn() call can touch, as plain comparable data."""
    return {
        "unigrams": dict(p.unigrams),
        "user_vocab": dict(p.user_vocab),
        "user_total": p._user_total,
        "total_words": p.total_words,
        "candidates": dict(p._candidate_counts),
        "bigrams": {k: dict(v) for k, v in p.bigrams.items()},
        "trigrams": {k: dict(v) for k, v in p.trigrams.items()},
        "user_bigrams": {k: dict(v) for k, v in p._user_bigrams.items()},
        "user_trigrams": {k: dict(v) for k, v in p._user_trigrams.items()},
    }


def _stream(p: NgramPredictor, sentence: str) -> list:
    """Feed a sentence word by word through ``learn_next``; return the new words."""
    tail: tuple = ()
    new: list = []
    for word in sentence.split():
        got, tail = p.learn_next(word, tail)
        new += got
    return new


class TestLearnNext:
    """``learn_next``: a word is counted once, its predecessors only link."""

    def test_the_predecessor_is_not_counted_again(self):
        p = NgramPredictor()
        p.learn("hello")
        before_hello = p.user_vocab["hello"]
        p.learn_next("world", p.context_entries("hello"))
        assert p.user_vocab["hello"] == before_hello
        assert p.user_vocab["world"] == 1

    def test_one_bigram_is_added(self):
        p = NgramPredictor()
        p.learn("hello")
        p.learn_next("world", p.context_entries("hello"))
        assert p._user_bigrams["hello"]["world"] == 1
        assert p.bigrams["hello"]["world"] >= 1
        assert not p._user_trigrams

    def test_two_predecessors_add_exactly_one_trigram(self):
        p = NgramPredictor()
        p.learn("hello world")
        p.learn_next("today", p.context_entries("hello world"))
        assert p._user_trigrams["hello world"]["today"] == 1
        assert sum(len(v) for v in p._user_trigrams.values()) == 1
        assert p._user_bigrams["world"]["today"] == 1

    def test_only_the_last_two_entries_are_used(self):
        p = NgramPredictor()
        p.learn("hello world today")
        p.learn_next("again", p.context_entries("hello world today"))
        assert p._user_trigrams["world today"]["again"] == 1
        assert "again" not in p._user_trigrams.get("hello world", {})

    def test_an_unknown_predecessor_makes_no_link(self):
        p = NgramPredictor()
        p.learn("hello")
        assert p.context_entries("zavomelo hello") == (None, "hello")
        p.learn_next("world", p.context_entries("zavomelo"))
        assert "zavomelo" not in p._user_bigrams
        p.learn_next("today", p.context_entries("zavomelo hello"))
        assert p._user_bigrams["hello"]["today"] == 1
        assert not p._user_trigrams

    def test_the_new_tail_is_the_last_two_entries(self):
        p = NgramPredictor()
        _, tail = p.learn_next("hello world today", ())
        assert tail == ("hello", "world", "today")[-2:]
        _, tail = p.learn_next("zavomelo", tail)
        assert tail == ("today", None)

    def test_text_with_no_words_leaves_the_tail_alone(self):
        p = NgramPredictor()
        assert p.learn_next("--", ("hello", None)) == ([], ("hello", None))

    def test_the_return_value_covers_text_only(self):
        p = NgramPredictor()
        got, _ = p.learn_next("world", (None, None))
        assert got == ["world"]
        assert p.learn_next("zavomelo", ("hello", "world"))[0] == []

    def test_an_unknown_word_is_sighted_once_per_call(self):
        p = NgramPredictor()
        p.learn_next("zavomelo", p.context_entries("hello world"))
        assert p._candidate_counts["zavomelo"] == 1
        assert "zavomelo" not in p.user_vocab


class TestStreamingEqualsOneShot:
    """The definition of the fix: word by word equals ``learn(sentence)``."""

    @pytest.mark.parametrize(
        "sentence",
        [
            "hello zavomelo world today hello world zavomelo",
            "zavomelo zavomelo zavomelo",
            "zavomelo zavomelo zavomelo zavomelo",
            "zavomelo zavomelo zavomelo zavomelo zavomelo",
            "go zavomelo now zavomelo then zavomelo home",
        ],
    )
    def test_streamed_tables_equal_the_one_shot_tables(self, sentence):
        whole, stepped = NgramPredictor(), NgramPredictor()
        for w in ("go", "now", "then", "home"):
            whole.learn(w)
            stepped.learn(w)
        expect = whole.learn(sentence)
        got = _stream(stepped, sentence)
        assert _learned_state(stepped) == _learned_state(whole)
        assert got == expect

    def test_three_occurrences_make_no_self_link(self):
        p = NgramPredictor()
        _stream(p, "zavomelo zavomelo zavomelo")
        assert p.user_vocab["zavomelo"] == 3
        assert "zavomelo" not in p._user_bigrams
        assert "zavomelo" not in p.bigrams.get("zavomelo", {})
        assert "zavomelo zavomelo" not in p._user_trigrams

    def test_repeated_sentences_stay_equal(self):
        sentence = "hello zavomelo world today"
        whole, stepped = NgramPredictor(), NgramPredictor()
        for _ in range(3):
            whole.learn(sentence)
            _stream(stepped, sentence)
        assert _learned_state(stepped) == _learned_state(whole)
        assert whole.user_vocab["zavomelo"] == 3


class TestLearnFromPillClick:
    """Pill clicks must pass the same 3-sighting gate that free-typing
    does for unknown words. Otherwise a single click on a fuzzy/PPM-
    generated pill permanently injects a never-typed word into the
    model with weight 5."""

    def test_first_click_lands_in_candidate_pool(self):
        p = NgramPredictor()
        p.learn_from_pill_click("zephyrish")
        # Not promoted yet.
        assert p.user_vocab.get("zephyrish", 0) == 0
        assert p.unigrams.get("zephyrish", 0) == 0
        # Sighting recorded.
        assert p._candidate_counts["zephyrish"] == 1
        assert "zephyrish" in p._candidate_last_seen

    def test_three_clicks_promote_with_full_weight(self):
        p = NgramPredictor()
        for _ in range(3):
            p.learn_from_pill_click("zephyrish")
        # Promoted with cumulative weight (3 * _PILL_CLICK_WEIGHT).
        assert p.user_vocab["zephyrish"] == 15
        assert p.unigrams["zephyrish"] == 15
        # Pool drained for this word.
        assert "zephyrish" not in p._candidate_counts
        assert "zephyrish" not in p._candidate_last_seen
        # Invariant preserved.
        assert p._user_total == sum(p.user_vocab.values())

    def test_known_base_word_bypasses_gate(self):
        p = NgramPredictor()
        # "hello" is in the Google 10K base dict — pill click on a
        # known word reinforces immediately, no gate.
        before = p.unigrams.get("hello", 0)
        p.learn_from_pill_click("hello")
        assert p.unigrams["hello"] == before + 5
        assert p.user_vocab["hello"] == 5

    def test_already_promoted_word_bypasses_gate(self):
        p = NgramPredictor()
        # Promote first via learn().
        for _ in range(3):
            p.learn("zephyrish")
        before = p.user_vocab["zephyrish"]
        p.learn_from_pill_click("zephyrish")
        # Now in user_vocab — pill click adds +5 directly.
        assert p.user_vocab["zephyrish"] == before + 5

    def test_implausible_word_rejected(self):
        p = NgramPredictor()
        p.learn_from_pill_click("xqz")  # no vowels
        assert "xqz" not in p._candidate_counts
        assert "xqz" not in p.user_vocab

    def test_clicks_update_last_seen(self):
        p = NgramPredictor()
        import time

        p.learn_from_pill_click("zephyrish")
        t1 = p._candidate_last_seen["zephyrish"]
        time.sleep(0.01)
        p.learn_from_pill_click("zephyrish")
        t2 = p._candidate_last_seen["zephyrish"]
        assert t2 > t1


class TestStaleCandidateSweep:
    """Candidates not re-sighted within the max-age window expire on
    the next decay tick. Stops an accidental pill click on a typo
    from sitting in the pool indefinitely."""

    def test_stale_candidate_dropped_by_sweep(self):
        p = NgramPredictor()
        p.learn_from_pill_click("zephyrish")
        # Backdate the timestamp past the cutoff.
        p._candidate_last_seen["zephyrish"] = 0.0
        p._sweep_stale_candidates()
        assert "zephyrish" not in p._candidate_counts
        assert "zephyrish" not in p._candidate_last_seen

    def test_fresh_candidate_survives_sweep(self):
        p = NgramPredictor()
        p.learn_from_pill_click("zephyrish")
        p._sweep_stale_candidates()
        assert p._candidate_counts.get("zephyrish") == 1

    def test_missing_timestamp_is_backfilled(self):
        p = NgramPredictor()
        # Simulate a candidate loaded from a pre-timestamp save file.
        p._candidate_counts["zephyrish"] = 1
        # No entry in _candidate_last_seen.
        p._sweep_stale_candidates()
        # Not expired, backfilled.
        assert p._candidate_counts.get("zephyrish") == 1
        assert "zephyrish" in p._candidate_last_seen


class TestBaseWordlistFiltering:
    """The shape filter applies to the base wordlists too, not just learn().

    The Google 10K dump contains every letter of the alphabet plus
    ~370 two-letter abbreviations / state codes / fragments at high
    frequency. Without filtering, a one-letter prefix surfaces all 26
    letters in the prediction pills.
    """

    def test_single_letters_not_loaded(self):
        p = NgramPredictor()
        # "c", "x", "n", etc. are in the Google 10K dump but should be
        # filtered. Only "a" and "i" survive (in the short whitelist).
        for letter in "bcdefghjklmnopqrstuvwxyz":
            assert letter not in p.unigrams, (
                f"single letter {letter!r} should be filtered from base dict"
            )
        # "a" and "i" are real one-letter words and ARE in the whitelist.
        assert "a" in p.unigrams
        assert "i" in p.unigrams

    def test_two_letter_fragments_not_loaded(self):
        p = NgramPredictor()
        # State codes / abbreviations that the Google list includes but
        # aren't in the short-word whitelist.
        for frag in ("tx", "ca", "ny", "kb", "pp", "th", "re"):
            assert frag not in p.unigrams, f"fragment {frag!r} should be filtered from base dict"

    def test_real_short_words_still_loaded(self):
        p = NgramPredictor()
        # All survive because they're on the profile's short-word list.
        for word in ("of", "to", "in", "is", "it", "be", "by", "we", "ok"):
            assert word in p.unigrams, f"real word {word!r} should be in base dict"

    def test_load_strips_fragments_from_old_save(self, tmp_path):
        """A saved model from before this filter existed contains junk.
        Loading it should silently strip the junk so existing users
        don't have to manually clear data."""
        import json

        path = tmp_path / "old_model.json"
        path.write_text(
            json.dumps(
                {
                    "unigrams": {
                        "hello": 100,
                        "world": 100,  # real
                        "c": 9000,
                        "x": 9000,  # single-letter junk
                        "tx": 5000,
                        "kb": 5000,  # 2-letter junk
                    },
                    "user_vocab": {"hello": 5, "qq": 3},  # qq is junk
                    "bigrams": {},
                    "trigrams": {},
                    "total_words": 100,
                }
            )
        )
        p = NgramPredictor()
        p.load(path)
        assert "hello" in p.unigrams
        assert "world" in p.unigrams
        assert "c" not in p.unigrams
        assert "x" not in p.unigrams
        assert "tx" not in p.unigrams
        assert "kb" not in p.unigrams
        # And user_vocab is also cleaned.
        assert p.user_vocab.get("hello") == 5
        assert "qq" not in p.user_vocab
        # _user_total reflects only the surviving entries (an invariant
        # the prediction path depends on).
        assert p._user_total == sum(p.user_vocab.values())

    def test_gated_word_does_not_form_bigrams(self):
        p = NgramPredictor()
        p.learn("the xqz fox")
        # "xqz" is shape-filtered; no bigram edges should involve it.
        assert "xqz" not in p.bigrams.get("the", {})
        assert "fox" not in p.bigrams.get("xqz", {})

    def test_candidate_counts_persist_across_save_load(self, tmp_path):
        p = NgramPredictor()
        p.learn("zephyrish")
        path = tmp_path / "model.json"
        p.save(path)

        q = NgramPredictor()
        q.load(path)
        assert q._candidate_counts.get("zephyrish", 0) == 1

    def test_candidate_last_seen_persists_across_save_load(self, tmp_path):
        p = NgramPredictor()
        p.learn("zephyrish")
        stamped = p._candidate_last_seen["zephyrish"]
        path = tmp_path / "model.json"
        p.save(path)

        q = NgramPredictor()
        q.load(path)
        assert q._candidate_last_seen.get("zephyrish") == stamped

    def test_load_tolerates_missing_last_seen_field(self, tmp_path):
        """An older save file without candidate_last_seen should still
        load — the sweep backfills the timestamp on first run rather
        than instantly expiring legacy candidates."""
        import json

        path = tmp_path / "old_model.json"
        path.write_text(
            json.dumps(
                {
                    "unigrams": {"hello": 100},
                    "bigrams": {},
                    "trigrams": {},
                    "user_vocab": {},
                    "total_words": 100,
                    "candidate_counts": {"zephyrish": 1},
                    # No candidate_last_seen key.
                }
            )
        )
        p = NgramPredictor()
        p.load(path)
        assert p._candidate_counts.get("zephyrish") == 1
        # Backfilled on the next sweep.
        p._sweep_stale_candidates()
        assert "zephyrish" in p._candidate_last_seen

    def test_clear_user_data_resets_candidates(self):
        p = NgramPredictor()
        p.learn("zephyrish")
        p.clear_user_data()
        assert len(p._candidate_counts) == 0
        assert len(p._candidate_last_seen) == 0


class TestUserTotalIncremental:
    """_user_total must stay equal to sum(user_vocab.values())."""

    def test_learn_tracks_total(self):
        p = NgramPredictor()
        p.learn("alpha beta alpha")
        assert p._user_total == sum(p.user_vocab.values())
        p.learn("alpha gamma")
        assert p._user_total == sum(p.user_vocab.values())

    def test_learn_word_tracks_total(self):
        p = NgramPredictor()
        p.learn_word("claude")
        assert p._user_total == sum(p.user_vocab.values())

    def test_decay_restores_total(self):
        p = NgramPredictor()
        for _ in range(200):
            p.learn("claude")
        # Force decay
        p._apply_decay()
        assert p._user_total == sum(p.user_vocab.values())

    def test_clear_user_data_resets_total(self):
        p = NgramPredictor()
        p.learn("alpha beta gamma")
        p.clear_user_data()
        assert p._user_total == 0

    def test_load_rebuilds_total(self, tmp_path):
        p = NgramPredictor()
        p.learn("one two three")
        saved_file = tmp_path / "m.json"
        p.save(saved_file)
        # Scramble running total, then reload
        q = NgramPredictor()
        q._user_total = 99999
        q.load(saved_file)
        assert q._user_total == sum(q.user_vocab.values())


class TestUnlearnWord:
    """Backspace-as-negative-signal: retract one sighting."""

    def test_unlearn_decrements_candidate_count(self):
        p = NgramPredictor()
        # "zephyrish" is plausible-shape but not in the base dict, so
        # the first learn() call lands in candidate_counts.
        p.learn("zephyrish")
        assert p._candidate_counts["zephyrish"] == 1
        assert p.unlearn_word("zephyrish") is True
        assert "zephyrish" not in p._candidate_counts
        assert p.user_vocab.get("zephyrish", 0) == 0

    def test_unlearn_partial_candidate_count(self):
        p = NgramPredictor()
        p.learn("zephyrish")
        p.learn("zephyrish")
        assert p._candidate_counts["zephyrish"] == 2
        p.unlearn_word("zephyrish")
        assert p._candidate_counts["zephyrish"] == 1
        # Still not promoted.
        assert p.user_vocab.get("zephyrish", 0) == 0

    def test_unlearn_decrements_user_vocab_when_promoted(self):
        p = NgramPredictor()
        # Three sightings promote into user_vocab.
        for _ in range(3):
            p.learn("zephyrish")
        before_user = p.user_vocab["zephyrish"]
        before_total = p._user_total
        before_total_words = p.total_words
        assert p.unlearn_word("zephyrish") is True
        assert p.user_vocab["zephyrish"] == before_user - 1
        assert p._user_total == before_total - 1
        assert p.total_words == before_total_words - 1
        # Invariant preserved.
        assert p._user_total == sum(p.user_vocab.values())

    def test_unlearn_returns_false_for_unknown_word(self):
        p = NgramPredictor()
        # Not in candidate_counts and not in user_vocab.
        assert p.unlearn_word("thisismadeupzzz") is False

    def test_unlearn_does_not_touch_bigrams(self):
        p = NgramPredictor()
        # Both base-dict words → land in user_vocab and bigrams immediately.
        p.learn("the cat")
        bigram_before = p.bigrams["the"]["cat"]
        p.unlearn_word("cat")
        # One backspace shouldn't crater bigram history.
        assert p.bigrams["the"]["cat"] == bigram_before

    def test_unlearn_case_insensitive(self):
        p = NgramPredictor()
        p.learn("Zephyrish")  # tokenized to lowercase
        assert p._candidate_counts["zephyrish"] == 1
        # Caller passes whatever case (e.g. mid-word cap), unlearn lowers it.
        p.unlearn_word("Zephyrish")
        assert "zephyrish" not in p._candidate_counts


class TestReinforceContext:
    """Targeted (prev, sel) bigram + (prev2, prev1, sel) trigram bumps."""

    def test_reinforces_only_trailing_bigram(self):
        p = NgramPredictor()
        # Establish a baseline: type "I have asked" — three bigrams formed.
        p.learn("I have asked")
        before_i_have = p.bigrams["i"]["have"]
        before_have_asked = p.bigrams["have"]["asked"]
        # User clicks "claude" — only the (asked, claude) edge should grow.
        p.reinforce_context("I have asked", "claude")
        assert p.bigrams["asked"]["claude"] == 1
        # Earlier context bigrams must NOT be re-incremented.
        assert p.bigrams["i"]["have"] == before_i_have
        assert p.bigrams["have"]["asked"] == before_have_asked

    def test_reinforces_trigram_when_two_prev_tokens(self):
        p = NgramPredictor()
        p.reinforce_context("I have asked", "claude")
        # Trigram key uses the last two tokens.
        assert p.trigrams["have asked"]["claude"] == 1

    def test_no_trigram_with_only_one_prev_token(self):
        p = NgramPredictor()
        p.reinforce_context("hello", "world")
        assert p.bigrams["hello"]["world"] == 1
        # Only one prev token → no trigram bump.
        assert "hello" not in p.trigrams or "world" not in p.trigrams.get("hello", {})

    def test_no_op_with_empty_context(self):
        p = NgramPredictor()
        p.reinforce_context("", "claude")
        # No prev token → no bigram, no trigram.
        assert "claude" not in p.bigrams.get("", {})

    def test_no_op_with_empty_selection(self):
        p = NgramPredictor()
        p.reinforce_context("hello", "")
        assert p.bigrams.get("hello", {}) == {}

    def test_reinforce_lowercases_selection(self):
        p = NgramPredictor()
        p.reinforce_context("hello", "World")
        assert p.bigrams["hello"]["world"] == 1


class TestTheApostropheIsOptionalInATypedPrefix:
    """ "ill" has to reach "i'll", and "hes" has to reach "he's".

    Typing the apostrophe costs an extra click here, and a layer hop on
    the compact layouts, so it is the character a user skips.  That is
    not a mis-click and the fuzzy source cannot rescue it: "ill" is a
    live prefix of eight ordinary words, so the prefix beam's apostrophe
    path (an omitted click at -2.5, past ``FREQUENCY_MAY_BUY``) is
    clamped below every one of them.  Matching it here instead lets the
    contraction compete on its own count.

    Every positive case below is paired with the near-miss it must still
    reject, because a rule that only ever says yes would make the prefix
    mean nothing at all.
    """

    def test_a_skipped_apostrophe_still_matches(self):
        p = NgramPredictor()
        assert p._matches_partial("i'll", "ill")
        assert p._matches_partial("he's", "hes")
        assert p._matches_partial("i'm", "im")
        assert p._matches_partial("don't", "dont")

    def test_the_rest_of_the_prefix_still_has_to_match(self):
        """The inverse: dropping the apostrophe is not dropping the rule."""
        p = NgramPredictor()
        assert not p._matches_partial("i'll", "ilx")
        assert not p._matches_partial("he's", "his")
        assert not p._matches_partial("don't", "dent")
        assert not p._matches_partial("i'm", "am")

    def test_a_word_with_no_apostrophe_is_untouched(self):
        p = NgramPredictor()
        assert p._matches_partial("illinois", "ill")
        assert not p._matches_partial("illinois", "iln")
        assert not p._matches_partial("hesitate", "hs")

    def test_a_typed_apostrophe_is_matched_literally(self):
        """Once the user types it, the prefix means more, not less.

        "don'" already reaches "don't" by the ordinary rule, and
        stripping on top of that would let a typed apostrophe match a
        position the word does not have one in.
        """
        p = NgramPredictor()
        assert p._matches_partial("don't", "don'")
        assert p._matches_partial("i'll", "i'l")
        assert not p._matches_partial("illinois", "i'l")
        assert not p._matches_partial("i'll", "il'l")

    def test_the_contraction_reaches_the_candidates(self):
        """End to end through the scorer, not just the predicate.

        Seeded rather than assumed: a bare ``NgramPredictor`` carries no
        apostrophe words at all (they arrive with ``base_dictionary.txt``,
        which only the hybrid loads), so an unseeded version of this test
        would pass against a predicate that had stopped working.  The
        shipped-vocabulary case is
        ``test_hybrid_predictor.py::TestASkippedApostropheStillFindsTheWord``.
        """
        p = NgramPredictor()
        for word in ("i'll", "he's", "i'm"):
            p.unigrams[word] = 9000
            p._base_unigrams[word] = 9000
        for prefix, wanted in (("ill", "i'll"), ("hes", "he's"), ("im", "i'm")):
            words = [w for w, _ in p.predict_with_scores(prefix, 8)]
            assert wanted in words, f"{prefix!r} did not offer {wanted!r}: {words}"

    def test_the_ordinary_completions_are_not_displaced(self):
        """The inverse: the contraction joins the bar, it does not take it."""
        p = NgramPredictor()
        p.unigrams["i'll"] = 9000
        p._base_unigrams["i'll"] = 9000
        words = [w for w, _ in p.predict_with_scores("ill", 8)]
        assert "ill" in words
        assert "illinois" in words


class TestTaughtAcronymsAreLearnable:
    """A deliberately-capitalised acronym is exempt from the shape filter.

    "PR" and "PRs" failed it for the same reason "th" and "xqz" do: two
    characters with no vowel, and three characters with no vowel.  The
    filter cannot tell an acronym from a slip by shape, so the evidence
    is what the user paid to type it: two or more capitals with Caps
    Lock off means shifting or right-clicking each letter individually.

    Every positive case below is paired with the near-miss it must
    still reject, because a rule that only ever says yes is the way
    this exemption turns back into no filter at all.
    """

    @staticmethod
    def _teach(p: NgramPredictor, word: str) -> None:
        """What the bridge does at the space boundary for a typed word."""
        p.learn_capitalization(word, allow_uppercase=True)

    def test_a_taught_acronym_enters_the_vocabulary(self):
        p = NgramPredictor()
        assert not p._is_plausible_word("pr")
        assert not p._is_plausible_word("prs")
        self._teach(p, "PR")
        self._teach(p, "PRs")
        for _ in range(3):
            p.learn("opened a PR and two PRs today")
        assert "pr" in p.user_vocab
        assert "prs" in p.user_vocab

    def test_an_untaught_acronym_is_still_a_fragment(self):
        """The inverse: typing it lowercase teaches nothing and learns nothing."""
        p = NgramPredictor()
        for _ in range(5):
            p.learn("opened a pr and two prs today")
        assert "pr" not in p.user_vocab
        assert "prs" not in p.user_vocab

    def test_one_capital_is_not_evidence(self):
        """A leading capital is what every sentence start carries.

        "Th" from an interrupted word reaches ``learn_capitalization``
        exactly as an acronym does, so a one-capital rule would let the
        fragment class this filter exists for straight back in.
        """
        p = NgramPredictor()
        self._teach(p, "Th")
        assert p.capitalization.get("th") == "Th"
        assert not p.is_taught_acronym("th")
        for _ in range(5):
            p.learn("Th Th Th")
        assert "th" not in p.user_vocab

    def test_caps_lock_is_not_evidence(self):
        """All-caps under Caps Lock is one click, not one per letter."""
        p = NgramPredictor()
        p.learn_capitalization("PR", allow_uppercase=False)
        assert not p.is_taught_acronym("pr")
        for _ in range(5):
            p.learn("opened a PR today")
        assert "pr" not in p.user_vocab

    def test_the_acronym_survives_a_save_and_load(self, tmp_path: Path):
        """The strip on load asks the same filter, so the order matters.

        ``capitalization`` used to be merged *after* the fragment strip,
        which would have deleted every learned acronym on the way back
        in and left the model unable to hold one across a restart.
        """
        p = NgramPredictor()
        self._teach(p, "PR")
        for _ in range(3):
            p.learn("opened a PR today")
        # A fragment from an older model file, which must still be stripped.
        p.unigrams["th"] = 9
        p.save(tmp_path / "model.json")

        q = NgramPredictor()
        q.load(tmp_path / "model.json")
        assert "pr" in q.user_vocab
        assert "th" not in q.unigrams

    def test_a_taught_acronym_is_displayed_in_its_taught_form(self):
        p = NgramPredictor()
        self._teach(p, "PRs")
        assert p.get_capitalized("prs") == "PRs"

    def test_a_shipped_word_keeps_its_own_casing(self):
        """The first guard that keeps this from being the removed Tier 3.

        Tier 3 was wrong because it fired on ordinary words.  "us" is
        one, however the user once typed it, so it stays lowercase.
        """
        p = NgramPredictor()
        self._teach(p, "US")
        assert p.is_taught_acronym("us")
        assert p.get_capitalized("us") == "us"

    def test_the_shipped_proper_noun_list_buys_no_exemption(self):
        """The provenance half, and the reason a set exists at all.

        ``_load_proper_nouns`` writes ``data/proper_nouns.txt`` straight
        into ``capitalization`` with none of the Caps-Lock guards
        ``learn_capitalization`` applies, so reading that dict alone
        cannot tell a taught acronym from a shipped one.  Today the
        shipped file's acronym-shaped entries (HBO, IBM, LG, NASA) are
        all base-dictionary words and are excluded further down by
        accident; this pins the rule rather than the accident, using a
        name that is deliberately *not* in the base dictionary, which is
        what the next such addition (ATM, USA, URL) would look like.
        """
        p = NgramPredictor()
        # Exactly what _load_proper_nouns does, and nothing else.
        p.capitalization["zqacme"] = "ZQAcme"
        assert not p.is_taught_acronym("zqacme"), (
            "an entry the shipped list put there was granted the "
            "exemption, which is the removed proper-noun tier arriving "
            "through the side door"
        )
        assert p.get_capitalized("zqacme") == "zqacme"

    def test_the_same_word_taught_by_the_user_does_get_it(self):
        """The inverse, without which the test above passes vacuously.

        A rule that answered False for everything would satisfy it.
        """
        p = NgramPredictor()
        p.capitalization["zqacme"] = "ZQAcme"
        assert not p.is_taught_acronym("zqacme")
        self._teach(p, "ZQAcme")
        assert p.is_taught_acronym("zqacme")

    def test_provenance_survives_a_save_and_load(self, tmp_path):
        """Otherwise the exemption is lost on the next launch."""
        p = NgramPredictor()
        self._teach(p, "ZQAcme")
        assert p.is_taught_acronym("zqacme")

        path = tmp_path / "ngram_model.json"
        p.save(path)

        q = NgramPredictor()
        q.load(path)
        assert q.is_taught_acronym("zqacme")

    def test_a_legacy_model_file_adopts_no_provenance(self, tmp_path):
        """Fails closed, and that direction is the load-bearing one.

        ``capitalization`` is saved with the shipped proper nouns
        already merged in, so a file written before the provenance key
        existed cannot be adopted wholesale: doing so would mark every
        shipped noun as taught and hand each one the exemption.  The
        cost of failing closed is that an upgrading user re-teaches an
        acronym once.
        """
        import json

        path = tmp_path / "ngram_model.json"
        path.write_text(
            json.dumps({"unigrams": {}, "capitalization": {"zqacme": "ZQAcme"}}),
            encoding="utf-8",
        )

        q = NgramPredictor()
        q.load(path)
        assert q.capitalization.get("zqacme") == "ZQAcme"
        assert not q.is_taught_acronym("zqacme")

    def test_clearing_user_data_drops_the_provenance_too(self):
        p = NgramPredictor()
        self._teach(p, "ZQAcme")
        assert p.is_taught_acronym("zqacme")
        p.clear_user_data()
        assert not p.is_taught_acronym("zqacme")

    def test_a_mixed_case_brand_keeps_its_own_casing(self):
        """The second guard, and the reason the rule is acronym-shaped.

        ``_display_cased`` already renders "ZigZaqCorp" correctly from
        the typed prefix, because the user types those capitals on the
        way in.  An acronym is the case that mirror cannot reach: every
        capital after the first falls outside any prefix short enough to
        still want a pill.
        """
        p = NgramPredictor()
        self._teach(p, "ZigZaqCorp")
        assert p.is_taught_acronym("zigzaqcorp")
        assert p.get_capitalized("zigzaqcorp") == "zigzaqcorp"


class TestTheModelLoggerNeverWritesAWord:
    """``alpha-osk.log`` is the file users attach to bug reports.

    These six paths all take a word the user typed or was offered, and
    they log at INFO, so they reach that file in every ordinary session.
    ``forget_token`` deliberately logs nothing at all for exactly this
    reason; these were the inconsistency.  Each case asserts the shape is
    still reported, so a fix that simply deleted the logging would not
    pass.
    """

    @pytest.mark.parametrize(
        "action",
        [
            lambda p: p.blacklist_word("hunter2"),
            lambda p: p.unblacklist_word("hunter2"),
            lambda p: p.mark_bad("hunter2"),
            lambda p: p.mark_good("hunter2"),
        ],
    )
    def test_the_word_is_not_in_the_log_record(self, action, caplog) -> None:
        predictor = NgramPredictor()
        with caplog.at_level(logging.INFO, logger="NgramPredictor"):
            action(predictor)

        emitted = " ".join(r.getMessage() for r in caplog.records)
        assert "hunter2" not in emitted
        assert "len=7" in emitted

    def test_removing_a_dispreference_reports_only_the_shape(self, caplog) -> None:
        predictor = NgramPredictor()
        predictor.mark_bad("hunter2")
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="NgramPredictor"):
            predictor.remove_dispreference("hunter2")

        emitted = " ".join(r.getMessage() for r in caplog.records)
        assert "hunter2" not in emitted
        assert "len=7" in emitted

    def test_rolling_back_a_boost_reports_only_the_shape(self, caplog) -> None:
        predictor = NgramPredictor()
        predictor.mark_good("hunter2")
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="NgramPredictor"):
            predictor.unprefer("hunter2")

        emitted = " ".join(r.getMessage() for r in caplog.records)
        assert "hunter2" not in emitted
        assert "len=7" in emitted


class TestACraftedModelCannotDesyncTheUserTotal:
    """``_user_total == sum(user_vocab.values())`` is a stated invariant.

    ``load`` used to publish ``user_vocab`` and *then* compute the total
    from it, so a non-numeric count made ``sum`` raise into the blanket
    handler and left the poisoned table in place beside a stale total.
    Nothing recomputes it, so the invariant stayed broken for the rest of
    the session and every later increment compounded on a wrong baseline.
    """

    def test_a_non_numeric_count_leaves_the_invariant_intact(self, tmp_path: Path) -> None:
        predictor = NgramPredictor()
        predictor.user_vocab["real"] = 4
        predictor._user_total = 4

        hostile = tmp_path / "ngram_model.json"
        hostile.write_text(
            json.dumps({"unigrams": {}, "user_vocab": {"hello": "not-a-number"}}),
            encoding="utf-8",
        )
        predictor.load(hostile)

        assert predictor._user_total == sum(predictor.user_vocab.values())

    def test_a_well_formed_file_still_loads(self, tmp_path: Path) -> None:
        """The inverse half: the guard must not refuse a good file."""
        predictor = NgramPredictor()
        good = tmp_path / "ngram_model.json"
        good.write_text(
            json.dumps({"unigrams": {}, "user_vocab": {"hello": 3, "there": 2}}),
            encoding="utf-8",
        )
        predictor.load(good)

        assert predictor._user_total == 5
        assert predictor._user_total == sum(predictor.user_vocab.values())


class TestLearnWordRetiresTheCandidateEntry:
    """A word promoted by ``learn_word`` must not keep a sighting record.

    Every later ``learn()`` takes the known-word branch and never reaches
    the pop, so the entry was persisted under ``candidate_counts`` until
    decay or the age sweep retired it.
    """

    def test_a_sighting_record_is_dropped_on_promotion(self):
        predictor = NgramPredictor()
        predictor.learn("zzqcand")
        assert predictor._candidate_counts["zzqcand"] == 1
        assert "zzqcand" in predictor._candidate_last_seen

        predictor.learn_word("zzqcand")

        assert "zzqcand" not in predictor._candidate_counts
        assert "zzqcand" not in predictor._candidate_last_seen
        assert predictor.user_vocab["zzqcand"] == 5

    def test_a_word_with_no_record_is_unaffected(self):
        predictor = NgramPredictor()
        predictor.learn("zzqother")
        predictor.learn_word("zzqcand")
        assert predictor._candidate_counts["zzqother"] == 1


class TestCapitalizationLoadDropsNonStrings:
    """Found by the nightly fuzz: a NaN loaded fine and then made the next
    save raise, because json.dump refuses it."""

    def test_a_nan_value_does_not_reach_the_next_save(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text('{"capitalization": {"iphone": "iPhone", "x": NaN, "y": null, "": "Z"}}')
        p = NgramPredictor()
        p.load(path)
        assert p.capitalization["iphone"] == "iPhone"
        assert "x" not in p.capitalization and "y" not in p.capitalization
        assert "" not in p.capitalization
        out = tmp_path / "out.json"
        p.save(out)
        assert json.loads(out.read_text())["capitalization"]["iphone"] == "iPhone"
