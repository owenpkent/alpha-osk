# A DAW hang where alpha-osk's focus probe may be the trigger

> **Status: open. The plugin half is explained, alpha-osk's half is not.** Written 2026-11-28
> from one crash dump on the maintainer's machine, desk-researched the same day, first
> measurement 2026-11-29. The hang itself is not reproduced. One mitigation is implemented
> ahead of the repro, in PR #269 (no UI Automation into a process with JUCE loaded): **it is
> in no release until that PR merges and a version carrying it ships**, so a hang on a
> released build says nothing about it. A second mitigation was built twice and withdrawn.
> See *Decision*. Machine-side record:
> `homelab-audio/docs/operations/troubleshooting.md`, "Live freezes and Windows closes it".

## What happened

On 2026-11-28 Ableton Live 12.4.16 stopped answering input. Windows did not flag it as hung
(`IsHungAppWindow` false, `Responding` true, idle CPU). A full dump was taken with ProcDump
`-ma` and read with cdb (WinDbg 1.2611). Two threads in Live were waiting on each other:

- **Main thread.** Closing the Strymon BigSky 1.3.2 plugin window (`DefWindowProc`,
  `WM_SYSCOMMAND`) reached BigSky, which called `UIAutomationCore!UiaDisconnectAllProviders`,
  which waited in `OverlappedIOManager::DisconnectAllReadWriteChannels` /
  `CoWaitForMultipleHandles`. A COM modal loop keeps pumping messages, which is why Windows
  never saw a hang.
- **Live's UIA I/O thread** (`OverlappedIOManager::StaticIoThreadProc`) was blocked in
  `AddChannel_AnyThread`, under `AddReadWriteChannel` and
  `ChannelBasedServerConnectionManager::OnEventSignal`: it was accepting a **new** UIA client
  connection at the same moment.

The same machine had an earlier, undumped Live hang on 2026-11-23 with BigSky open.

## Why alpha-osk is a suspect

The dump does not name the client that connected. alpha-osk is the UIA client most likely to
be connecting at any given moment. Running UIA clients at the time were alpha-osk, TabTip
and TextInputHost.

What the code shows (read 2026-11-28 on `main`, after 2.0.0):

- `src/platform/focus_probe.py`: `FocusProbe` polls every `DEFAULT_INTERVAL_S = 0.2` s on
  its own daemon thread, **unconditionally**: nothing skips a tick because the foreground
  window is unchanged. A keystroke adds a read on demand when the stored one is over 50 ms
  old (`keyboard_bridge.py::_check_password_field_sync`).
- `src/platform/password_detect.py`, `_WindowsUIADetector`: raw COM over ctypes,
  `CoInitializeEx(None, 0)` (MTA), and three cross-process calls per read:
  `GetFocusedElement`, `GetRuntimeId`, `GetCurrentPropertyValue(IsPassword)`. The element is
  released every read. No UIA event handlers. Connection and transaction timeouts are 250 ms
  (`_UIA_CONNECTION_TIMEOUT_MS`, `_UIA_TRANSACTION_TIMEOUT_MS`). `_foreground_unreachable`
  (the name in the revision examined; the fix renamed it `_window_unreachable`)
  skips hung windows and our own, and nothing else: the probe path has no per-process list.
- This is the only UIA client code in `src/`. The caret poll is `GetGUIThreadInfo`, not UIA.

No leak or held reference was found. The open question is **timing**: whether a 5 Hz
`GetFocusedElement` against a DAW's focused window opens connections often enough to meet a
plugin's `UiaDisconnectAllProviders` in the window where UIA deadlocks. (Measured since: a
poll opens no connection, it reuses a standing one. The question becomes what happens to
that connection during the disconnect. See *Measured 2026-11-29*.)

## What the research found (2026-11-28)

