# Alpha-OSK Privacy

The short version: by default, **nothing leaves your computer**. Alpha-OSK predicts and learns entirely on your machine. Your typed text, vocabulary, keystroke history, and prediction model never touch a server.

Two optional features can send something, and both are off until you switch them on: **dictation** (below, which also covers its optional AI features) and **usage telemetry** (further down). Neither can be switched on by accident, and dictation additionally does nothing until you supply your own API key.

## Diagnostic log

Separately from telemetry, Alpha-OSK writes an operational log to `alpha-osk.log` in your config directory (`%APPDATA%\alpha-osk\` on Windows, `~/.config/alpha-osk/` on Linux). It's local only: nothing in it is ever uploaded, and it is not included in Data Backup exports. It rotates automatically (capped at 2 MB, keeping the 3 most recent files), so it can't grow without bound.

**Until this was fixed, the log recorded more than it should have.** Several logging call sites in `keyboard_bridge.py` wrote your actual typed text (up to 200 characters of in-progress context) to this file on every prediction tap, and did so even while privacy mode was paused. That defeated the point of privacy mode for anything written to disk. This is now fixed: those sites log lengths and booleans only (for example "42 chars of context," never the 42 characters themselves). Nothing the app writes at its normal logging level may contain anything you typed.

A second, narrower case was closed in September 2026. On Linux, when `xdotool` stalled or was missing, the log recorded the whole command the keyboard had handed it, and for typed text that command is the text; on macOS a chorded key the layout had no keycode for was logged by character. Both now record nothing about the key, and the first launch of the fixed build on those platforms deletes the old log files once, as the first fix did. Windows logs never held either record.

If you're attaching the log to a bug report, it's safe: it now contains only operational details like platform info, model load paths, and prediction-pipeline timing, never content. It also captures the full traceback when something crashes, which is what makes it worth attaching at all: the installed build runs without a console, so a crash otherwise leaves no trace anywhere. A traceback names files, functions and line numbers in Alpha-OSK's own code, not your text.

**To find it:** *Settings > Data & Privacy > Diagnostics* shows the path, with **Open Log Folder** and **Copy Path** beside it. Nothing sends it for you, and nothing asks to. Whether any of it leaves your machine is your decision, made by attaching the file to a report you chose to file.

Logs written *before* this fix could contain fragments of what you typed, so they are deleted for you. The first time you launch the fixed version, Alpha-OSK removes any existing `alpha-osk.log` and its rotated `.1` / `.2` / `.3` files, then notes in the new log how many it removed. This runs exactly once, so logs written after the fix are kept normally and you are not fighting the app to retain them. If you had copied an old log somewhere else (into a bug report, a support email, or a backup) that copy is outside our reach and is worth deleting yourself.

## Snippet auto-detection

Settings → Data & Privacy → Privacy has a toggle: **"Offer to save emails, phones and addresses"**. It is **on** by default. With it on, Alpha-OSK watches the text you type for something shaped like an email address, a phone number, or a street address, and when it sees one it offers to save it into Snippets so you can insert it with one tap instead of retyping it.

This is worth being precise about, because it means the keyboard is pattern-matching your typing for personal details:

- **It all happens on your machine.** The matching is a handful of regular expressions in `src/text_patterns.py`. Nothing is uploaded, and this is entirely separate from the telemetry toggle below.
- **Nothing is stored until you say so.** Detection produces an on-screen offer and nothing else. If you dismiss it, or ignore it until it fades after 8 seconds, nothing is written to disk. Only tapping **Save** writes anything.
- **It never runs while learning is paused.** In privacy mode, whether you paused it yourself with the title-bar Learning switch or a password field triggered it automatically, no detection happens at all. A password field cannot produce an offer, let alone a saved value.
- **It won't nag.** A value you dismissed is not offered again (Alpha-OSK remembers the last 64 it showed you, and forgets them all when you quit), and a value already in your snippets is never offered.
- **The offer goes away when your attention does.** Switching apps, clicking into a different field, or learning being paused all withdraw a pending offer rather than leaving it on screen. In particular, an offer raised just before you clicked into a password field cannot be saved afterwards.
- **It doesn't overwrite.** If the matching slot already holds a different value, saving appends a new one ("Email 2") rather than replacing what you had.
- **What you save is ordinary snippet data.** It goes into `snippets.json` in your config directory, the same file the Snippets editor writes, and it is included in Data Backup exports along with the rest of your snippets (see below).
- **Nothing detected is written to the log.** The log records that an offer was raised and how long the value was, never the value.

Turn the toggle off and no detection runs at all. Your existing snippets are untouched either way.

## Snippets and the clipboard

Tapping a snippet **copies it to the system clipboard**; it is not typed into the app. That is worth knowing, because the clipboard is shared with everything running on your machine, and clipboard managers, sync tools and some remote-desktop clients read it.

- **Alpha-OSK does not clear the clipboard afterwards.** Whatever you copied stays there until you or another app replaces it. If you have just copied something you would rather not leave lying around, copy something harmless over it.
- **Copying is not learning.** Nothing about a snippet you copy is added to your prediction model or counted anywhere, and the value is never written to the log.
- **It works while learning is paused.** Pausing learning stops Alpha-OSK studying your typing; it does not stop you putting your own address into a form.
- **Nothing leaves your machine.** The clipboard is local. If you have your operating system's clipboard sync turned on (Windows "Clipboard history across devices", for instance), that is your setting and it applies to everything you copy, not just Alpha-OSK.

## Numbers, phone numbers and email addresses in your suggestions

Alpha-OSK learns the words you type so it can suggest them back to you. It now does the same for a small set of things that are *not* words: your phone number, your zip code, a house number, an email address. These are among the most tedious things to type on a keyboard you drive with a mouse, and the word model literally cannot hold them (it throws away every digit and symbol before storing anything), so they lived in a blind spot where the keyboard could never help.

This is the same kind of learning that has always applied to words, and it is worth being just as precise about, because the shapes involved are more personal than "hello":

- **It all happens on your machine**, and it goes into the same prediction model file as everything else you type (`ngram_model.json` in your config directory). Nothing is uploaded, and this has no connection to the telemetry toggle below.
- **It never runs while learning is paused.** In privacy mode, whether you paused it yourself with the title-bar Learning switch or a password field triggered it automatically, nothing is learned and nothing is suggested. A PIN or a numeric password typed into a detected password field cannot enter the store.
- **Only shapes worth retyping are kept.** An email address, a phone number, and short numbers like a zip, a house number, an apartment number, a year, a version or an IP address.
- **Long runs of digits are refused outright.** Anything with more than eight digits that is not shaped like a phone number is rejected without further inspection: card numbers, account numbers, policy numbers and the like are never stored, and neither is a US Social Security number in any of its forms. This is a deliberately blunt rule. Trying to enumerate which kinds of long number are sensitive is a game you lose eventually, so the keyboard declines the whole category and accepts that it will occasionally fail to help with a legitimate one.
- **The rule is re-applied every time the model loads**, so if a future version tightens it, anything it now considers off-limits is dropped from your existing model rather than grandfathered in.
- **Nothing learned here is written to the log**, the same rule that applies to everything else you type.
- **It is capped and it forgets.** At most 2 000 entries are kept; beyond that the least-used fall off.
- **Clearing your learned data clears it too.** Settings → Your Language Model → Prediction Model → **Clear Learned Data** removes these along with your learned words.
- **It never reaches the dashboard.** Accepting one of these suggestions counts toward your keystrokes-saved total, but the value itself is deliberately kept out of the "Top Words" chart and out of `analytics.json`. You should not have to worry about your phone number appearing on a screen you might share.

When you type `@` in an email address, the keyboard also offers common domains (`gmail.com`, `outlook.com` and so on). Those are a built-in list, not something read from your machine; domains you have actually typed simply move ahead of them over time.

Because these live in your prediction model, they are included in a Data Backup export. See the export section below, which is worth reading before you put one of those files somewhere shared.

## What the keyboard notices about your screen

To predict the *next* word, Alpha-OSK keeps a short memory of the words you just typed. That memory has to be thrown away the moment you move to somewhere else, or the suggestions would describe a box you have already left, and tapping one would insert the wrong text where you are now. So the keyboard watches for four things, all of them locally, none of them recorded:

- **Which application is in front**, checked four times a second.
- **Which control has keyboard focus** inside that application, read through Windows accessibility (the same system that tells the keyboard when you are in a password box).
- **Where the text cursor is**, when the app publishes it. Many apps, browsers especially, publish nothing here.
- **Whether you clicked outside the keyboard**, checked twenty times a second. This is the backstop for browsers, where the two signals above often say nothing at all: clicking from one field to another on a web page is invisible to them, and used to leave stale suggestions behind.

Precisely what that last one reads: whether the left mouse button went down, and which program owns the window under the pointer. Not where you clicked, not what you clicked on, not what any other program is doing. If the answer is "the keyboard itself" it is ignored, which is what stops your own key taps from clearing your context. Nothing here is written to disk, put in the log, included in a Data Backup, or sent anywhere, and none of it depends on the telemetry toggle below. All four answers are used once and discarded.

Only the first works everywhere; the other three are Windows-only. On Linux and macOS the keyboard notices application switches but not moves inside a single window.

## Optional usage telemetry

Settings → Data & Privacy → Privacy has one toggle: **"Share anonymous usage stats"**. It is off by default. If you turn it on, Alpha-OSK sends a small weekly report so we can track total impact across the community (e.g. "X million keystrokes saved across Y users").

**The Windows installer asks the same question**, on its own page. That page shows you the whole message, field by field, with example numbers in it, and says what the numbers are for; the box on it is **ticked**, so clicking straight past accepts. Unticking it, which is one click, declines and changes nothing. Ticking it is the same consent as turning the toggle on, and it is applied the first time you launch the keyboard. Whichever you choose, the switch in Settings still governs it afterwards, and you can delete everything you have sent. A silent install, which is what an automatic update runs, never shows the page and never changes what you already chose.

There is one reason beyond curiosity to consider it. Alpha-OSK's word prediction is measured only against replayed text, and that measurement assumes a person who takes every suggestion the instant it appears. Nobody knows how much of it survives real use. These counters are the only evidence that exists at any scale. There is also a separate, much more involved **typing study**, with its own consent form, which you can read about at [alphaosk.com/study](https://alphaosk.com/study). It is a different thing from this toggle and agreeing to one is not agreeing to the other.

### What's in the report

Ten fields, sent once a week:

| Field | Example | What it is |
|-------|---------|------------|
| `anon_id` | `8f2a-4c1b-...` | A random ID generated when you first turn the toggle on. Not your username, email, or any system identifier. |
| `app_version` | `1.0.16` | Which version you're running. |
| `os` | `windows` | Your operating system (Windows, Linux or macOS). |
| `keystrokes` | `18523` | How many keys you've pressed total. |
| `words` | `3421` | How many words you've typed total. |
| `predictions` | `2671` | How many times you've clicked a suggestion. |
| `keystrokes_saved` | `10342` | How many keys the suggestions saved you. |
| `minutes` | `6366` | Total time spent typing. |
| `sessions` | `43` | How many times you've launched Alpha-OSK. |
| `prediction_offers` | `9210` | How many times we showed you suggestions. |

These are exactly the lifetime numbers shown on your Analytics dashboard. Nothing more.

### What's NOT in the report

- The text you typed. Ever. No words, no sentences, no fragments.
- Your vocabulary. The list of words you've taught Alpha-OSK never leaves your machine.
- Per-key data. We don't send which letters you press most, common typos, or anything per-keystroke.
- Per-session data. Only your running totals.
- Your IP address. Not logged on the server.
- Your machine. No hostname, MAC address, hardware ID, or operating-system install ID.
- Anything from typing into a password field. Privacy mode (the "Learning" switch in the title bar) blocks all tracking when a password field is focused, so password-field activity never enters the totals in the first place.

### Where the data goes

To a Cloudflare Worker that we control. The worker stores one row per `anon_id` (the latest report, replaced each week, no history kept) and exposes a public aggregate endpoint that returns the total across everyone. Individual rows are never exposed publicly.

### Opting out

Turn the toggle off in Settings → Data & Privacy → Privacy. Future weekly reports stop. Already-submitted data is **not** automatically deleted, your row in the database stays until either (a) you click "Delete my contributed data" in the same Settings section, or (b) you don't open Alpha-OSK for 365 days, after which the row is automatically removed.

If you opt back in later, you get a **new** `anon_id`. Your prior contribution and your new contribution cannot be linked. This is intentional.

### Reinstalling / clearing config

If you reinstall Alpha-OSK or delete `%APPDATA%\alpha-osk\` (Windows) or `~/.config/alpha-osk/` (Linux), you start fresh. New `anon_id`, lifetime counters back to zero. Your old row in the database becomes orphaned and gets cleaned up by the 365-day rule.

## Data export (backup / move to a new computer)

Settings → Data & Privacy → Data Backup lets you export your prediction model, lifetime analytics, and imported vocabulary packs to a single `.zip` file you can copy to a USB stick, cloud drive, or another machine. Importing that file on the new machine restores your state without a reinstall.

What the export contains:

- Your prediction model (`ngram_model.json`, `ppm_model.json`). As well as your vocabulary, `ngram_model.json` holds the structured tokens described above, so an email address or a phone number you have typed is in this file, and therefore in the export. The same "treat the `.zip` with care" advice below applies to it, not only to your snippets.
- Lifetime analytics (`analytics.json`, the counters shown on the dashboard).
- Your snippets (`snippets.json`), including anything you saved from a detection offer. These are quick-insert text you wrote or approved, so they are personal by nature: a name, an email address, a phone number, a mailing address. The export is a plain, unencrypted `.zip`, so treat the file you produce with the same care you would treat that information anywhere else, and think twice before putting it somewhere shared.
- Imported vocabulary packs (the folders under `packs/`).
- A manifest with the schema version, the Alpha-OSK version that wrote the file, an ISO-8601 UTC timestamp, and the list of files.

What the export does **not** contain:

- **Your telemetry contributor ID.** `telemetry.json` is intentionally excluded. Carrying the `anon_id` to a new machine would link your contributions across machines, which the "Opting out" section above promises won't happen. When you turn telemetry back on after import, the new machine generates a fresh `anon_id`.
- **Your dictation API keys.** `dictation.json` is intentionally excluded, for the same reason: an export is a file you carry between machines and hand around, which is the last place a credential belongs. Re-enter the keys on the new machine (see "Dictation" below).
- **Your dictation history.** The `dictation_history/` folder (recordings and transcripts of your last dictation runs, see "Dictation history" below) is intentionally excluded: it holds your voice.
- Settings (theme, layout, toggles, window size). Those live in the OS settings layer (Windows registry / Linux config) and are quick to reconfigure on the new machine.

Importing replaces your current data on that machine. Before any overwrite, Alpha-OSK saves your existing state as a timestamped **rescue export** in `<config>/exports/rescue-<timestamp>.zip` so you can roll back by importing that file.

## Dictation

**Off by default, and inert until you supply your own API key.** With it off, nothing on this page changes: no microphone is opened, no audio is captured, and no network connection is made.

When you switch it on and click the microphone in the suggestion bar, Alpha-OSK opens your microphone and streams the audio to **Deepgram** over an encrypted websocket, which transcribes it and sends the text back. That is what dictation is; there is no version of this feature that recognises speech without the audio going somewhere, short of shipping a local model, which is a different feature.

What is true about it:

- **Audio is streamed only while the microphone is on**, that is, between the click that starts a run and the click (or the silence timeout, or the length ceiling) that ends it. Nothing is sent at any other time. Audio is written to disk only by the local history described below, which you can switch off.
- **The microphone closes the moment a run ends.** It is not held open between runs.
- **What goes with the audio**: your Deepgram key, the model and language you chose, and the words you entered under *Settings > Dictation > Custom Words* (names, jargon and acronyms for Deepgram to listen for, sent with every run while the list is filled in), and nothing else. Not your learned vocabulary, not your prediction model, not your typed context, not an identifier of any kind. The only thing that identifies the request is your own Deepgram API key.
- **The transcript is not learned.** Dictated words update the on-screen context so the next suggestion is sensible, but they are not added to your vocabulary and are not written into your prediction model.
- **A finished dictation is copied to your system clipboard by default** (*Settings > Dictation > Copy Finished Dictation*, switchable off), so the words are one paste away if the app you were typing into did not take them. The clipboard is shared with everything running on your machine, and **Windows clipboard history, if you have it on, may keep the text** (and sync it across devices if you have turned that on). Alpha-OSK does not clear the clipboard afterwards. The copy is skipped while privacy mode is on.
- **Nothing about a run reaches the diagnostic log.** The log records that a phrase of N characters was inserted, never the phrase.
- **Dictation stops itself when a password field is focused.** If privacy mode turns on mid-run (automatically, because the caret landed on a password field, or because you tapped the Learning switch), the run is cancelled outright rather than allowed to finish: the connection is dropped and anything the service still owed is discarded rather than typed. Streaming a spoken password to a third party is the specific thing this prevents.
- **Your relationship for the audio is with Deepgram, not with us.** You use your own key and your own account; we neither see nor proxy the audio. Their handling of it is governed by their terms, which are worth reading if the content of what you dictate is sensitive.

### AI cleanup and Write with AI

Two further features are **off by default** and need a second key, your own **Anthropic** API key, in addition to the Deepgram key. With neither switched on, nothing below happens and Anthropic is never contacted.

- **AI cleanup** (*Settings > Dictation*): when it is on, the text of a dictation run, after Deepgram has transcribed it, is sent to Anthropic (Claude Haiku) to fix punctuation and recognition slips. The audio itself is not sent to Anthropic. If the request fails, the words are typed exactly as you said them.
- **Write with AI**: when it is on, you speak an instruction, and the transcript of that instruction (plus the optional description of your writing style you saved in Settings) is sent to Anthropic (Claude Sonnet), which writes a draft. The draft is shown for you to Insert, Copy or Discard; it is never typed on its own.
- **What goes with the text**: your Anthropic key, the dictation language and number-format setting, and the optional **How I Speak** note (*Settings > Dictation*, a description of your own speech such as names or habits, saved on this computer and sent with every cleanup, Reprocess and Write with AI request while it is filled in), and nothing else. Not your vocabulary, your prediction model or your typed context.
- **Reprocess** (*Settings > Dictation > History*): a button on a past dictation run that sends that run's **raw transcript** (never its audio) to Anthropic for cleanup again, and updates the entry with the result. It is a tap you make, it is only offered while AI cleanup is switched on, and it is refused while a password field is focused.
- **A focused password field cancels a run** here too: the in-flight request is aborted and nothing is typed.
- **Your relationship is with Anthropic, not with us.** You use your own key and your own account; we neither see nor proxy the request. Their handling is governed by their terms.

### Dictation history

By default (*Settings > Dictation > History*, switchable off) Alpha-OSK keeps your **recent dictation runs** on your own computer (up to a size you choose, 50 MB to 500 MB or no limit, oldest deleted first) so you can play one back, copy it, run cleanup on it again or delete it: the raw transcript, the final text, and a recording of the audio, in `dictation_history/` inside your config directory. Nothing in it leaves your computer on its own, and it is **excluded from Data Backup exports**. The one way any of it is sent anywhere is the **Reprocess** button described above, which sends that one entry's text (never the audio) to Anthropic when you tap it, and only while AI cleanup is on. Delete one entry or all of them from the same screen; turning the setting off stops new runs being kept. A run you cancel is not kept. If the connection to Deepgram fails before anything was transcribed, the recording (at least a second of it) is kept as an entry marked "Not transcribed", so you can play back what you said; it stays on your computer like any other entry.

### Your keys

Your API keys are stored in `dictation.json` in your config directory. On Windows it is encrypted with DPAPI, which ties it to your Windows account, so a copy of the file is useless on another machine or under another login. On Linux and macOS they are stored in plaintext with the file readable only by you. **They are deliberately excluded from Data Backup exports**, for the same reason the telemetry identifier is: an export is a file you carry between machines and hand around, which is the last place a credential should be. If you move to a new computer, re-enter the keys there.

## Federated learning

A separate planned feature (`roadmap/FEDERATED_LEARNING.md`) that would share *learning updates* across users to improve prediction quality for everyone. **Not yet implemented.** When it ships, it will be a separate opt-in toggle with its own clear explanation, distinct from this telemetry toggle. Federated learning never sends raw text either, but it sends more than telemetry does (n-gram statistical updates, with differential-privacy noise added). Worth understanding the trade-off separately before opting in.

## Auto-update

Alpha-OSK checks GitHub Releases on startup if "Check for updates on startup" is enabled in Settings → Data & Privacy → Updates. This sends an HTTPS request to GitHub for the latest release metadata. GitHub sees the request the same way it would see any unauthenticated HTTPS visit (your IP, your User-Agent, the URL). No Alpha-OSK identity is attached. This is unrelated to the telemetry toggle.

## Questions or concerns

Open an issue on the project repo. We'll respond.
