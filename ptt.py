"""
JMAK - Windows Agent — ptt.py  ·  hold-to-talk (push-to-talk) engine  (Windows)
==============================================================================

What this module adds to JMAK
-----------------------------
1. **Hold-to-talk** — press and hold the 🎙 button in the message bar (or the
   push-to-talk key), speak, and let go.  The microphone closes the moment the
   button is released and the sentence is turned into text.
2. **Auto-send on release** — when ``ptt_auto_send`` is on (the default) the
   transcribed text is sent to the agent the instant the hold button is
   released.  Switch it off and the text is simply dropped into the message box
   so it can be edited before sending.
3. **Key mapping** — the push-to-talk key is a user setting (``ptt_key``, e.g.
   ``alt+f8``, ``ctrl+shift+space``, ``f13``, ``win+shift+d`` …).  A system-wide
   keyboard hook (a Win32 ``WH_KEYBOARD_LL`` hook installed through ``pynput``)
   watches that key even while **another application is focused**, so JMAK can
   be talked to from inside any other app — the JMAK window never needs to be
   in front.

Why speech recognition happens here and not in the web page
-----------------------------------------------------------
The JMAK UI is a web page, and the native window (WebView2) does not give the
page a dependable ``SpeechRecognition`` object, so in the native window the
recording and the transcription are done natively:

* **Windows Speech Recognition** (``System.Speech.Recognition`` — a
  ``SpeechRecognitionEngine`` with ``DictationGrammar`` on the default capture
  device) — the dictation engine that ships with Windows.  No API key, no
  network, no permission dialog; each recognised phrase is streamed back and
  becomes the live partial transcript.
* **Whisper fallback** — if the Windows speech engine is unavailable (no
  recognizer installed for that language …) and an OpenAI/Groq key is
  configured, the audio is recorded locally and sent to
  ``/audio/transcriptions`` instead.

When JMAK is opened in a normal browser the web page keeps using the browser's
own SpeechRecognition, exactly as before.

Nothing in this module has import-time side effects, and every optional piece
(pynput / sounddevice / PowerShell) is used lazily so the rest of JMAK keeps
working when one of them is missing.
"""
from __future__ import annotations

import io
import os
import re
import sys
import json
import time
import wave
import shutil
import base64
import tempfile
import threading
import subprocess
from typing import Any, Callable, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# DEFAULTS
# ---------------------------------------------------------------------------
#: Default push-to-talk key.  Alt + F8 is not used by Windows or by any common
#: app, and it cannot type a character into a text field.
DEFAULT_PTT_KEY = "alt+f8"
#: A single hold is force-stopped after this many seconds (safety net).
MAX_HOLD_SECONDS = 180.0
#: Minimum time between two UI pushes of the partial transcript.
_PARTIAL_PUSH_MIN_INTERVAL = 0.12

# ---------------------------------------------------------------------------
# KEY MAPPING — canonical key specs
# ---------------------------------------------------------------------------
# Canonical form:  "alt+f8" · "ctrl+shift+space" · "f13" · "cmd+d"
# (modifiers always in this order: ctrl, alt, shift, cmd — then the key).
MOD_ORDER = ("ctrl", "alt", "shift", "cmd")

MOD_ALIASES = {
    "ctrl": "ctrl", "control": "ctrl", "ctl": "ctrl", "^": "ctrl",
    "alt": "alt", "option": "alt", "opt": "alt", "optn": "alt", "⌥": "alt",
    "shift": "shift", "⇧": "shift",
    "cmd": "cmd", "command": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd",
    "⌘": "cmd", "⌘cmd": "cmd",
}

# Windows virtual-key codes -> canonical key name.  Matching on the virtual
# key code (not on the typed character) keeps the hotkey on the same *physical*
# key whatever keyboard layout is active.
_WIN_VK = {0x41 + _i: chr(0x61 + _i) for _i in range(26)}          # A-Z
_WIN_VK.update({0x30 + _i: str(_i) for _i in range(10)})           # 0-9
_WIN_VK.update({0x70 + _i: f"f{_i + 1}" for _i in range(24)})      # F1-F24
_WIN_VK.update({
    0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/",
    0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
    0x0D: "return", 0x09: "tab", 0x20: "space", 0x08: "delete",
    0x2E: "forwarddelete", 0x1B: "escape",
    0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down",
    0x24: "home", 0x23: "end", 0x2D: "insert",
    0x21: "pageup", 0x22: "pagedown",
})