Each line says how it is known: **read** (primary source read), **observed** (on the
maintainer's machine), or **reasoned** (inference, unproven).

### The plugin side is a JUCE bug, fixed upstream in JUCE 9.0.1

- **Observed.** BigSky 1.3.2 is built on JUCE 8.0.8: the installed binary carries the string
  `JUCE v8.0.8` and the import names `UiaDisconnectProvider`, `UiaDisconnectAllProviders`,
  `UiaClientsAreListening`.
- **Read** (JUCE source and history, `juce-framework/JUCE`):

  | JUCE | When a plugin calls `UiaDisconnectAllProviders` |
  |------|--------------------------------------------------|
  | 6.1.0 to 6.1.5 | Whenever the last accessibility handler in the module is destroyed, so on every editor close (`~AccessibilityNativeImpl`, `if (providerCount == 0)`). |
  | 6.1.6 to 9.0.0 | That call is limited to standalone apps (commit `54ea55325f`, 2022-02-24: "fixes a crash in Reaper when closing a plugin window with ALT + F4"). `~WindowsUIAWrapper()` still calls it with no guard; that object is a `DeletedAtShutdown` singleton, so the call moves to JUCE's GUI shutdown in that module. |
  | 9.0.1 and later | Never. The guard moved into `disconnectAllProviders()` itself (commit `2e51802c4b`, 2026-07-24): "It's almost certainly a bad idea to call this in a plugin, since the host (or other plugins) may still be using their own providers." |

  The fix is not in 9.0.0, nor in 8.0.9 to 8.0.15 (checked tag by tag). The 8.0.16 and 8.0.17
  security tags were not checked.
- **Reasoned.** In 8.0.8 the only path a plugin has to the call is the singleton's destructor.
  Why a window close reached it in BigSky is not established: the BigSky frames in the dump
  have no symbols.
- **Read.** The call is process-wide by design. Microsoft's remarks: "A provider application
  should use this function to release UI Automation resources before shutting down." A plugin
  calling it tears down the host's providers and every other plugin's.
- **Observed.** The exposure is wide, not one plugin. Of the VST3 binaries installed on the
  rig, 44 carry the `UiaDisconnectAllProviders` name. Of those that also carry a JUCE version
  string, **none is at 9.0.1**: they run from 6.1.2 (the every-editor-close era) to 8.0.16,
  and they include OK Studio's own dev builds, at 8.0.8. The name being compiled in does not
  prove the call is reached.
- **Searched.** Among plugin frameworks only JUCE has the call: a code search of iPlug2,
  VSTGUI and DPF finds none.

### The UI Automation side is undocumented

- **Read.** Microsoft's page for `UiaDisconnectAllProviders` warns about `SendMessage`
  (`RPC_E_CANTCALLOUT_ININPUTSYNCCALL`, because "releasing a provider is typically an outbound
  COM call") and about answering a re-entrant `WM_GETOBJECT` with the provider being
  disconnected. It says nothing about a client connecting during the call.
  <https://learn.microsoft.com/en-us/windows/win32/api/uiautomationcoreapi/nf-uiautomationcoreapi-uiadisconnectallproviders>
- **Read.** One field report of the same family, unanswered: an app on Windows Server 2022
  (build 20348) "stuck on UiaDisconnectProvider". No cause, no fix.
  <https://learn.microsoft.com/en-us/answers/questions/1918471/app-freezes-when-logging-on-to-second-terminal-wit>
- **Nothing found** naming this deadlock in the NVDA, Chromium, Firefox, Qt, WPF, Electron,
  Flutter or Windows Terminal trackers, and nothing public on `OverlappedIOManager` or
  `ChannelBasedServerConnectionManager`. Question 1 below cannot be answered from documents.
- **Observed.** UIA's transport is a named pipe in the provider process,
  `\\.\pipe\UIA_PIPE_<provider pid>_<hex>`. Ten existed when listed, for ten different
  processes, one instance each.
- **Read.** NVDA is event-driven: `AddFocusChangedEventHandler`, with `CoalesceEvents` and
  `ConnectionRecoveryBehavior` enabled, and `GetFocusedElement` only as a one-off fetch
  (`source/UIAHandler/__init__.py`). How Narrator, Voice Access, TabTip, TextInputHost and
  other on-screen keyboards track focus was not found.

### Measured 2026-11-29: the probe reused one connection to Chrome

Two read-only measurements on the maintainer's machine, alpha-osk 2.0.0 running as usual.
Neither involved Live or a JUCE plugin.

- **Process Monitor, 15 s, every process.** All UIA pipe traffic in the capture was
  alpha-osk talking to the app in front (Chrome): 38 bursts in 7.7 s, one per 200 to 216 ms,
  each seven writes and three reads on the same pipe. **No process opened a UIA pipe during
  the capture**, though opens of other pipes were recorded, so they would have shown.
  TabTip and TextInputHost were running and touched no UIA pipe.
- **Pipe list sampled every 16 ms for 20 s** with VS Code in front (about 100 polls): the
  set of ten pipes and their instance counts never changed.

What this establishes: **during the capture, a poll did not open a channel**. alpha-osk
reused one connection to Chrome for the 7.7 s it was observed.

What it does not establish, and is a hypothesis only:

- **That our connection outlives the app's time in front.** Pipes existed for nine processes
  that were not in front, but the pipe list never says who the client is, and a server pipe
  instance can stay available while disconnected. Whether alpha-osk kept its own connection
  across a foreground switch was not observed.
- **Whether our next contact with Live would be a first connection or a reconnect.** Live had
  been running for minutes with no UIA pipe at all, which fits a channel created on first
  contact, and nothing more.

A passive follow-up would settle both: correlate alpha-osk's client handle, the provider's
pid, and pipe opens and closes across a foreground switch. Other limits: one short capture,
a Chromium provider rather than JUCE's, and no window was closed during it.

### What follows from it (reasoned, not measured)

1. **The cause is the plugin's call; any UIA client can be the other half.** TabTip and
   TextInputHost run on every Windows 11 machine. Silencing alpha-osk in a DAW removes one
   suspect, it does not make the hang impossible. In the capture above, though, alpha-osk
   was the only process using UI Automation at all.
2. **The new connection in the dump may be a reconnect.** In the capture a poll opened nothing
   while its connection stood, so the `AddChannel` on Live's I/O thread was either a client's
   first contact with Live or a client whose connection had just been cut.
   `UiaDisconnectAllProviders` cuts every connection, and JUCE also disconnects each provider
   as its component is destroyed. A client that asks again within moments would come straight
   back in, and a polling client always asks again soon. How soon is the poll interval **plus
   the read before it**: the loop reads, then waits 200 ms. Against Chrome that came to 200 to
   216 ms between reads; against a provider that takes 317 ms to answer (Thunderbird has been
   measured at that) it is over 500 ms. There is no fixed 200 ms deadline.
3. **Closing a window is a focus change.** A client that reads on a focus event reads at the
   very moment a plugin tears down. A timer poll is uncorrelated with it: if the unsafe window
   is `W` ms and reads start every `T` ms (the interval plus the read time, so about 200 for a
   fast provider and more for a slow one), a poll lands in it about `W / T` of the time. So
   "ask only when focus changes" could raise our own odds unless the read is delayed.
4. **A list of DAW names is a guess.** JUCE plugins also load in video editors, OBS,
   notation programs and standalone hosts.

## Research questions

1. Does a `GetFocusedElement` from an MTA client open a new server-side channel in the target
   process each call, or reuse one per process or per window? What closes it?
   **Measured for one app over 7.7 s: reused by every call.** Not documented anywhere found.
   What closes it, and whether it survives the app leaving the foreground, are unknown.
2. Is the `AddChannel_AnyThread` versus `DisconnectAllReadWriteChannels` deadlock a known
   UIAutomationCore issue? **No public report found.** One unanswered hang in
   `UiaDisconnectProvider`, and JUCE's two commits, which treat the call as unsafe in a plugin
   without naming a deadlock.
3. Why does a plugin call `UiaDisconnectAllProviders` on window close at all?
   **Answered: JUCE before 9.0.1**, see the table above.
4. How do other UIA clients track focus? **NVDA: events.** The rest unknown. None documents
   this hang.

Still open: which client connected (the dump may say, *Tests* 2), and which BigSky path
reached the call.

## Tests

Anything here that opens a window, needs elevation or may hang a process runs **only when
the maintainer asks**, never in CI or alongside other tests, and never against a real DAW
session with unsaved work.

1. **Who connects, and how often.** Reuse was observed against Chrome on 2026-11-29, see
   *Measured*. **Still to do, against Live**, while a JUCE plugin window is opened and
   closed a few times, Set saved. Two questions, and they need different tools:
   - *Does Live's UIA pipe disappear at a close, and when does the next one appear?* The
     pipe list answers this and needs no elevation, but it gives endpoints and timing only.
   - *Which process opens the next connection, and how soon?* Only a process-attributed
     record answers this: Process Monitor's opens on that pipe by client process, or
     alpha-osk's own client handle correlated with the provider's pid. A pipe appearing in
     the list never names its client, so the pipe list alone leaves the question about
     alpha-osk open.

   That tests the reconnect reading directly. It is the trigger itself, so it can hang Live.
2. **Read the existing dump again.** The I/O thread blocked in `AddChannel_AnyThread` is
   holding the connection being added; the pipe instance or its handle may name the client
   process. Untested whether that is recoverable post-mortem.
3. **Minimal repro.** A small test app that is a UIA provider (a JUCE plugin host, or a
   window with a raw `IRawElementProviderSimple`) and calls `UiaDisconnectAllProviders` on
   close, in a loop: open, focus, close, about 1000 times. Run it with no client, then with
   alpha-osk's probe at 0.2 s, then with a standalone 0.02 s poller to make the race likely,
   then with a client that reads on a focus event, at 0 ms and at 300 ms delay (the third
   point under *What follows from it*). Record the hangs per 1000 closes for each. A watchdog
   kills the test app after 5 s stuck.
4. **On the real rig.** With BigSky loaded in Live, open and close its window 50 times with
   alpha-osk running, then 50 with alpha-osk quit. Save the Set first. Two hangs ever seen
   means this is a weak test; the repro above is the real one.
5. **Each option below** gets the repro's numbers before and after.

## Options

B was built and then widened; C was built twice and withdrawn. See *Decision*. A to C stand
alone and can be combined; D to G are recorded so they are not rediscovered.

**A. Get the plugins fixed.** Report to Strymon with the specifics: BigSky 1.3.2 ships JUCE
8.0.8, and JUCE commit `2e51802c4b` (in 9.0.1) stops a plugin calling
`UiaDisconnectAllProviders`. Rebuild OK Studio's own plugins on 9.0.1 or later, or cherry-pick
the commit. The only option that fixes the hang for every UIA client. Costs a message and a
wait; does nothing for the other 40-odd plugins on the rig.

**B. The probe stays off UI Automation in audio hosts.** On the probe thread, classify the
foreground exe (`keyboard_bridge.py::_owning_exe_name` is Qt-free and safe to call there)
against a short list (`Ableton Live*.exe`, `reaper.exe`, `FL64.exe`, `bitwig*.exe`, ...) and
use the Win32 detector (`EM_GETPASSWORDCHAR`, no UIA channel) for those windows instead of
going blind. Small and reversible. Loses UIA password detection in a DAW (a plugin's licence
dialog drawn by JUCE would not be seen; the manual Learning switch still works) and the
focused-element reset there (the foreground, caret, click, Tab and nav resets remain). Limits:
the list is a guess (point 4 above), and it protects only against alpha-osk. Needed before the
Octavium music view lands, since that plan keeps the DAW focused while the user plays
(`docs/roadmap/OCTAVIUM_INTEGRATION.md`).

**C. Read only when something changed, and not straight away.** The probe thread checks the
foreground window and its focused child with `GetGUIThreadInfo` (in-process, no UIA) every
tick, and makes the UIA read only when that pair changed, about 300 ms after the change, plus
a slow heartbeat (2 s or so) for focus that moves inside one window, as it does in a web
page. The keystroke path keeps asking on demand, so a password field is still caught before
its first character is learned. Covers every host with no list and cuts UIA traffic to every
app. If the reconnect reading is right, its value is the delay and the quiet between
changes: a cut connection is no longer re-made by the very next poll. Costs: the privacy
indicator and the focused-element reset can lag by a heartbeat for in-window moves, which
touches the timing in `CONTEXT_RESET.md`; and typing still reads at keystroke rate. Wants the
repro's numbers first. **As first built it cost more than that**, see *Decision*.

**D. Hold off after a window in the foreground process is destroyed.** `ShellPopupYielder`'s
WinEvent hook already receives `EVENT_OBJECT_DESTROY` to `EVENT_OBJECT_HIDE` for every
process; it could tell the probe to skip reads for 300 ms. It narrows the race and cannot
close it: the event is delivered out of context, after the fact, and JUCE 8's call comes
at module shutdown, which no window event announces. Weaker than C, which gets the same delay
for free.

**E. Switch to a UIA focus-changed event handler, as NVDA does.** Recorded as a poor fit.
It registers alpha-osk as a listener in every provider process and it reads exactly when a
window closes (point 3 above).

**F. Back off when a read fails.** If our connection to an app is cut, stay away from that
app for a second or two instead of asking again on the next tick. It aims straight at the
reconnect, but it is unknown whether UIA reports the cut to the client or reconnects
silently inside the call. Small; unproven until the repro shows the cut is visible.

**G. Slow the poll to 1 Hz everywhere.** One constant. The odds of a read landing in the
unsafe window fall about fivefold, and the privacy indicator and the focused-element reset
lag by up to a second. A crude version of C.

**Not an option yet: dropping the connection to an app that left the foreground.** If our
connections do stand after an app leaves the foreground (unverified, see *Measured*), they
are what a disconnect has to tear down. Whether a client can close one (releasing and
re-creating the automation object, perhaps) is untested.

## Decision (2026-11-29)

The maintainer chose **B and C together**, ahead of the repro: B makes Live and the other
listed hosts certain, C lowers the odds in every other app that loads these plugins. C also
wakes the probe on an outside click and on a context reset, so a focus move made with the
pointer is still read within about half a second and the heartbeat only has to cover moves
nothing announced. A (the report to Strymon) goes out alongside. D, E and G are not built;
F waits for the repro. The Live half of test 1 and the repro are still worth running: they
are what would show whether the reconnect reading is right.

### C was built twice and withdrawn (2026-11-29, PR #270, closed)

Do not rebuild it without reading this.

- **First build:** the probe read only on a signature change, a note from the bridge, or a
  2 s heartbeat. Review found that the 5 Hz poll was what several paths relied on: a pill
  tapped after focus moved to another field of the same window was applied to the new
  field's text, dictation could start in a password field before privacy mode caught up, and
  an editor that re-identified its node later than the settle time lost the word in progress.
- **Second build:** quiet only while the keyboard was idle (awake while the pointer was over
  it, for 1.5 s after our own keystroke, and during dictation), with a fresh read before a
  pill tap or a dictation start. Review found the same class again, now at **activation from
  idle**: a tap that arrives with no hover first (a touch, a scanner, a jumped pointer) acts
  before a slow provider can answer. A word typed into a password field was learned and
  counted, dictation started on a stale reading, and a stale pill overwrote another field.

The cause is structural. Any quiet period leaves the first action after it on a stale
reading for as long as the provider takes to answer, and the answer can take longer than the
tap. Closing that needs a "focus not yet confirmed" state that suppresses learning and
analytics, refuses dictation and refuses pills until a reading lands: a lot of new machinery
in the password-handling path, against a mechanism that is still unproven. The maintainer
withdrew C rather than build it.

### What replaced it: skip every process that has JUCE loaded (in PR #269)

B's weakness was the list of names. The hazard is narrower than "audio host": it is JUCE
before 9.0.1 inside the process. JUCE names its window classes `JUCE_` plus hex digits in
every version checked (6.1.2, 7.0.12, 8.0.8, 9.0.1), for its component windows and for the
hidden top-level message window each module instance creates. So the probe now also skips
UI Automation for any foreground process that owns a window of such a class, found with
`EnumWindows` / `EnumChildWindows` alone. That covers video editors, OBS and unlisted DAWs
with no list, changes nothing for apps without JUCE, and opens no handle to the process
(listing its loaded modules would need memory-read access, which anti-cheat software in
games can object to). The cost is the one B already pays, and it is partial: the classic
Win32 check (`EM_GETPASSWORDCHAR`) still runs in those processes, so a standard masked edit
still turns privacy mode on. What is lost is a control that reports its password state only
through UI Automation, such as one a plugin draws itself.
