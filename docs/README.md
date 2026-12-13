# Alpha-OSK Documentation

The canonical reference is the [white paper](WHITEPAPER.md). User-facing privacy lives in [`PRIVACY.md`](PRIVACY.md). Everything else is grouped into four buckets below.

For the codebase orientation that pairs with these docs, read [`CLAUDE.md`](../CLAUDE.md) at the repo root.

---

## Top-level

- [`WHITEPAPER.md`](WHITEPAPER.md): the canonical reference paper. Architecture, prediction stack, privacy and security model, and the open work. Read this if you want one document that explains the whole system.
- [`PRIVACY.md`](PRIVACY.md): user-facing data policy. What's stored locally, what (optionally) leaves your machine, and how to delete contributed data.
- [`SECURITY-EXCEPTIONS.md`](SECURITY-EXCEPTIONS.md): automated security findings that were reviewed and knowingly skipped, with the trigger for revisiting each one (moved from the repo root).

## `architecture/`: how the running system works

Active design docs for the engine, the platform abstraction, and the user-facing extensibility surfaces. Edit when the code in that area changes.

- [`architecture/HYBRID_MERGING.md`](architecture/HYBRID_MERGING.md): how the n-gram and fuzzy predictors are combined (PPM's word candidates are out of the merge), the four merge strategies, capitalisation pipeline, validation.
- [`architecture/PPM.md`](architecture/PPM.md): variable-order character model with PPMD escape, used for next-character prediction inside a partial word. PPM is still trained but has been out of the prediction merge since 2026-09-03.
- [`architecture/FUZZY_RECOGNITION.md`](architecture/FUZZY_RECOGNITION.md): spatial error correction, tunable constants, the relationship to SymSpell.
- [`architecture/PREDICTION_NOTES.md`](architecture/PREDICTION_NOTES.md): the "unified system" framing across the predictors, fragment filter and repetition gate, autocorrect thresholds, reinforcement and backspace-as-negative-signal, the structured-token store for numbers and email addresses, prioritised future work.
- [`architecture/PLATFORM_ARCHITECTURE.md`](architecture/PLATFORM_ARCHITECTURE.md): cross-platform abstraction details (key synthesis, password-field detection, config paths).
- [`architecture/COMPACT_VIEW.md`](architecture/COMPACT_VIEW.md): the denser 13x4 keyboard for small screens, its measurements, and the layer model behind `?123`.
- [`architecture/MODULAR_LAYOUTS.md`](architecture/MODULAR_LAYOUTS.md): custom keyboard layouts inspired by Octavium / Nimbus.
- [`architecture/UIA_TARGETS.md`](architecture/UIA_TARGETS.md): the switch-scanning contract. How an external scanner finds the keyboard through Windows UI Automation, the target ids, stale-prediction safety, minimizing and restoring without taking focus, and what was verified and how.
- [`architecture/DICTATION.md`](architecture/DICTATION.md): voice input. The Qt-only audio and websocket stack, the five-state run model, optional AI cleanup and Write with AI through Claude, dictation history, where the API keys live, and why privacy mode cancels a run outright.
- [`architecture/GAMEPAD.md`](architecture/GAMEPAD.md): the virtual game controller's backend. The ViGEmBus client, the press and latch rules, the worker thread that owns the pad, and why no test may reach a real bus. No UI uses it yet.
- [`architecture/MODIFIERS_AND_CASING.md`](architecture/MODIFIERS_AND_CASING.md): sticky modifiers, Caps Lock versus Shift, pill casing and pill widths.
- [`architecture/TEXT_PATTERNS.md`](architecture/TEXT_PATTERNS.md): intelligent spacing, snippet auto-detection and structured tokens (numbers, phones, email domains).
- [`architecture/SNIPPETS.md`](architecture/SNIPPETS.md): the Snippets window and its store.
- [`architecture/SYMBOLS_WINDOW.md`](architecture/SYMBOLS_WINDOW.md): the Symbols & Emoji window.
- [`architecture/FUNCTION_KEYS.md`](architecture/FUNCTION_KEYS.md): F13-F24 and programmable function keys.
- [`architecture/CONTEXT_RESET.md`](architecture/CONTEXT_RESET.md): clearing stale typing context when focus or the caret moves.
- [`architecture/KEY_COLOURS.md`](architecture/KEY_COLOURS.md): the role-based Key Colours schemes and their contrast guarantees.
- [`architecture/LAYOUT_GEOMETRY.md`](architecture/LAYOUT_GEOMETRY.md): flush rows, shared section height and dead space between keys.
- [`architecture/WINDOW_CHROME.md`](architecture/WINDOW_CHROME.md): window corners, taskbar button, title-bar menu, Move mode, snapping and stepping aside for notifications.
- [`architecture/USER_DATA.md`](architecture/USER_DATA.md): where user data lives, the diagnostic log and the installer's registry handling.
- [`architecture/NGRAM_SEEDS.md`](architecture/NGRAM_SEEDS.md): the n-gram seed data.
- [`architecture/BACKEND_PARITY.md`](architecture/BACKEND_PARITY.md): what the Python and C++ backends each implement, and the cross-backend conformance harness.
- [`architecture/GOTCHAS.md`](architecture/GOTCHAS.md): the implementation traps and invariants. Read before touching keystroke synthesis, the prediction context buffers, window flags, or the build pipeline.
- [`architecture/LONG_PRESS_ALTERNATES.md`](architecture/LONG_PRESS_ALTERNATES.md): long-press accent picker design (deferred; rationale in the doc).
- [`architecture/EXTRA_BUTTONS.md`](architecture/EXTRA_BUTTONS.md): brainstorm of beyond-keyboard button options.
- [`architecture/TELEMETRY.md`](architecture/TELEMETRY.md): opt-in usage-stats pipeline (payload schema, anon_id lifecycle, backend, deployment workflow).
- [`architecture/STRUCTURAL_REVIEW.md`](architecture/STRUCTURAL_REVIEW.md): whole-repository structural review at v1.2.2 (1 September 2026), its recommended sequence, and the live status table of what landed (#55 to #62).

## `build/`: packaging, signing, releases, updates

Per-platform build pipelines and the auto-update path. Edit when the release process or platform handling changes.

- [`build/WINDOWS.md`](build/WINDOWS.md): Windows build, EV signing, NSIS installer, release checklist, troubleshooting.
- [`build/LINUX.md`](build/LINUX.md): Linux build pipeline, AppImage internals, troubleshooting.
- [`build/MACOS.md`](build/MACOS.md): macOS port plan, phase breakdown, TCC and SEI specifics.
- [`build/AUTO_UPDATE.md`](build/AUTO_UPDATE.md): auto-update flow, threat model, signature verification, and the relauncher spawn (why it needs `CREATE_NO_WINDOW` on top of detaching, and why no test may reach it).
- [`build/BRANDING.md`](build/BRANDING.md): asset regeneration (icons, installer images).
- [`build/RELEASE.md`](build/RELEASE.md): release artefacts, the clickwrap EULA, dependency lockfile + SBOM, CVE scanning.
- [`build/CI.md`](build/CI.md): the pre-push gate and CI, why the suite shards on two axes, and the rules a new test has to respect.

## `roadmap/`: planned, not-yet-built

Forward-looking design docs and active launch planning. Convert entries into `architecture/` or `build/` once they ship.

- [`roadmap/ROADMAP.md`](roadmap/ROADMAP.md): the feature roadmap (moved from the repo root).
- [`roadmap/IDEAS.md`](roadmap/IDEAS.md): unscheduled ideas (moved from the repo root).
- [`roadmap/LAUNCH_PLAN.md`](roadmap/LAUNCH_PLAN.md): release prep checklist.
- [`roadmap/launch_tasks.csv`](roadmap/launch_tasks.csv): structured task tracking.
- [`roadmap/FEDERATED_LEARNING.md`](roadmap/FEDERATED_LEARNING.md): federated-learning roadmap (separate from §5.6 telemetry; not yet implemented).
- [`roadmap/ECOSYSTEM.md`](roadmap/ECOSYSTEM.md): four-tool adaptive-input platform (Alpha-OSK + MacroVox + Octavium + Nimbus).
- [`roadmap/NIMBUS_INTEGRATION.md`](roadmap/NIMBUS_INTEGRATION.md): exploration of incorporating Nimbus (recommendation: a gamepad panel on Nimbus's pad-bus client, not an embed; undecided).
- [`roadmap/MACROVOX_INTEGRATION.md`](roadmap/MACROVOX_INTEGRATION.md): voice-dictation integration plan (history; MacroVox's AI features are now native in Alpha-OSK).
- [`roadmap/DOCUMENT_IMPORT.md`](roadmap/DOCUMENT_IMPORT.md): import-from-document feature spec.
- [`roadmap/dictation-speaking-indicator.html`](roadmap/dictation-speaking-indicator.html): the five candidate "the mic hears you" animations, side by side with simulated speech (open locally). B, level bars, shipped 2026-10-24; kept as the record of what was rejected. Uses the vendored [`roadmap/alex-style/`](roadmap/alex-style/README.md) tokens.

## `research/`: background, philosophy, audits, brainstorms

Reference material that informed the design but isn't a living spec. Useful for context; not authoritative for current behaviour.

- [`research/AAC_BENCHMARK_EVIDENCE.md`](research/AAC_BENCHMARK_EVIDENCE.md): source audit of Will Wade's AAC dataset and correction work, limits of the existing pointer-learning evidence, metric definitions and a staged benchmark plan.

- [`research/PHILOSOPHY.md`](research/PHILOSOPHY.md): what the project believes and why, plus what it changed its mind about. The "why" layer behind the whitepaper's "what".
- [`research/USER_PERSPECTIVE.md`](research/USER_PERSPECTIVE.md): user-lens framing of the project.
- [`research/DESIGN.md`](research/DESIGN.md): early overall design notes.
- [`research/INNOVATION_SOURCES.md`](research/INNOVATION_SOURCES.md): index of innovations drawn from Dasher, Gboard, LatinIME, Presage, etc.
- [`research/TECHNICAL_INNOVATIONS.md`](research/TECHNICAL_INNOVATIONS.md): deep dive into the Dasher Project innovations.
- [`research/MOBILE_KEYBOARD_INNOVATIONS.md`](research/MOBILE_KEYBOARD_INNOVATIONS.md): deep dive into the Gboard / SwiftKey approaches.
- [`research/VOCABULARY_MEMORY.md`](research/VOCABULARY_MEMORY.md): vocabulary memory measurements, Gboard's published decoder designs, and compact-index options.
- [`research/LEARNING_IMPROVEMENTS.md`](research/LEARNING_IMPROVEMENTS.md): exploration of learning-loop changes.
- [`research/PREDICTION_OPTIONS.md`](research/PREDICTION_OPTIONS.md): exploration of prediction-stack options.
- [`research/TRAINING_DATA_STRATEGY.md`](research/TRAINING_DATA_STRATEGY.md): training-data sourcing strategy.
- [`research/STRATEGIC_OPPORTUNITIES.md`](research/STRATEGIC_OPPORTUNITIES.md): strategic positioning notes.
- [`research/UIA_DISCONNECT_DEADLOCK.md`](research/UIA_DISCONNECT_DEADLOCK.md): open: a DAW hang (Ableton Live closing a plugin window) where the focus probe's UIA polling may be the trigger. The plugin half is a JUCE bug fixed in 9.0.1; our half is likely but unproven. Findings, a measurement, a test plan, and the options with the two that were chosen.
- [`research/SECURITY_AUDIT.md`](research/SECURITY_AUDIT.md): the security-audit record: the April and August 2026 passes and the September 2026 follow-up, each finding with its fix, plus the candidates that were verified and declined.
- [`research/ARCHITECTURE_REVIEW_2026-09-10.md`](research/ARCHITECTURE_REVIEW_2026-09-10.md): dated architecture assessment of v1.4.1 plus the unmerged #108. A confirmed typed-content leak in the Linux platform layer's error logging, fixed since in #120 with the purge the fix needed, false-success reports in the release build and snippet persistence, and prioritised recommendations for input failure contracts, transactional restore, interaction and settings ownership, and responsiveness.
- [`research/LLM_ONBOARDING.md`](research/LLM_ONBOARDING.md): early AI-onboarding doc (largely superseded by [`../CLAUDE.md`](../CLAUDE.md)).
- [`research/LLM_ONBOARDING_TEMPLATE.md`](research/LLM_ONBOARDING_TEMPLATE.md): template for the above.
- [`research/CONSTELLATION_INTEGRATION_GUIDE.md`](research/CONSTELLATION_INTEGRATION_GUIDE.md): Constellation cross-project integration guide.
- [`research/SLIDES_WORKFLOW.md`](research/SLIDES_WORKFLOW.md): presentation/slides workflow.
- [`research/EXTERNAL_SWITCH_SCANNING.md`](research/EXTERNAL_SWITCH_SCANNING.md): the research proposal for external switch-scanning support that preceded [`architecture/UIA_TARGETS.md`](architecture/UIA_TARGETS.md), the implemented and measured contract.

---

## When to put a doc where

- **Top-level docs** (`WHITEPAPER.md`, `PRIVACY.md`): user-facing or canonical-reference. Anything an end user or external reviewer should see without drilling.
- **`architecture/`**: a live system that's currently shipping. The code in `src/` should match what the doc says.
- **`build/`**: anything specific to producing a release artefact or shipping it to users.
- **`roadmap/`**: designed but not yet implemented. Move out of `roadmap/` once it ships.
- **`research/`**: written to inform a decision (or capture an audit) but not the source of truth for current behaviour.