# modifier virtual-key codes (generic + left/right variants)
_WIN_MOD_VK = {
    0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
    0x10: "shift", 0xA0: "shift", 0xA1: "shift",
    0x12: "alt", 0xA4: "alt", 0xA5: "alt",
    0x5B: "cmd", 0x5C: "cmd",
}

# Friendly aliases accepted in a key spec
KEY_ALIASES = {
    "space": "space", "spacebar": "space", " ": "space",
    "return": "return", "enter": "return", "↩": "return",
    "esc": "escape", "escape": "escape",
    "tab": "tab", "backspace": "delete", "delete": "delete", "del": "delete",
    "forwarddelete": "forwarddelete", "fwddelete": "forwarddelete", "forward_delete": "forwarddelete",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "home": "home", "end": "end", "insert": "insert", "help": "insert",
    "pageup": "pageup", "pgup": "pageup", "page_up": "pageup",
    "pagedown": "pagedown", "pgdn": "pagedown", "page_down": "pagedown",
    "grave": "`", "minus": "-", "equal": "=", "plus": "=",
    "comma": ",", "period": ".", "dot": ".", "slash": "/", "backslash": "\\",
    "semicolon": ";", "quote": "'", "bracketleft": "[", "bracketright": "]",
}

VALID_KEYS = set(_WIN_VK.values()) | {f"f{i}" for i in range(1, 25)} | set(KEY_ALIASES.values())

#: canonical key name -> Windows virtual-key code (first match wins)
KEY_VK: Dict[str, int] = {}
for _vk, _name in sorted(_WIN_VK.items()):
    KEY_VK.setdefault(_name, _vk)

_PRETTY_MOD = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "cmd": "Win"}
_PRETTY_KEY = {
    "space": "Space", "return": "Return", "escape": "Esc", "tab": "Tab",
    "delete": "Delete", "forwarddelete": "Fn+Delete", "pageup": "Page Up",
    "pagedown": "Page Down", "up": "↑", "down": "↓", "left": "←", "right": "→",
    "insert": "Insert", "home": "Home", "end": "End",
}


def split_spec(spec: Any) -> Tuple[set, str]:
    """Split a key spec into (modifier set, key name).  ``("", set())`` if invalid."""
    if spec is None:
        return set(), ""
    if isinstance(spec, (list, tuple)):
        parts = [str(p) for p in spec]
    else:
        raw = str(spec).strip()
        if not raw:
            return set(), ""
        parts = [p for p in re.split(r"\s*\+\s*", raw) if p != ""]
    mods: set = set()
    key = ""
    for p in parts:
        low = p.strip().lower()
        if not low:
            continue
        if low in MOD_ALIASES:
            mods.add(MOD_ALIASES[low])
        elif low in KEY_ALIASES:
            key = KEY_ALIASES[low]
        elif low in VALID_KEYS:
            key = low
        else:
            return set(), ""
    return mods, key


def normalize_key_spec(spec: Any, default: str = "") -> str:
    """Return the canonical form of a key spec, or ``default`` when invalid/empty.

    ``normalize_key_spec("Alt + F8")`` -> ``"alt+f8"``
    ``normalize_key_spec("nonsense")`` -> ``""`` (or ``default``)
    """
    mods, key = split_spec(spec)
    if not key:
        return default
    parts = [m for m in MOD_ORDER if m in mods]
    parts.append(key)
    out = "+".join(parts)
    return out or default


def pretty_key_spec(spec: Any) -> str:
    """Human readable form: ``"alt+f8"`` -> ``"Option + F8"``."""
    mods, key = split_spec(spec)
    if not key:
        return "not set"
    parts = [_PRETTY_MOD[m] for m in MOD_ORDER if m in mods]
    parts.append(_PRETTY_KEY.get(key, key.upper() if len(key) == 1 else key.capitalize()))
    return " + ".join(parts)


def canon_key(k: Any) -> Optional[Tuple[str, str]]:
    """Canonicalise a pynput key event to ``("mod"|"key", name)``."""
    if k is None:
        return None
    vk = getattr(k, "vk", None)
    if vk is None:
        vk = getattr(getattr(k, "value", None), "vk", None)
    if vk is not None:
        if vk in _WIN_MOD_VK:
            return ("mod", _WIN_MOD_VK[vk])
        if vk in _WIN_VK:
            return ("key", _WIN_VK[vk])
    name = getattr(k, "name", None)
    if isinstance(name, str) and name:
        low = name.lower()
        if low in ("alt", "alt_l", "alt_r", "alt_gr"):
            return ("mod", "alt")
        if low in ("ctrl", "ctrl_l", "ctrl_r"):
            return ("mod", "ctrl")
        if low in ("shift", "shift_l", "shift_r"):
            return ("mod", "shift")
        if low in ("cmd", "cmd_l", "cmd_r"):
            return ("mod", "cmd")
        if low in KEY_ALIASES:
            return ("key", KEY_ALIASES[low])
        if low in VALID_KEYS:
            return ("key", low)
    ch = getattr(k, "char", None)
    if isinstance(ch, str) and ch:
        low = ch.lower()
        if low in KEY_ALIASES:
            return ("key", KEY_ALIASES[low])
        if low in VALID_KEYS:
            return ("key", low)
    return None


