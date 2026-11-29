# A DAW hang where alpha-osk's focus probe may be the trigger

> **Status: open, research and testing needed.** Written 2026-11-28 from one crash dump on
> the maintainer's machine. Nothing here is reproduced yet. Machine-side record:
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
  its own daemon thread.
- `src/platform/password_detect.py`, `_WindowsUIADetector`: raw COM over ctypes,
  `CoInitializeEx(None, 0)` (MTA), one `GetFocusedElement` per poll, then `IsPassword` and
  `GetRuntimeId`. The element is released every read. No UIA event handlers. Connection and
  transaction timeouts are 250 ms (`_UIA_CONNECTION_TIMEOUT_MS`,
  `_UIA_TRANSACTION_TIMEOUT_MS`). `_foreground_unreachable` skips hung windows and our own.

No leak or held reference was found. The open question is **timing**: whether a 5 Hz
`GetFocusedElement` against a DAW's focused window opens connections often enough to meet a
plugin's `UiaDisconnectAllProviders` in the window where UIA deadlocks.

## Research questions

1. Does a `GetFocusedElement` from an MTA client open a new server-side channel in the target
   process each call, or reuse one per process or per window? What closes it?
2. Is the `AddChannel_AnyThread` versus `DisconnectAllReadWriteChannels` deadlock a known
   UIAutomationCore issue? Search Microsoft Q&A, the Windows accessibility forums and other
   assistive-tech projects (NVDA issues mentioning `UiaDisconnectAllProviders` are a good
   start).
3. Why does a plugin call `UiaDisconnectAllProviders` on window close at all? Check whether
   JUCE's Windows accessibility code does it on editor teardown (unverified), and if so
   which JUCE versions.
4. How do other UIA clients (NVDA, Windows Voice Access, other on-screen keyboards) track
   focus: polling or event handlers? Does any of them document this hang?

## Tests

The repro opens windows and may hang a test process, so run it **only when the maintainer
asks**, never in CI or alongside other tests, and never against a real DAW session with
unsaved work.

1. **Minimal repro.** A small test app that is a UIA provider (a JUCE plugin host, or a
   window with a raw `IRawElementProviderSimple`) and calls `UiaDisconnectAllProviders` on
   close, in a loop: open, focus, close, about 1000 times. Run it with no client, then with
   alpha-osk's probe at 0.2 s, then with a standalone 0.02 s poller to make the race likely.
   Record the hangs per 1000 closes for each. A watchdog kills the test app after 5 s stuck.
2. **On the real rig.** With BigSky loaded in Live, open and close its window 50 times with
   alpha-osk running, then 50 with alpha-osk quit. Save the Set first. Two hangs ever seen
   means this is a weak test; the repro above is the real one.
3. **Each mitigation below** gets the repro's numbers before and after.

## Candidate mitigations, untested

- **Skip the probe while a DAW is in front.** Match the foreground process against a short
  list (`Ableton Live*.exe`, `Reaper.exe`, `FL64.exe`, `bitwig*.exe`, ...). Cheapest; loses
  password detection in a DAW, which rarely has a password field. Needed before the Octavium
  music view lands, since that plan keeps the DAW focused while the user plays
  (`docs/roadmap/OCTAVIUM_INTEGRATION.md`).
- **Ask only when focus changes.** Use a `SetWinEventHook` for `EVENT_SYSTEM_FOREGROUND` and
  `EVENT_OBJECT_FOCUS`, already used elsewhere in `windows_window.py`, instead of polling, so
  a stable focus costs no UIA traffic.
- **Back off after a window is destroyed.** Skip polls for a moment after
  `EVENT_OBJECT_DESTROY` on a top-level window in the foreground process.
