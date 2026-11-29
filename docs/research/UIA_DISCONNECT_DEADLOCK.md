# A DAW hang where alpha-osk's focus probe may be the trigger

> **Status: open. The plugin half is explained, alpha-osk's half is not.** Written 2026-11-28
> from one crash dump on the maintainer's machine, desk-researched the same day. Nothing here
> is reproduced yet, and no fix is chosen: see *Options*. Machine-side record:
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
  skips hung windows and our own, and nothing else: the probe path has no per-process list.
- This is the only UIA client code in `src/`. The caret poll is `GetGUIThreadInfo`, not UIA.

No leak or held reference was found. The open question is **timing**: whether a 5 Hz
`GetFocusedElement` against a DAW's focused window opens connections often enough to meet a
plugin's `UiaDisconnectAllProviders` in the window where UIA deadlocks.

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
- **Observed.** Each provider process owns one named pipe, `\\.\pipe\UIA_PIPE_<pid>_<hex>`
  (ten pipes for ten processes when listed). A client connection is then an instance of that
  pipe, which fits `AddChannel` running once per connection. Whether one `GetFocusedElement`
  opens a new instance or reuses the last is still unknown, but it is now **measurable**
  without a repro (see *Tests*, 1).
- **Read.** NVDA is event-driven: `AddFocusChangedEventHandler`, with `CoalesceEvents` and
  `ConnectionRecoveryBehavior` enabled, and `GetFocusedElement` only as a one-off fetch
  (`source/UIAHandler/__init__.py`). How Narrator, Voice Access, TabTip, TextInputHost and
  other on-screen keyboards track focus was not found.

### What follows from it (reasoned, not measured)

1. **The cause is the plugin's call; any UIA client can be the other half.** TabTip and
   TextInputHost run on every Windows 11 machine. Silencing alpha-osk in a DAW removes one
   suspect, it does not make the hang impossible.
2. **Closing a window is a focus change.** A client that reads on a focus event reads at the
   very moment a plugin tears down. A timer poll is uncorrelated with it: if the unsafe window
   is `W` ms and every poll opens a channel, a 200 ms poll lands in it about `W / 200` of the
   time. So the event-driven clients are at least as likely a culprit as our poll, and
   "ask only when focus changes" could raise our own odds unless the read is delayed.
3. **A list of DAW names is a guess.** JUCE plugins also load in video editors, OBS,
   notation programs and standalone hosts.

## Research questions

1. Does a `GetFocusedElement` from an MTA client open a new server-side channel in the target
   process each call, or reuse one per process or per window? What closes it?
   **Not documented anywhere found; measure it (*Tests*, 1).**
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

1. **Who connects to Live, and how often.** No hang risk; do this first. Process Monitor,
   filtered to paths containing `UIA_PIPE_<Live's pid>`, for a minute with Live in front and
   a JUCE plugin window focused, then across a few opens and closes of that window (Set
   saved). Count the opens per client process. It answers question 1 (one open per poll, or
   one per session), and shows which clients connect at the moment of a close.
2. **Read the existing dump again.** The I/O thread blocked in `AddChannel_AnyThread` is
   holding the connection being added; the pipe instance or its handle may name the client
   process. Untested whether that is recoverable post-mortem.
3. **Minimal repro.** A small test app that is a UIA provider (a JUCE plugin host, or a
   window with a raw `IRawElementProviderSimple`) and calls `UiaDisconnectAllProviders` on
   close, in a loop: open, focus, close, about 1000 times. Run it with no client, then with
   alpha-osk's probe at 0.2 s, then with a standalone 0.02 s poller to make the race likely,
   then with a client that reads on a focus event, at 0 ms and at 300 ms delay (the second
   point under *What follows from it*). Record the hangs per 1000 closes for each. A watchdog
   kills the test app after 5 s stuck.
4. **On the real rig.** With BigSky loaded in Live, open and close its window 50 times with
   alpha-osk running, then 50 with alpha-osk quit. Save the Set first. Two hangs ever seen
   means this is a weak test; the repro above is the real one.
5. **Each option below** gets the repro's numbers before and after.

## Options

None is chosen. A to C stand alone and can be combined; D and E are recorded so they are
not rediscovered.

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
the list is a guess (point 3 above), and it protects only against alpha-osk. Needed before the
Octavium music view lands, since that plan keeps the DAW focused while the user plays
(`docs/roadmap/OCTAVIUM_INTEGRATION.md`).

**C. Read only when something changed, and not straight away.** The probe thread checks the
foreground window and its focused child with `GetGUIThreadInfo` (in-process, no UIA) every
tick, and makes the UIA read only when that pair changed, about 300 ms after the change, plus
a slow heartbeat (2 s or so) for focus that moves inside one window, as it does in a web
page. The keystroke path keeps asking on demand, so a password field is still caught before
its first character is learned. Covers every host with no list and cuts UIA traffic to every
app. Costs: the privacy indicator and the focused-element reset can lag by a heartbeat for
in-window moves, which touches the timing in `CONTEXT_RESET.md`; and typing still reads at
keystroke rate. Wants the repro's numbers first.

**D. Hold off after a window in the foreground process is destroyed.** `ShellPopupYielder`'s
WinEvent hook already receives `EVENT_OBJECT_DESTROY` to `EVENT_OBJECT_HIDE` for every
process; it could tell the probe to skip reads for 300 ms. It narrows the race and cannot
close it: the event is delivered out of context, after the fact, and JUCE 8's call comes
at module shutdown, which no window event announces. Weaker than C, which gets the same delay
for free.

**E. Switch to a UIA focus-changed event handler, as NVDA does.** Recorded as a poor fit.
It registers alpha-osk as a listener in every provider process (a standing connection for
`UiaDisconnectAllProviders` to tear down, where today there may be none between polls) and
it reads exactly when a window closes (point 2 above).

## Recommendation

A at once, since it is the real fix and costs one message. Test 1 next: ten minutes, no hang
risk, and it decides whether alpha-osk opens a channel per poll at all. Then B, as insurance
for the maintainer's own rig and ahead of Octavium; if the hang returns with B in place, that
is itself evidence for TabTip or TextInputHost. C only with repro numbers behind it.