# ---------------------------------------------------------------------------
# WINDOWS HELPERS  (Windows PowerShell - ships with every Windows)
# ---------------------------------------------------------------------------
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _ps_exe() -> str:
    """Windows PowerShell (5.1) first - it carries System.Speech - then pwsh."""
    return shutil.which("powershell") or shutil.which("pwsh") or "powershell"


def _ps_run(script: str, timeout: float = 30.0):
    """Run a PowerShell script (base64-encoded so quoting never breaks).

    Returns ``(ok, combined_output)``.
    """
    try:
        script = ("$ProgressPreference='SilentlyContinue';"
                  "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + str(script))
        enc = base64.b64encode(str(script).encode("utf-16-le")).decode("ascii")
        r = subprocess.run([_ps_exe(), "-NoProfile", "-NonInteractive",
                            "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, creationflags=_NO_WINDOW)
        out = (r.stdout or "")
        if r.stderr:
            out += ("\n" if out else "") + r.stderr
        return r.returncode == 0, out.strip()
    except subprocess.TimeoutExpired:
        return False, f"timeout ({timeout}s)"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


# ---------------------------------------------------------------------------
# GLOBAL HOTKEY  (works while another app is focused)
# ---------------------------------------------------------------------------
class GlobalHotkey:
    """A system-wide push-to-talk key: fires ``on_down`` when the key (plus its
    modifiers) goes down and ``on_up`` when it — or one of its modifiers — is
    released.  The key is *not* swallowed, so it keeps working normally in
    other apps.

    Windows needs no permission and no helper CLI for this: ``pynput`` installs
    a real Win32 low-level keyboard hook (``SetWindowsHookEx`` with
    ``WH_KEYBOARD_LL``) on its own thread, so every key event arrives with the
    Windows virtual-key code and the OS-level modifier state whatever app has
    focus.  Events are matched against ``_WIN_VK`` / ``_WIN_MOD_VK``, so
    ``ctrl+shift+d`` / ``alt+f8`` / ``f13`` all work, and :meth:`set_spec`
    changes the key in place without touching the listener.
    """

    def __init__(self, spec: str = "", on_down: Optional[Callable[[], None]] = None,
                 on_up: Optional[Callable[[], None]] = None):
        self._spec = ""
        self._mods: set = set()
        self._key = ""
        self.on_down = on_down or (lambda: None)
        self.on_up = on_up or (lambda: None)
        self.reason = ""
        self._active = False
        self._down: set = set()            # held keys (hook bookkeeping)
        self._lock = threading.RLock()
        self._unavailable = ""
        self._error = ""
        self._backend = ""                 # "pynput" (Win32 WH_KEYBOARD_LL) | ""
        self._pynput_listener = None
        self.set_spec(spec)

    # -- key spec ----------------------------------------------------------
    @property
    def spec(self) -> str:
        return self._spec

    @property
    def key(self) -> str:
        return self._key

    @property
    def mods(self) -> set:
        return self._mods

    def set_spec(self, spec: Any) -> str:
        """Change the key in place — the hook is never re-created."""
        norm = normalize_key_spec(spec)
        mods, key = split_spec(norm)
        with self._lock:
            self._spec, self._mods, self._key = norm, mods, key
            self._active = False
            self._down.clear()
        return norm

    # -- lifecycle ---------------------------------------------------------
    def start(self, spec: Optional[Any] = None) -> bool:
        if spec is not None:
            self.set_spec(spec)
        if not self._spec:
            return False
        if self._pynput_listener is not None and self.alive():
            return True
        if self._start_pynput():
            self._backend = "pynput"
            return True
        return False

    def _start_pynput(self) -> bool:
        try:
            from pynput import keyboard
        except Exception as e:                                # pragma: no cover
            self._unavailable = self._unavailable or f"pynput is not installed ({e})"
            return False
        try:
            self._pynput_listener = keyboard.Listener(on_press=self._on_press,
                                                      on_release=self._on_release)
            try:
                self._pynput_listener.daemon = True
            except Exception:
                pass
            self._pynput_listener.start()
        except Exception as e:                                # pragma: no cover
            self._error = f"{type(e).__name__}: {e}"
            return False
        return True

    def stop(self) -> None:
        """Detach.  The hook thread is a daemon and dies with the app."""
        with self._lock:
            self._active = False
            self._down.clear()
        self._pynput_listener = None

    def alive(self) -> bool:
        try:
            return bool(self._pynput_listener is not None
                        and self._pynput_listener.is_alive())
        except Exception:
            return False

    def needs_restart(self) -> bool:
        """Windows never needs a permission re-check: a running hook stays up."""
        return False

    def state(self) -> str:
        if self._unavailable:
            return "unavailable"
        if self._error:
            return "error"
        if not self._spec:
            return "off"
        if self._backend == "":
            return "off"
        if not self.alive():
            return "stopped"
        return "running"

    @property
    def status(self) -> str:
        return self.state()

    def status_info(self) -> Dict[str, Any]:
        st = self.state()
        reason = self._unavailable or self._error
        return {"state": st, "reason": reason or "", "key": self._spec,
                "key_pretty": pretty_key_spec(self._spec), "alive": self.alive(),
                "backend": self._backend}

    # -- events ------------------------------------------------------------
    def _fire_down(self) -> None:
        try:
            self.on_down()
        except Exception:
            pass

    def _fire_up(self) -> None:
        try:
            self.on_up()
        except Exception:
            pass

    def _on_press(self, key) -> None:
        c = canon_key(key)
        if not c:
            return
        kind, tok = c
        fire = False
        with self._lock:
            if not self._spec:
                return
            if kind == "mod":
                self._down.add("mod:" + tok)
                return
            self._down.add(tok)
            if tok == self._key and not self._active:
                mods_down = {t[4:] for t in self._down if t.startswith("mod:")}
                if self._mods <= mods_down:
                    self._active = True
                    fire = True
        if fire:
            self._fire_down()

    def _on_release(self, key) -> None:
        c = canon_key(key)
        if not c:
            return
        kind, tok = c
        fire = False
        with self._lock:
            if kind == "mod":
                self._down.discard("mod:" + tok)
                if tok in self._mods and self._active:
                    self._active = False
                    fire = True
            else:
                self._down.discard(tok)
                if tok == self._key and self._active:
                    self._active = False
                    fire = True
        if fire:
            self._fire_up()


# ---------------------------------------------------------------------------
# SPEECH -> TEXT ENGINES
# ---------------------------------------------------------------------------
# Windows Speech Recognition, hosted in a hidden Windows PowerShell process:
# ``System.Speech.Recognition.SpeechRecognitionEngine`` with DictationGrammar
# on the default capture device — the dictation engine that ships with
# Windows.  It needs no API key, no network and no permission dialog.
_SPEECH_PROBE = (
    "Add-Type -AssemblyName System.Speech;"
    "[System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() | "
    "ForEach-Object { Write-Output $_.Culture.Name }")

_SPEECH_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
try {
  Add-Type -AssemblyName System.Speech
} catch {
  [Console]::Out.WriteLine('JMAK_ERR System.Speech is not available: ' + $_.Exception.Message)
  exit 3
}
$want = '__LANG__'
$inst = @([System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers())
$pick = $inst | Where-Object { $_.Culture.Name -eq $want } | Select-Object -First 1
if (-not $pick) {
  $fam = $want.Split('-')[0]
  $pick = $inst | Where-Object { $_.Culture.Name -like ($fam + '-*') } | Select-Object -First 1
}
if (-not $pick) { $pick = $inst | Select-Object -First 1 }
if (-not $pick) { [Console]::Out.WriteLine('JMAK_NO_RECOGNIZER'); exit 4 }
try {
  $rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine($pick)
  $rec.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
  $rec.SetInputToDefaultAudioDevice()
} catch {
  [Console]::Out.WriteLine('JMAK_MIC_ERROR ' + $_.Exception.Message)
  exit 2
}
$rec.add_SpeechRecognized({
  param($sender, $ev)
  try {
    $t = $ev.Result.Text
    if ($t) { [Console]::Out.WriteLine('JMAK_TEXT ' + $t); [Console]::Out.Flush() }
  } catch { }
})
[Console]::Out.WriteLine('JMAK_READY')
[Console]::Out.Flush()
try {
  $rec.RecognizeAsync([System.Speech.Recognition.RecognizeMode]::Multiple)
} catch {
  [Console]::Out.WriteLine('JMAK_ERR ' + $_.Exception.Message)
  exit 3
}
while ($true) { Start-Sleep -Milliseconds 200 }
"""


def windows_speech_available(lang: str = "en-US", request: bool = True) -> Tuple[bool, str]:
    """Is Windows Speech Recognition usable?  (no permission prompt on Windows)"""
    ok, out = _ps_run(_SPEECH_PROBE, timeout=25)
    if not ok:
        return False, f"the Windows speech engine could not be loaded ({out[:160]})"
    cultures = [c.strip() for c in str(out).splitlines() if c.strip()]
    if not cultures:
        return False, ("no Windows speech recognizer is installed — add one in "
                       "Settings → Time & Language → Speech")
    return True, ""


class _WindowsSpeechSession:
    """One hold-to-talk recording through the Windows Speech Recognition engine."""

    name = "windows"

    def __init__(self, lang: str = "en-US", on_partial: Optional[Callable[[str], None]] = None,
                 on_error: Optional[Callable[[str], None]] = None):
        self.lang = re.sub(r"[^A-Za-z-]", "", str(lang or "en-US")) or "en-US"
        self._on_partial = on_partial or (lambda s: None)
        self._on_error = on_error or (lambda s: None)
        self._lock = threading.Lock()
        self._phrases: List[str] = []
        self._proc = None
        self._reader: Optional[threading.Thread] = None
        self._script_path = ""
        self._ready = threading.Event()
        self._done = threading.Event()
        self._start_error = ""
        self._error_text = ""
        self._result = ""

    # -- public ------------------------------------------------------------
    def start(self, timeout: float = 6.0) -> Tuple[bool, str]:
        try:
            fd, path = tempfile.mkstemp(prefix="jmak_stt_", suffix=".ps1")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(_SPEECH_PS.replace("__LANG__", self.lang))
            self._script_path = path
            self._proc = subprocess.Popen(
                [_ps_exe(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", path],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=_NO_WINDOW)
        except Exception as e:
            self._cleanup()
            return False, (f"could not start the Windows speech engine "
                           f"({type(e).__name__}: {e})")
        self._reader = threading.Thread(target=self._read_loop, name="ptt-win-ps",
                                        daemon=True)
        self._reader.start()
        self._ready.wait(timeout)
        if self._start_error:
            self._kill()
            self._cleanup()
            return False, self._start_error
        if not self._ready.is_set():
            self._kill()
            self._cleanup()
            return False, "the speech engine did not start in time"
        return True, ""

    def stop(self, timeout: float = 5.0) -> str:
        # give the engine a moment to flush the phrase it is finishing
        time.sleep(0.45)
        self._kill()
        with self._lock:
            self._result = " ".join(p for p in self._phrases if p).strip()
        self._cleanup()
        text = self._result
        if not text and self._error_text:
            try:
                self._on_error(self._error_text)
            except Exception:
                pass
        return text

    # -- internals ---------------------------------------------------------
    def _read_loop(self) -> None:
        """Read the engine's stdout: JMAK_READY / JMAK_TEXT <phrase> / errors."""
        proc = self._proc
        try:
            for raw in (proc.stdout or ()):
                line = str(raw).rstrip("\r\n")
                if not line:
                    continue
                if line.startswith("JMAK_TEXT "):
                    phrase = line[len("JMAK_TEXT "):].strip()
                    if not phrase:
                        continue
                    with self._lock:
                        self._phrases.append(phrase)
                        text = " ".join(p for p in self._phrases if p).strip()
                    try:
                        self._on_partial(text)
                    except Exception:
                        pass
                elif line == "JMAK_READY":
                    self._ready.set()
                elif line.startswith("JMAK_NO_RECOGNIZER"):
                    self._start_error = ("no Windows speech recognizer is installed — add "
                                         "one in Settings → Time & Language → Speech")
                elif line.startswith("JMAK_MIC_ERROR"):
                    self._start_error = ("could not open the microphone "
                                         f"({line[len('JMAK_MIC_ERROR'):].strip()})")
                elif line.startswith("JMAK_ERR"):
                    msg = line[len("JMAK_ERR"):].strip()
                    self._error_text = msg
                    if not self._ready.is_set():
                        self._start_error = f"the Windows speech engine failed ({msg})"
                else:
                    self._error_text = line
        except Exception:
            pass
        finally:
            if not self._ready.is_set() and not self._start_error:
                self._start_error = "the Windows speech engine exited unexpectedly"
                self._ready.set()
            self._done.set()

    def _kill(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=3.0)
        except Exception:
            pass
        self._done.wait(1.0)

    def _cleanup(self) -> None:
        path, self._script_path = self._script_path, ""
        if path:
            try:
                os.unlink(path)
            except Exception:
                pass


def whisper_transcribe(wav_bytes: bytes, cfg: Dict[str, Any], lang: str = "") -> str:
    """Send a WAV to an OpenAI-compatible /audio/transcriptions endpoint."""
    import requests
    base = str(cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    url = base + "/audio/transcriptions"
    model = str(cfg.get("model") or "whisper-1")
    data: Dict[str, Any] = {"model": model, "response_format": "json"}
    if lang:
        data["language"] = str(lang).split("-")[0].lower()
    r = requests.post(url, headers={"Authorization": f"Bearer {cfg.get('api_key', '')}"},
                      files={"file": ("speech.wav", wav_bytes, "audio/wav")},
                      data=data, timeout=90)
    if r.status_code >= 400:
        raise RuntimeError(f"transcription failed ({r.status_code}): {r.text[:180]}")
    try:
        return str((r.json() or {}).get("text") or "").strip()
    except Exception:
        return ""


class _WhisperSession:
    """Record with sounddevice, transcribe on release through Whisper."""

    name = "whisper"

    def __init__(self, lang: str, cfg: Dict[str, Any],
                 on_partial: Optional[Callable[[str], None]] = None,
                 on_error: Optional[Callable[[str], None]] = None):
        self.lang = lang or "en-US"
        self.cfg = cfg or {}
        self._on_partial = on_partial or (lambda s: None)
        self._on_error = on_error or (lambda s: None)
        self._chunks: List[Any] = []
        self._stream = None
        self._sr = 16000
        self._lock = threading.Lock()

    def start(self, timeout: float = 5.0) -> Tuple[bool, str]:
        try:
            import sounddevice as sd
        except Exception as e:
            return False, f"sounddevice is not installed ({e})"
        try:
            self._stream = sd.InputStream(samplerate=self._sr, channels=1,
                                          dtype="int16", callback=self._cb)
            self._stream.start()
        except Exception as e:
            return False, f"could not start the microphone ({e})"
        return True, ""

    def _cb(self, indata, frames, time_info, status):          # audio thread
        try:
            with self._lock:
                self._chunks.append(indata.copy())
        except Exception:
            pass

    def stop(self, timeout: float = 6.0) -> str:
        try:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
        except Exception:
            pass
        try:
            import numpy as np
        except Exception:
            return ""
        with self._lock:
            chunks, self._chunks = self._chunks, []
        if not chunks:
            return ""
        pcm = np.concatenate(chunks, axis=0)
        if pcm.size == 0:
            return ""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self._sr)
            w.writeframes(pcm.tobytes())
        try:
            return whisper_transcribe(buf.getvalue(), self.cfg, self.lang).strip()
        except Exception as e:
            try:
                self._on_error(str(e))
            except Exception:
                pass
            return ""


# ---------------------------------------------------------------------------
# THE ENGINE — shared state for the UI (poll + push), the hotkey and the mic
# ---------------------------------------------------------------------------
class PttEngine:
    """Hold-to-talk state machine.

    ``settings_getter``  -> the voice-settings dict (``agent.settings["voice"]``)
    ``notify``           -> called with a state dict on every change (UI push)
    ``whisper_getter``   -> returns ``{"api_key", "base_url", "model"}`` or None
    """

    def __init__(self, settings_getter: Optional[Callable[[], dict]] = None,
                 notify: Optional[Callable[[dict], None]] = None,
                 whisper_getter: Optional[Callable[[], Optional[dict]]] = None):
        self._get_settings = settings_getter or (lambda: {})
        self._notify = notify
        self._whisper_getter = whisper_getter
        self._lock = threading.RLock()
        self._session = None
        self._session_stop_lock = threading.Lock()
        self._hotkey: Optional[GlobalHotkey] = None
        self._hotkey_spec: str = ""
        self._last_perm_check = 0.0
        self.recording = False
        self.state_name = "idle"
        self.partial = ""
        self.last_text = ""
        self.error = ""
        self.seq = 0
        self.final_seq = 0
        self.started_at = 0.0
        self.engine = ""
        self.source = ""
        self._last_partial_push = 0.0
        self._start_gen = 0      # bumps on stop → cancels a start still in flight

    # ---------------- settings ----------------
    def settings(self) -> Dict[str, Any]:
        try:
            s = self._get_settings() or {}
        except Exception:
            s = {}
        return {
            "ptt_enabled": bool(s.get("ptt_enabled", True)),
            "ptt_auto_send": bool(s.get("ptt_auto_send", True)),
            "ptt_key": normalize_key_spec(s.get("ptt_key", DEFAULT_PTT_KEY)),
            "stt_lang": str(s.get("stt_lang") or "en-US"),
        }

    def start_services(self) -> None:
        """Install the global push-to-talk key hook (a Win32 low-level hook —
        Windows needs no microphone/speech permission prompt)."""
        self.reload_settings()
        try:
            threading.Thread(target=self._warm_permissions, name="ptt-perm",
                             daemon=True).start()
        except Exception:
            pass

    def _warm_permissions(self) -> None:
        """Nothing to ask for on Windows.

        The Windows Speech engine and the sounddevice/Whisper mic path both
        open the default capture device directly — there is no permission
        dialog that could steal focus mid-hold.  Kept so
        ``start_services`` has the same shape as the other builds.
        """
        return

    def reload_settings(self) -> None:
        """Apply the current hold-to-talk settings — *in place* for the key."""
        s = self.settings()
        want = s["ptt_key"] if s["ptt_enabled"] else ""
        with self._lock:
            hk = self._hotkey
            if hk is None:
                if not want:
                    return
                hk = GlobalHotkey(want, on_down=self._hotkey_down, on_up=self._hotkey_up)
                hk.start()
                self._hotkey = hk
                return
            hk.set_spec(want)
            if want and not hk.alive():
                # the listener thread died — abandon it and start a fresh one
                hk2 = GlobalHotkey(want, on_down=self._hotkey_down, on_up=self._hotkey_up)
                hk2.start()
                self._hotkey = hk2

    def shutdown(self) -> None:
        try:
            if self._session is not None:
                self._session.stop(timeout=1.0)
        except Exception:
            pass
        with self._lock:
            self._session = None
            self.recording = False
            # the hook thread is a daemon: dropping the reference is enough
            if self._hotkey is not None:
                self._hotkey.stop()
                self._hotkey = None

    # ---------------- hotkey ----------------
    def _hotkey_down(self) -> None:
        self.start_recording(source="hotkey")

    def _hotkey_up(self) -> None:
        self.stop_recording()

    def _maybe_recover_hotkey(self) -> None:
        """Windows never arms the key "untrusted": a Win32 low-level hook is
        live the moment it is installed, so there is nothing to recover."""
        hk = self._hotkey
        if hk is None or not hk.needs_restart():
            return
        now = time.time()
        if now - self._last_perm_check < 1.2:
            return
        self._last_perm_check = now
        with self._lock:
            cur = self._hotkey
            if cur is None or not cur.needs_restart():
                return
            fresh = GlobalHotkey(cur.spec, on_down=self._hotkey_down,
                                 on_up=self._hotkey_up)
            fresh.start()
            self._hotkey = fresh

    # ---------------- recording ----------------
    def start_recording(self, source: str = "ui") -> Dict[str, Any]:
        s = self.settings()
        if not s["ptt_enabled"]:
            return {"ok": False, "error": "Hold-to-talk is turned off in Settings"}
        with self._lock:
            if self.recording or self._session is not None:
                return {"ok": True, "already": True, "seq": self.seq}
            gen = self._start_gen
        lang = s["stt_lang"]
        # NOTE: this can block for a while — the first time it runs the speech
        # engine is loaded and the capture device opened.  It happens *outside*
        # the lock so /api/ptt/state keeps answering meanwhile.
        ok, why = windows_speech_available(lang)
        cfg = None
        if not ok:
            try:
                cfg = self._whisper_getter() if self._whisper_getter else None
            except Exception:
                cfg = None
        with self._lock:
            if self.recording or self._session is not None:
                return {"ok": True, "already": True, "seq": self.seq}
            if gen != self._start_gen:
                # the button/key was released while we were waiting for the
                # permission dialog — nothing to record any more
                return {"ok": False, "cancelled": True}
            self.error = ""
            self.partial = ""
            self.source = source
            self.started_at = time.time()
            self.seq += 1
            self.state_name = "starting"
            if ok:
                sess = _WindowsSpeechSession(lang, on_partial=self._on_partial,
                                             on_error=self._on_error)
                self.engine = "windows"
            elif cfg and cfg.get("api_key"):
                sess = _WhisperSession(lang, cfg, on_partial=self._on_partial,
                                       on_error=self._on_error)
                self.engine = "whisper"
            else:
                self.error = why or "no speech recognition engine is available"
                self.state_name = "idle"
                self.recording = False
                self.seq += 1
                self._emit()
                return {"ok": False, "error": self.error}

        # a generous timeout: the first time, PowerShell has to load
        # System.Speech and open the capture device before audio flows
        started, err = sess.start(timeout=20.0)
        if not started:
            # never leave a half-started session behind — it would hold the
            # microphone open and block the next hold
            try:
                sess.stop(timeout=1.5)
            except Exception:
                pass
        if started and gen != self._start_gen:
            # released while the microphone was opening — close it again
            try:
                sess.stop(timeout=2.0)
            except Exception:
                pass
            with self._lock:
                self.state_name = "idle"
                self.recording = False
                self.seq += 1
                self._emit()
            return {"ok": False, "cancelled": True}
        with self._lock:
            if not started:
                self.error = err or "could not start the microphone"
                self.state_name = "idle"
                self.recording = False
                self.seq += 1
                self._emit()
                return {"ok": False, "error": self.error}
            self._session = sess
            self.recording = True
            self.state_name = "recording"
            self.seq += 1
            self._emit()
            return {"ok": True, "engine": self.engine, "seq": self.seq,
                    "auto_send": s["ptt_auto_send"]}

    def stop_recording(self, cancel: bool = False) -> Dict[str, Any]:
        with self._lock:
            self._start_gen += 1          # cancels a start that is still in flight
            sess = self._session
            if sess is None:
                return {"ok": True, "text": "", "final_seq": self.final_seq,
                        "idle": True}
            self._session = None
            self.recording = False
            self.state_name = "finishing"
            self.seq += 1
            self._emit()
        text = ""
        try:
            text = (sess.stop(timeout=6.0) or "").strip()
        except Exception as e:
            text = ""
            self.error = f"{type(e).__name__}: {e}"
        with self._lock:
            self.partial = ""
            self.state_name = "idle"
            if not cancel:
                self.last_text = text
                self.final_seq += 1
            self.seq += 1
            self._emit(final=not cancel)
            out = {"ok": True, "text": text, "final_seq": self.final_seq,
                   "error": self.error, "auto_send": self.settings()["ptt_auto_send"]}
        return out

    # ---------------- callbacks from the speech engines ----------------
    def _on_partial(self, text: str) -> None:
        now = time.time()
        with self._lock:
            if not self.recording:
                return
            if text == self.partial:
                return
            self.partial = text
            self.seq += 1
            if now - self._last_partial_push < _PARTIAL_PUSH_MIN_INTERVAL:
                return
            self._last_partial_push = now
            self._emit()

    def _on_error(self, msg: str) -> None:
        with self._lock:
            self.error = str(msg)

    # ---------------- state for the UI ----------------
    def state(self) -> Dict[str, Any]:
        self._maybe_recover_hotkey()
        s = self.settings()
        with self._lock:
            hk = self._hotkey.status_info() if self._hotkey is not None else {
                "state": "off", "reason": "", "key": "", "key_pretty": "not set",
                "alive": False}
            return {
                "ok": True,
                "seq": self.seq,
                "recording": self.recording,
                "state": self.state_name,
                "partial": self.partial,
                "last_text": self.last_text,
                "final_seq": self.final_seq,
                "error": self.error,
                "engine": self.engine,
                "source": self.source,
                "elapsed": round(time.time() - self.started_at, 2) if self.recording else 0,
                "ptt_enabled": s["ptt_enabled"],
                "auto_send": s["ptt_auto_send"],
                "key": s["ptt_key"],
                "key_pretty": pretty_key_spec(s["ptt_key"]),
                "hotkey": hk,
                "lang": s["stt_lang"],
                "max_hold": MAX_HOLD_SECONDS,
            }

    def _emit(self, final: bool = False) -> None:
        cb = self._notify
        if cb is None:
            return
        try:
            d = self.state()
            d["push_final"] = bool(final)
            cb(d)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# tiny self-test:  python ptt.py
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    print("key specs:")
    for spec in ("Alt + F8", "ctrl+shift+space", "f13", "win+d", "F5", "bogus+key", ""):
        print(f"  {spec!r:22} -> {normalize_key_spec(spec)!r:22} pretty={pretty_key_spec(spec)!r}")
    print("windows speech:", windows_speech_available("en-US", request=False))
    print("hotkey backend:", "pynput (Win32 WH_KEYBOARD_LL hook)")
    eng = PttEngine(settings_getter=lambda: {"ptt_key": DEFAULT_PTT_KEY})
    print("state:", json.dumps(eng.state(), indent=1)[:400])
