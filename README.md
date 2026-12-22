# JMAK - Windows Agent — AI Agent that drives your PC

A local AI agent that controls your Windows PC like a human would. It reads the
screen, clicks, types, launches apps, reads files, sends messages, runs shell
commands — and asks for confirmation before doing anything that can't be undone.

**Windows only.** This build runs natively on the PC — there is no Termux, no
Android, no ADB, no root, and no helper CLI to install. Everything is done
through Windows itself: **Win32** (`user32` / `kernel32` through `ctypes`),
**UI Automation**, **Windows.Media.Ocr**, **Windows PowerShell**, **SAPI**
(`System.Speech`), **netsh**, **taskkill** and the **WinRT** radio/screen APIs.

It is the Windows counterpart of JMAK 2.3 (macOS): the agent loop, prompts,
memory, providers, planning, subagents, Strategy Mode, the journal and the
trading desk are **unchanged** — only the platform layer was converted, and
**MetaTrader 5 is connected the native Windows way** (see
[🔌 MT5 auto-setup](#-mt5-auto-setup--the-windows-way) — MT5 and the
`MetaTrader5` package are both native on Windows, so the MCP server runs
directly on the terminal, no Wine).

> Every macOS primitive has a 1:1 Windows replacement and the tool registry is
> byte-for-byte the same 81 tools. `python jmak_supervisor.py` proves it — see
> [Supervisor](#-supervisor).


## Installation

```bat
cd Jmak-Windows

python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Nothing else is needed: the Win32 layer, UI Automation, the OCR engine, SAPI
speech, PowerShell and netsh all ship with Windows. Two optional extras:

```bat
pip install uiautomation                  :: faster accessibility tree (PowerShell fallback otherwise)
pip install pywebview pythonnet           :: JMAK's own window (WebView2) — otherwise the browser is used
```

```
app.py            entry point, web UI, HTTP server, native window launcher
ptt.py            hold-to-talk: Windows Speech Recognition / Whisper + global hotkey
jmak_launcher.py  frozen (.exe) entry point — logs to %LOCALAPPDATA%\JMAK\logs
JMAK.spec         PyInstaller recipe for dist\JMAK\JMAK.exe
brain.py          prompts, memory, providers, agent loop, subagents
tools.py          Windows tool implementations (WindowsDevice), plugins, MCP, storage
voice.py          speech-to-text, text-to-speech (SAPI), voice-only summarising
strategy.py       Strategy Mode (step-gated playbooks) + the journal
desk.py           trading desk — signals, risk manager, profit target, RUN/STOP loop
mt5locate.py      finds MetaTrader 5 (native Windows install + terminal64.exe)
mt5auto.py        installs / registers / connects the MT5 MCP server (native Windows)
jmak_supervisor.py  parity audit: tools · routing · logic · no macOS residue
run.bat           double-click launcher
README.md         this file
```

Run it: `python app.py` and open <http://127.0.0.1:8791>.
Or double-click `run.bat`.

---

## Requirements

- **Windows 10 or newer** (64-bit; developed for Windows 10/11).
- **Python 3.8+** (64-bit).
- **Windows PowerShell 5.1** — ships with Windows; used by `shell`, the OCR
  engine, SAPI speech, Core Audio volume, notifications and the WinRT
  radio/brightness APIs.
- **Microsoft Edge WebView2 runtime** (already on Windows 10 2004+ / Windows 11)
  — only for JMAK's own window; without pywebview + pythonnet JMAK opens in
  your default browser instead.
- **No permissions, no TCC, no accessibility grants.** UI Automation and Win32
  input work for any normal user process.
- **MetaTrader 5 for Windows** (optional, for the trading side) — the normal
  `terminal64.exe` install.

### Permissions

Windows needs **no permission toggles** — unlike macOS there is no Accessibility
or Screen Recording grant to switch on:

| Capability | How it works on Windows | Permission |
| --- | --- | --- |
| Mouse + keyboard | Win32 `SendInput`-style `user32` (`SetCursorPos`, `mouse_event`, `keybd_event`) | — |
| Accessibility tree | UI Automation (`uiautomation` package, else PowerShell `UIAutomationClient`) | — |
| Screenshots | `PIL.ImageGrab` → `System.Drawing.CopyFromScreen` fallback | — |
| OCR (`read_screen`) | `Windows.Media.Ocr` (WinRT, built in) | — |
| Notifications | `System.Windows.Forms.NotifyIcon` balloon tip | — |
| Speech (`tts_speak`) | SAPI — `System.Speech.Synthesis.SpeechSynthesizer` | — |
| Volume / brightness | Core Audio COM (`_PS_AUDIO_SCRIPT`), WMI `WmiMonitorBrightness` | — |
| Wi-Fi / power | `netsh wlan`, `Windows.Devices.Radios`, `shutdown.exe` | UAC for radio toggle |

The web UI shows a badge (`Ready ✓`) because the device layer is available.
Click the device bar to see what JMAK uses on this PC.

---

## Running

```bat
python app.py                        :: JMAK opens in its OWN native window (no browser tab)
python app.py --browser              :: old behaviour: open in the default browser
python app.py --port 8791            :: pick a port
python app.py --no-browser           :: don't open a browser (implied by the native window)
python app.py --headless --input "list the files in %%USERPROFILE%%\Downloads"
python app.py --selftest             :: offline self-test, no API key needed
```

Flags: `--native` (default), `--browser`, `--no-native`, `--port`, `--no-browser`,
`--no-shortcut`, `--headless --agent <name> --input "..."`, `--selftest`.

### The native Windows app

`dist\JMAK\JMAK.exe` is a double-clickable app built with PyInstaller — **no
console window, no browser tab**: JMAK gets its own window (pywebview /
WebView2 through pythonnet).

```bat
pyinstaller --noconfirm --clean JMAK.spec     :: rebuild dist\JMAK\JMAK.exe
dist\JMAK\JMAK.exe                            :: run it
```

Nothing to grant: there is no permission dialog to answer. If pywebview or
pythonnet is missing, `python app.py` simply opens the UI in your default
browser (`os.startfile`).

Logs: `%LOCALAPPDATA%\JMAK\logs\jmak.log`.

---

## 🎙 Hold-to-talk (push-to-talk)

Press and hold the **🎙 Hold to talk** button in the message bar (or the
push-to-talk key), speak, and let go — the microphone closes on release and
your sentence becomes text.

| Setting (Settings → 🎙 Hold-to-talk) | What it does |
| --- | --- |
| **Hold-to-talk button** | shows/hides the 🎙 button in the message bar |
| **Send the message automatically when I release the button** | **on** → the transcript is sent to the agent the instant you let go. **off** → the transcript is dropped into the message box so you can edit it before pressing Send |
| **Push-to-talk key** | any key or combo — `Alt+F8` (default), `Ctrl+Shift+Space`, `F13`, `Win+D` … Press **🎯 Set key** and hit the combination. It is a *system-wide* key: it works while you are in any other app, and it is not swallowed, so it still types normally elsewhere. **✕ Clear** removes it |

How it works

* **Native window** → the recording is done by `ptt.py` with **Windows Speech
  Recognition**: a hidden Windows PowerShell child hosts
  `System.Speech.Recognition.SpeechRecognitionEngine` with `DictationGrammar`
  on the default capture device — the dictation engine that ships with
  Windows (no API key, no network, no permission dialog). Every recognised
  phrase is streamed back and becomes the live partial transcript. If the
  engine is unavailable and an OpenAI/Groq key is configured, it falls back to
  **Whisper** (`/audio/transcriptions`).
* **Browser tab** (`--browser`) → the page uses the browser's own
  `SpeechRecognition`, exactly like before.
* **The global key** is a real **Win32 low-level keyboard hook**
  (`SetWindowsHookEx` / `WH_KEYBOARD_LL`, installed by `pynput`), matched on the
  Windows **virtual-key code** + held modifiers, so `ctrl+shift+d` /
  `alt+f8` / `f13` work whatever app has focus.
* State lives in `ptt.py`; the UI both polls `/api/ptt/state` and receives
  pushes (through `window.evaluate_js`), so a hold started from another app
  still updates the window instantly.

Endpoints: `GET /api/ptt/state`, `POST /api/ptt/down`, `POST /api/ptt/up`,
`POST /api/ptt/cancel`.

---

## What it can do on Windows

| Area | Tools | Windows implementation |
| --- | --- | --- |
| Shell | `shell` | Windows PowerShell (`powershell -EncodedCommand`, UTF-8) |
| Screen | `screenshot`, `see_screen`, `read_screen`, `screen_size` | `PIL.ImageGrab(all_screens=True)` → `System.Drawing.CopyFromScreen`; `Windows.Media.Ocr`; `GetSystemMetrics` |
| Screen tree | `ui_dump`, `find_element`, `click_text`, `click_element`, `wait_for_element` | UI Automation tree of the foreground window (`uiautomation` → PowerShell `UIAutomationClient`) |
| Input | `tap`, `swipe`, `scroll`, `long_press`, `type_text`, `press_key` | `user32.SetCursorPos` / `mouse_event` / `keybd_event`; unicode via clipboard paste, `ctrl+c` combos, Windows VK codes |
| Apps | `launch_app`, `list_apps`, `force_stop`, `install_app`, `uninstall_app`, `clear_app_data` | Start-Menu `.lnk` + `os.startfile`, Uninstall registry keys, `taskkill` / `CloseMainWindow`, `Add-AppxPackage`, `%LOCALAPPDATA%` |
| Messages | `send_sms`, `send_whatsapp`, `send_email`, `call_number` | `sms:` / `https://wa.me` / `mailto:` / `tel:` through `os.startfile` (ShellExecute) |
| Clipboard | `clipboard_get`, `clipboard_set`, `share_text` | Win32 clipboard (`OpenClipboard` / `SetClipboardData`, CF_UNICODETEXT) |
| Notify / speech | `notify`, `toast`, `tts_speak` | `NotifyIcon` balloon tip; SAPI `SpeechSynthesizer` |
| System | `volume_set`, `brightness_get`/`_set`, `wifi_toggle`, `airplane_toggle`, `reboot`, `lock_screen`, `wake_screen` | Core Audio COM, WMI `WmiMonitorBrightness`, WinRT `Radio`, `shutdown.exe`, `LockWorkStation` |
| Info | `device_info`, `battery_status`, `wifi_status` | `winreg` (Windows version / build / model), `GetSystemPowerStatus`, `netsh wlan show interfaces` |
| Files / web | `read_file`, `write_file`, `list_dir`, `search_files`, `web_search`, `web_fetch`, `http_request`, `open_url` | Python `os` / `requests` (unchanged); `os.startfile` for URLs |
| Agent | `plan_task`, `update_step`, `get_plan`, `ask_user`, `task_complete`, `spawn_subagent`, `spawn_subagent_batch`, `recall_similar_tasks`, `schedule_*`, `wait`, `write_plugin`, `reload_plugins`, attachments, charts, `open_app_connector` | unchanged in-process logic |
| Trading | `journal_note`, `journal_read`, the desk + MT5 MCP tools | `strategy.py` / `desk.py` (unchanged) + native Windows MetaTrader 5 |

### Tools that are NOT available on Windows (honest no-ops)

Three tools have no Windows equivalent; calling them returns a clear message
instead of pretending:

`unlock_screen` (Windows will not let a script type the password/PIN at the
lock screen), `vibrate` (no vibration hardware), and the Android-only ADB
endpoints (`/api/pair`, `/api/connect` return an explanatory error).
`wifi_toggle` / `airplane_toggle` use the WinRT radio API and need access to
the radio service — they say so when Windows refuses.

---

## Features

- **AI BRAIN IMPROVEMENTS** — learns successful tool sequences and reuses them.
- **File attachments** — attach files; the agent can read or view them.
- **Plugins / MCP** — import, edit, delete plugins; add MCP servers; a README
  icon in the Plugins tab explains how to build plugins.
- **Subagents** — in long-term mode the agent can spawn subagents with their own
  context windows (sequentially or in parallel).
- **Adaptive thinking & effort controls** — auto / low / medium / high.
- **Interactive visualizations & app connectors** — charts, mermaid diagrams,
  inline HTML widgets, built-in mini-apps.
- **Continue button** — resume a run that was cut off.
- **Voice** — speech-to-text (browser Web Speech API, or Windows Speech
  Recognition in the native window), text-to-speech, language picker, and voice-only summarising
  of long replies.
- **🎙 Hold-to-talk** — press & hold (button or a global key that works from
  any app), release to finish; optional auto-send on release; editable key
  mapping (see the section above).
- **Round limits** — normal and long-term max rounds in Settings.
- **🎯 Strategy Mode** — your own ordered playbook the agent must follow step
  by step, with evidence; no step can be skipped (see below).
- **📓 Journal** — every strategy step, run outcome and note, recorded
  automatically and readable in the Journal panel.

---

---

## 🎯 Strategy Mode + 📓 Journal  *(ported from JMAK 2.4)*

The trading app's **Strategy Mode** is a *step-gated playbook*: the desk only
acts when every step of the user's plan is satisfied, in order. That is now
the PC agent's strategy feature.

**A strategy is an ordered list of steps you write.** Each step has

| field | meaning |
| --- | --- |
| **text** | what must be done — e.g. *"Create the folder Reports on the Desktop"* |
| **done when** | optional — the proof that the step is really finished |
| **enabled** | switch a step off without deleting it |

Open **🎯** in the header to build one: **＋ Add step**, edit any step,
**↑ / ↓** to reorder, **✕ delete**, then **💾 Save strategy** and
**▶ Activate this strategy**. One strategy is active at a time.

### While a strategy is ACTIVE — the hard gate

1. The steps are injected into the system prompt as an **ordered plan**, and
   the agent is told it is a hard gate, not a suggestion.
2. The agent is given three extra tools: `strategy_status`,
   `strategy_step_done(step_id, evidence)`, `strategy_step_fail(step_id, reason)`.
3. **Step N cannot be completed before step N-1.** `strategy_step_done(2, …)`
   while step 1 is pending is *refused* — exactly like a skipped step in the
   trading playbook.
4. **Evidence is required — and it must be REAL.** Marking a step done with no
   evidence is refused, and so is evidence that does not quote a *successful*
   tool output from this run (the loop records every `ok=True` tool result;
   errors are never recorded, because quoting a failure proves nothing). So if
   a step cannot be done, the only honest option left to the agent is
   `strategy_step_fail`.
5. **The run cannot finish early.** `task_complete` — and a text-only final
   answer — is rejected with a `STRATEGY GATE` message naming the next step,
   whatever the supervisor switches say.
6. A step that **fails** blocks the strategy: the run ends **INCOMPLETE**
   and says which step failed and why. It can be retried and proved later.
7. Pressing **Continue** resumes the same run where it stopped; a new task
   starts the strategy again from step 1.

With **no strategy active** none of this happens: `begin_run()` returns
`None`, no extra tools, no prompt block, no gate — the agent behaves exactly
as it did before this feature existed.

### 📓 Journal

Every transition is appended to `~/.jmak/journal.jsonl` as one JSON object per
line — the same idea as the per-mode journal in the trading app:

```
strategy_saved / strategy_activated / run_started /
step_done / step_failed / run_completed / run_incomplete /
task_completed / task_incomplete / note
```

Open **📓** in the header to read it, filter it (**All · Runs · Steps ·
Notes · Strategy**), add a note, or clear it. The agent can write to it too
(`journal_note` / `journal_read`).

### HTTP API (used by the UI)

| method | path | body | does |
| --- | --- | --- | --- |
| GET | `/api/strategies` | — | strategies, active id, last run, strategy journal |
| POST | `/api/strategies/save` | `{id?, name, description, steps:[{text, done_when, enabled}]}` | create / update |
| POST | `/api/strategies/activate` | `{id}` (`""` = deactivate) | activate / deactivate |
| POST | `/api/strategies/delete` | `{id}` | delete |
| GET | `/api/journal?limit=&kind=` | — | journal entries, newest first |
| POST | `/api/journal/add` | `{text}` | add a note |
| POST | `/api/journal/clear` | — | truncate the journal |

### Tests

```bash
python3 tests/test_strategy.py
```

52 tests — the store, the step gate (a skip is refused, evidence is
required and must quote a real tool output, a failed step blocks completion),
the journal, the brain wiring,
a scripted agentic loop where a model that tries to call `task_complete`
early is pushed back, and the HTTP endpoints. `python app.py --selftest`
also checks the gate (section `[14]`).

---

## 📡 Trading desk — signal terminal · risk manager · profit target  *(2.2.0)*

Inside 🎯 Strategy Mode there are now five tabs: **📋 Steps · 🛡 Risk ·
🎯 Target & Run · 📡 Signal terminal · 🔌 MT5**.

### 📡 Signal terminal

Every trade the agent takes is posted **the moment MetaTrader answers** —
entry, lots, SL, TP, R:R and the ticket number. Refused orders appear in red
with the reason. Signals live in `.jmak\signals.jsonl` (append-only) and are
copied into the journal (`signal_posted` / `signal_rejected`).

| what the agent did | what the terminal shows |
| --- | --- |
| `mcp_place_market_order` | `🟢 BUY EURUSD 0.01 lot @1.0682 #880001` |
| `mcp_modify_position` | `🛠 modify #880001 SL 1.06286 TP 1.07888` |
| `mcp_close_position` | `⛔ close #880001` |
| the gate refused it | `🔴 BUY EURUSD 0.01 lot — RISK BLOCK — …` |

### 🛡 Risk manager — enforced, not advice

`desk.check_order()` runs **before** an MT5 order tool can reach the server.
An opening order that breaks a limit is refused and the refusal names the
rule (and, for size, the correct lot). Modifying a stop or closing a position
is **never** blocked — that is how risk is reduced.

| setting | what it enforces |
| --- | --- |
| Entry mode / Entry offset % | `market` at price, or a `limit` about N% away |
| Stop loss % / Take profit % | SL and TP distance from the entry price |
| Risk per trade % | (entry − stop) × lot × contract value ≤ this % of equity; a bigger lot is refused with the right size |
| Min R:R | reward : risk |
| Max open trades | read from the live `get_all_positions` |
| Max trades / day · / hour | counted from the signal ledger |
| Cooldown (min) | after a trade |
| Daily loss stop % · Max drawdown % | from the day's start equity / the equity peak |
| Max lot | hard lot cap |
| Require SL / Require TP | a pending order must carry both |

`mcp_place_market_order()` has no stop-loss argument, so the prompt makes the
model call `mcp_modify_position` immediately after — and that call is what the
signal terminal shows next.

### 🎯 Profit target + RUN NOW / STOP

Set a target (% of equity or a cash amount), an optional trade cap (0 = none)
and an optional loss cap. **▶ RUN NOW** hands the *active strategy* to the
agent, waits for that run to finish, re-reads the account and fires the next
run — trade after trade — until:

* the profit target is reached (`TARGET REACHED +5.02%`),
* the loss cap, daily-loss stop or drawdown stop fires,
* the trade cap is reached, or
* **■ STOP** is pressed (stops the loop *and* cancels the run in flight).

With no cap it keeps going until you stop it. The message sent each round is
`desk.run_message()` — the strategy steps in order, the risk numbers and
"place exactly ONE trade, or none if the steps are not aligned".

### 🔌 MT5 auto-setup — the Windows way

MetaTrader 5 on Windows is a normal native program: `terminal64.exe`, and the
PyPI `MetaTrader5` package it needs ships **win_amd64 wheels** — so the MCP
server runs with the same Python that runs JMAK, directly against the terminal.
There is no Wine bottle, no second interpreter and no shell wrapper.

On start-up (background thread) JMAK:

1. **finds MetaTrader 5** — the usual install folders
   (`%ProgramFiles%\MetaTrader 5`, `%APPDATA%\MetaQuotes\Terminal\*\terminal64.exe`,
   the registry `App Paths`, and a bounded walk for `terminal64.exe` /
   `terminal.exe`), then hands over the native `C:\…\terminal64.exe` path
   (`mt5locate.py` → `mcp_terminal()`);
2. **installs the MCP server** — checks whether `metatrader_mcp` is importable
   and runs `python -m pip install metatrader-mcp-server` when it is missing;
3. **registers it** in `%USERPROFILE%\.jmak\mcp_servers.json` as `metatrader`,
   pointing at the `metatrader-mcp-server` executable with
   `--path C:\…\terminal64.exe`; the credentials go in the server's `env` block
   (the file is written 0600). A server someone else registered by hand is
   never clobbered;
4. **connects** — calls `get_account_info`; if the terminal is not running it
   launches `terminal64.exe` and retries;
5. **prewarms** — the first spawn costs a few seconds (Python + the terminal
   login), every call after that is milliseconds. The prewarm runs at start-up
   (and `RUN NOW` re-warms if the process ever died), so the first order of a
   session never pays the cold start. `tools/list` is cached for 30 s and one
   spawn lock prevents two threads starting two servers.

The 🔌 MT5 panel shows the state (`connected` / `needs_login` / `no_terminal` /
`install_failed`), the equity and the terminal path, and takes the login /
password / server once — saved to `%USERPROFILE%\.jmak\mt5.json` (0600).

### HTTP API — desk

| method | path | body | does |
| --- | --- | --- | --- |
| GET | `/api/desk` | — | risk, target, loop state, signals, stats, account |
| POST | `/api/desk/risk` | risk fields | save the risk profile (clamped) |
| POST | `/api/desk/target` | target fields | save the profit target |
| POST | `/api/desk/run` | `{}` | **RUN NOW** — start the loop |
| POST | `/api/desk/stop` | `{}` | **STOP** — stop the loop, cancel the run |
| POST | `/api/desk/signals/clear` | `{}` | clear the terminal |
| GET | `/api/mt5` | — | MT5 auto-setup report |
| POST | `/api/mt5/save` | `{login, password?, server, terminal_path?}` | save the MT5 account |
| POST | `/api/mt5/connect` | `{force?}` | detect + register + connect now |

### Tests

```bat
python app.py --selftest      :: 15 sections — device, 81 tools, stores, MCP, junctions, desk, MT5
python jmak_supervisor.py     :: parity audit against the macOS build (tools · routing · logic)
python ptt.py                 :: key-spec parser + hotkey/speech engine self-check
```

`selftest` section `[15]` covers the desk too. A note on the MCP layer:
`MCPManager.call_tool` now asks the server that **declares** the tool first —
before this, a browser MCP answering "browser already in use" masked every
`mcp_get_account_info` / `mcp_place_market_order` call.

---

---

## Data

Settings, sessions, learnings, plugins and attachments live in `%USERPROFILE%\.jmak\`
(the same layout the macOS build uses):

```
.jmak\settings.json     .jmak\sessions.json    .jmak\learnings.json
.jmak\plugins\          .jmak\attachments\     .jmak\mcp_servers.json
.jmak\shortcuts\JMAK.bat
.jmak\strategies.json   .jmak\journal.jsonl    <- Strategy Mode + journal
.jmak\desk.json         .jmak\signals.jsonl    <- risk · target · signal terminal
.jmak\mt5.json                                  <- MT5 account (0600)
```

---

## 🔍 Supervisor

`jmak_supervisor.py` is the parity audit for this port — it checks the Windows
build against the macOS one and refuses to report success if anything is
missing, mixed or drifted:

```bat
python jmak_supervisor.py            :: full audit (exit 0 = clean)
python jmak_supervisor.py --runtime  :: + live checks on this PC (Windows only)
```

What it verifies

| check | what must be true |
| --- | --- |
| **tool parity** | the registry is the same 81 tools, same order, same names, same parameters/required/enums — nothing missing, nothing extra |
| **tool routing** | every tool name in the registry has a handler in `brain.py`, and every device method that handler calls exists on the Windows device |
| **device API parity** | every public method of the macOS device exists on the Windows device (same signature it is called with) |
| **logic identity** | the platform-neutral modules (`desk.py`, `strategy.py`, `mt5auto.py`, `mt5locate.py`) are byte-identical to the macOS build; in the edited files every changed block is in the platform whitelist (`WindowsDevice`, `GlobalHotkey`, `_WindowsSpeechSession`, `_webview_available`, …) and nothing else moved |
| **no macOS residue** | zero occurrences of `osascript`, `cliclick`, `screencapture`, `pmset`, `networksetup`, `Quartz`, `AppKit`, `AVFoundation`, `SFSpeech`, `pyobjc`, `brew`, `/bin/zsh`, `WKWebView`, `.command` … in runnable code |
| **Windows layer present** | every converted primitive has its Windows implementation: `win_ocr`, `win_ax_elements`, `_run_ps`, `SetCursorPos`, `keybd_event`, `LockWorkStation`, `winreg`, `netsh`, `taskkill`, `Add-AppxPackage`, `System.Speech`, `Windows.Devices.Radios`, … |
| **branding** | `JMAK - Windows Agent` in the window title / brand tag / README and `(Windows)` in the version; the macOS tagline and the old macOS agent name must be **gone** |
| **syntax** | every module compiles |

---

## Known limits

- **`wifi_toggle` / `airplane_toggle`** use the WinRT radio API
  (`Windows.Devices.Radios`) — Windows may refuse radio access, and the tool
  reports exactly what Windows answered.
- **`brightness_get` / `brightness_set`** use WMI (`WmiMonitorBrightness`) —
  external monitors and desktops usually do not expose it, and the tool says so.
- **`unlock_screen`** cannot be scripted on Windows (the lock screen needs the
  password/PIN typed by a person).
- **`install_app`** starts `.msi` / `.exe` installers interactively (UAC) and
  installs `.msix` / `.appx` with `Add-AppxPackage`.
- **`read_screen` OCR** uses the OCR language pack installed in Windows
  (`Windows.Media.Ocr`); UI Automation text is always added on top of it.
- **The native window** needs `pywebview` + `pythonnet` + the WebView2 runtime;
  without them JMAK opens in the default browser (and hold-to-talk then uses
  the browser's own `SpeechRecognition`).
- **Hold-to-talk speech** uses the speech recognizer installed in Windows
  (Settings → Time & Language → Speech); Whisper is the fallback when an
  OpenAI/Groq key is configured.
- **Not everything is scriptable** — some apps (games, custom-drawn UIs) expose
  no accessibility tree; the agent reports what failed rather than guessing.
- **Windows-only build** — this tree does not run on macOS/Linux; the macOS
  build lives in `../Jmak`.

## Licence

MIT
