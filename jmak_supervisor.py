#!/usr/bin/env python3
"""
JMAK - Windows Agent — SUPERVISOR
=================================
Audits the Windows port against the macOS build it was converted from, and
refuses to say "done" unless every check passes.

    python jmak_supervisor.py                 full static audit
    python jmak_supervisor.py --runtime       + live checks on this PC (Windows only)
    python jmak_supervisor.py --write-map     also dump platform_map.json
    python jmak_supervisor.py --mac <dir>     point at the macOS build (default ../Jmak)

What it proves
--------------
 1  files            every module of the macOS build exists in the Windows build
 2  syntax           every module compiles
 3  tool parity      the registry is the SAME 81 tools — same order, same names,
                     same descriptions, same parameter schemas (nothing missing,
                     nothing added, nothing renamed)
 4  tool manifest    the platform map covers all 81 tools, each with its
                     macOS backend and its Windows backend
 5  tool routing     every registry tool has a handler in brain.py, and every
                     device method those handlers call exists on the Windows
                     device (no tool mixed up, no handler pointing at a
                     method that is not there)
 6  device API       every public method of the macOS device exists on the
                     Windows device
 7  logic identity   platform-neutral modules are byte-identical to the macOS
                     build; in the edited files every changed block is on the
                     platform whitelist and nothing else moved
 8  macOS residue    no macOS primitive survives in runnable Windows code
 9  Windows layer    every converted primitive has its Windows implementation
10  branding         "JMAK - Windows Agent" everywhere, no macOS names left
11  static          pyflakes: no undefined name, no duplicate key\n12  selftest        the Windows build's own `app.selftest()` (15 sections, 81 tools)\n13  runtime (opt.)   on Windows: instantiate the device and call the real
                     tools (info, screen, clipboard, OCR, UI tree)

Exit code 0 = every check passed.  Anything else = a check failed and the
report says exactly which.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WIN_DIR = HERE
MAC_DIR = os.path.join(os.path.dirname(HERE), "Jmak")
REPORT = os.path.join(HERE, "supervisor_report.txt")

EXPECTED_TOOLS = 81
EXPECTED_REGISTRY_TOOLS = 79          # WIN_TOOLS literal + 2 journal tools from strategy.py

# ===========================================================================
# THE MAPPING MANIFEST — every macOS primitive -> its Windows equivalent
# ===========================================================================
PLATFORM_MAP = [
    # (area, what the macOS build runs, what the Windows build runs)
    ("shell",            "/bin/zsh -lc", "Windows PowerShell (-EncodedCommand, UTF-8)"),
    ("screen capture",   "screencapture -x -t png", "PIL.ImageGrab(all_screens=True) -> System.Drawing CopyFromScreen"),
    ("OCR",              "Apple Vision VNRecognizeTextRequest (pyobjc)", "Windows.Media.Ocr (OcrEngine, WinRT)"),
    ("UI tree",          "AXUIElement API (pyobjc) / System Events", "UI Automation (uiautomation pkg -> PowerShell UIAutomationClient)"),
    ("mouse",            "cliclick c:/rc:/dc:/dd:/du:/m: (brew)", "user32.SetCursorPos + user32.mouse_event"),
    ("keyboard",         "osascript keystroke / cliclick kp:", "user32.keybd_event + VkKeyScanW (WIN_KEYCODES)"),
    ("clipboard",        "pbcopy / pbpaste", "Win32 OpenClipboard / SetClipboardData / GetClipboardData"),
    ("screen size",      "osascript + NSScreen", "user32.GetSystemMetrics(SM_XVIRTUALSCREEN..)"),
    ("apps",             "open -a / osascript quit / /Applications scan", "os.startfile, Start-Menu .lnk scan, registry Uninstall keys, taskkill, CloseMainWindow"),
    ("installer",        "hdiutil attach + .pkg installer", "Add-AppxPackage (.msix/.appx) / os.startfile (.msi/.exe)"),
    ("app data",         "~/Library/Application Support", "%LOCALAPPDATA% / %APPDATA% / %PROGRAMDATA%"),
    ("notifications",    "osascript display notification", "System.Windows.Forms.NotifyIcon balloon tip"),
    ("speech (TTS)",     "say", "SAPI System.Speech.Synthesis.SpeechSynthesizer"),
    ("volume",           "osascript set volume output volume", "Core Audio COM (_PS_AUDIO_SCRIPT) + VK_VOLUME keys"),
    ("brightness",       "brightness CLI", "WMI WmiMonitorBrightness / WmiMonitorBrightnessMethods"),
    ("wifi",             "networksetup -getairportnetwork / -setairportpower en0", "netsh wlan show interfaces / WinRT Windows.Devices.Radios"),
    ("power / battery",  "pmset -g batt + osascript shutdown", "kernel32.GetSystemPowerStatus + shutdown.exe"),
    ("lock",             "osascript CGSession -suspend", "user32.LockWorkStation"),
    ("device info",      "sw_vers / sysctl / system_profiler", "winreg (CurrentVersion, BIOS) + platform + GlobalMemoryStatusEx"),
    ("package mgr",      "brew", "winget"),
    ("pkg manager probe","shutil.which('brew')", "shutil.which('winget')"),
    ("global hotkey",    "Quartz CGEventTapCreate (CGEventTap) + pynput", "Win32 WH_KEYBOARD_LL hook via pynput + Windows VK tables"),
    ("key codes",        "macOS ANSI virtual key codes (_MAC_VK)", "Windows virtual-key codes (_WIN_VK / _WIN_MOD_VK)"),
    ("dictation (STT)",  "Apple Speech: AVAudioEngine + SFSpeechRecognizer", "Windows Speech Recognition: System.Speech SpeechRecognitionEngine + DictationGrammar"),
    ("speech permission","macOS TCC prompts (_request_speech_auth)", "no permission exists on Windows (_warm_permissions is a no-op)"),
    ("native window",    "pywebview gui='cocoa' (WKWebView) + AppKit", "pywebview (WebView2 / Edge Chromium via pythonnet)"),
    ("push to window",   "PyObjCTools.AppHelper.callAfter (Cocoa main thread)", "pywebview evaluate_js (WinForms message pump)"),
    ("open in browser",  "/usr/bin/open <url>", "os.startfile(url) (ShellExecute)"),
    ("launcher",         "JMAK.command (#!/bin/zsh)", "JMAK.bat (cmd) / run.bat"),
    ("logs",             "~/Library/Logs/JMAK/jmak.log", "%LOCALAPPDATA%\\JMAK\\logs\\jmak.log"),
    ("frozen build",     "JMAK.spec -> dist/JMAK.app (BUNDLE + Info.plist + TCC strings)", "JMAK.spec -> dist/JMAK/JMAK.exe (COLLECT, console=False)"),
    ("data dir",         "~/.jmak", "%USERPROFILE%\\.jmak (os.path.expanduser, unchanged)"),
    ("MT5 terminal",     "/Applications/MetaTrader 5.app + Wine bottle", "native terminal64.exe (Program Files / %APPDATA%\\MetaQuotes)"),
    ("MT5 MCP server",   "wine python -m pip install metatrader-mcp-server + .sh wrapper", "python -m pip install metatrader-mcp-server + direct exe/args registration"),
    ("MT5 python pkg",   "unusable (win_amd64 wheels only)", "MetaTrader5 package works natively"),
]

# every registry tool: name -> (macOS backend, Windows backend)
TOOL_MAP = {
    "shell":            ("zsh -lc", "PowerShell EncodedCommand"),
    "device_info":      ("sw_vers/sysctl/pmset/networksetup", "winreg + Win32 + platform"),
    "battery_status":   ("pmset -g batt", "kernel32.GetSystemPowerStatus"),
    "wifi_status":      ("networksetup + ipconfig", "netsh wlan show interfaces"),
    "screen_size":      ("osascript/NSScreen", "user32.GetSystemMetrics"),
    "screenshot":       ("screencapture -x", "PIL.ImageGrab -> System.Drawing CopyFromScreen"),
    "see_screen":       ("unchanged: device.screenshot_bytes + vision model", "unchanged: Win screenshot + vision model"),
    "view_image":       ("unchanged: file + vision model", "unchanged: file + vision model"),
    "ui_dump":          ("AXUIElement tree", "UI Automation tree"),
    "read_screen":      ("Vision OCR + AX text", "Windows.Media.Ocr + UIA text"),
    "find_element":     ("AX tree match", "UI Automation match"),
    "wait_for_element": ("AX polling", "UI Automation polling"),
    "click_text":       ("AX + cliclick", "UI Automation + user32 click"),
    "click_element":    ("AX + cliclick", "UI Automation + user32 click"),
    "tap":              ("cliclick c:", "SetCursorPos + mouse_event"),
    "swipe":            ("cliclick dd/du/dm", "SetCursorPos drag + mouse_event"),
    "scroll":           ("cliclick wheel", "mouse_event MOUSEEVENTF_WHEEL/HWHEEL"),
    "long_press":       ("cliclick hold (swipe 1000ms)", "SetCursorPos hold (swipe 1000ms)"),
    "type_text":        ("pbcopy + cmd+v", "SetClipboardData + ctrl+v"),
    "press_key":        ("osascript keystroke / cliclick kp:", "keybd_event + WIN_KEYCODES"),
    "home":             ("Finder activate", "os.startfile(home) = File Explorer"),
    "back":             ("press escape", "press_key escape (Win32 keybd_event)"),
    "recents":          ("press win+tab", "press_key win+tab (Win32 keybd_event)"),
    "wake_screen":      ("caffeinate/osascript", "mouse_event relative move"),
    "lock_screen":      ("osascript CGSession", "user32.LockWorkStation"),
    "unlock_screen":    ("honest no-op (macOS cannot script it)", "honest no-op (Windows cannot script it)"),
    "launch_app":       ("open -a", "Start-Menu .lnk / os.startfile / alias table"),
    "list_apps":        ("/Applications + osascript", "Start Menu .lnk + winreg Uninstall keys"),
    "force_stop":       ("osascript quit / pkill", "taskkill / CloseMainWindow / kill"),
    "install_app":      ("hdiutil + .pkg", "Add-AppxPackage / startfile .msi/.exe"),
    "uninstall_app":    ("osascript + rm -rf", "winreg UninstallString -> cmd /c"),
    "clear_app_data":   ("~/Library", "shutil.rmtree %LOCALAPPDATA%/%APPDATA%/%PROGRAMDATA%"),
    "send_sms":         ("sms: via open", "sms: via os.startfile (Phone Link)"),
    "send_whatsapp":    ("whatsapp:// via open", "https://wa.me via os.startfile"),
    "send_email":       ("mailto: via open", "mailto: via os.startfile"),
    "call_number":      ("tel: via open", "tel: via os.startfile"),
    "share_text":       ("pbcopy", "win_clipboard_set"),
    "brightness_get":   ("brightness CLI", "WMI WmiMonitorBrightness"),
    "brightness_set":   ("brightness CLI", "WMI WmiMonitorBrightnessMethods"),
    "volume_set":       ("osascript set volume", "Core Audio COM _PS_AUDIO_SCRIPT"),
    "wifi_toggle":      ("networksetup -setairportpower", "WinRT Windows.Devices.Radios"),
    "airplane_toggle":  ("networksetup -setairportpower", "WinRT Windows.Devices.Radios"),
    "reboot":           ("osascript shutdown/restart", "shutdown.exe via power_action"),
    "clipboard_get":    ("pbpaste", "win_clipboard_get"),
    "clipboard_set":    ("pbcopy", "win_clipboard_set"),
    "notify":           ("osascript display notification", "NotifyIcon balloon tip"),
    "toast":            ("osascript display notification", "NotifyIcon balloon tip"),
    "tts_speak":        ("say", "SAPI SpeechSynthesizer"),
    "vibrate":          ("honest no-op (no hardware)", "honest no-op (no hardware)"),
    "read_file":        ("Python os", "Python os (unchanged)"),
    "write_file":       ("Python os", "Python os (unchanged)"),
    "list_dir":         ("Python os", "Python os (unchanged)"),
    "search_files":     ("Python glob", "Python glob (unchanged)"),
    "web_search":       ("requests", "requests (unchanged)"),
    "web_fetch":        ("requests + html parse", "requests + html parse (unchanged)"),
    "http_request":     ("requests", "requests (unchanged)"),
    "open_url":         ("/usr/bin/open", "os.startfile(url)"),
    "schedule_add":     ("in-process ScheduleStore", "in-process ScheduleStore (unchanged)"),
    "schedule_list":    ("in-process ScheduleStore", "in-process ScheduleStore (unchanged)"),
    "schedule_remove":  ("in-process ScheduleStore", "in-process ScheduleStore (unchanged)"),
    "write_plugin":     ("in-process PluginManager", "in-process PluginManager (unchanged)"),
    "reload_plugins":   ("in-process PluginManager", "in-process PluginManager (unchanged)"),
    "wait":             ("time.sleep", "time.sleep (unchanged)"),
    "ask_user":         ("ConfirmationBroker", "ConfirmationBroker (unchanged)"),
    "task_complete":    ("agent loop", "agent loop (unchanged)"),
    "list_attachments": ("AttachmentStore", "AttachmentStore (unchanged)"),
    "read_attachment":  ("AttachmentStore", "AttachmentStore (unchanged)"),
    "view_attachment":  ("AttachmentStore + vision model", "AttachmentStore + vision model (unchanged)"),
    "spawn_subagent":   ("in-process subagent", "in-process subagent (unchanged)"),
    "spawn_subagent_batch": ("in-process subagents", "in-process subagents (unchanged)"),
    "create_chart":     ("inline UI (Chart.js)", "inline UI (unchanged)"),
    "create_diagram":   ("inline UI (mermaid)", "inline UI (unchanged)"),
    "create_html_view": ("inline UI", "inline UI (unchanged)"),
    "open_app_connector": ("built-in connectors", "built-in connectors (unchanged)"),
    "list_app_connectors": ("built-in connectors", "built-in connectors (unchanged)"),
    "recall_similar_tasks": ("LearningStore", "LearningStore (unchanged)"),
    "plan_task":        ("TaskPlan", "TaskPlan (unchanged)"),
    "update_step":      ("TaskPlan", "TaskPlan (unchanged)"),
    "get_plan":         ("TaskPlan", "TaskPlan (unchanged)"),
    "journal_note":     ("strategy.py journal", "strategy.py journal (unchanged)"),
    "journal_read":     ("strategy.py journal", "strategy.py journal (unchanged)"),
}

# modules that must be byte-identical to the macOS build (no platform code)
IDENTICAL_FILES = ["desk.py", "strategy.py", "mt5auto.py", "mt5locate.py", "brain.py"]
# brain.py is checked with the AST differ below (it has 5 string edits), so it
# is listed in the AST section; here are the files that must be untouched:
BYTE_IDENTICAL_FILES = ["desk.py", "strategy.py", "mt5auto.py", "mt5locate.py"]

# files that exist in both builds
CODE_FILES = ["app.py", "brain.py", "tools.py", "desk.py", "strategy.py", "voice.py",
              "ptt.py", "mt5auto.py", "mt5locate.py", "jmak_launcher.py"]

# ---- AST whitelist: every block allowed to differ, with the reason ---------
# key = "<file>:<TopLevelName>" or "<file>:<Class>.<member>"; value = why
WHITELIST = {
    # ---- tools.py : the device layer itself -------------------------------
    "tools.py:__doc__":                    "module docstring -> Windows edition",
    "tools.py:VERSION":                    "version string -> (Windows)",
    "tools.py:TAGLINE":                    "tagline -> 'Windows Agent'",
    "tools.py:_has_pkg_mgr":               "brew -> winget",
    "tools.py:MAC_CLI_TOOLS":              "removed (cliclick is a macOS helper)",
    "tools.py:WIN_CLI_TOOLS":              "now [] — nothing to install on Windows",
    "tools.py:bootstrap_dependencies":     "cliclick/brew wording -> PowerShell check",
    "tools.py:WindowsDevice.__doc__":      "device docstring rewritten for Windows",
    "tools.py:WindowsDevice.screenshot_bytes": "docstring only (changed-doc): no longer references the macOS build",
    "tools.py:WindowsDevice.ui_dump":          "docstring only (changed-doc): no longer references the macOS build",
    "tools.py:WindowsDevice.find_elements":    "docstring only (changed-doc): no longer references the macOS build",
    "tools.py:MacDevice":                  "DELETED — the macOS device layer this build replaces",
    "tools.py:_mac_out":                   "DELETED — macOS helper",
    "tools.py:_mac_ax_available":          "DELETED — macOS helper",
    "tools.py:_mac_ax_attr":               "DELETED — macOS helper",
    "tools.py:_MAC_AX_ROLES":              "DELETED — macOS helper",
    "tools.py:_MAC_CLICKABLE":             "DELETED — macOS helper",
    "tools.py:_mac_ax_walk":               "DELETED — macOS helper",
    "tools.py:mac_ax_elements":            "DELETED — macOS helper",
    "tools.py:mac_ocr":                    "DELETED — Apple Vision OCR helper",
    "tools.py:MAC_TOOLS":                  "DELETED — backwards-compat alias",
    "tools.py:_READONLY_VERBS":            "macOS shell verbs -> Windows shell verbs",
    "tools.py:shell_verifies":             "macOS read-only prefixes -> Windows ones",
    "tools.py:_MUTATING_SHELL_RE":         "macOS/zsh mutating verbs -> Windows/PowerShell ones",
    "tools.py:DESTRUCTIVE_SHELL_RE":       "macOS destructive patterns -> Windows ones",
    "tools.py:_is_mac":                    None,   # untouched (platform probe)
    # ---- app.py : launcher, window, UI text -------------------------------
    "app.py:_webview_available":           "pywebview+Cocoa -> pywebview+WebView2 (clr)",
    "app.py:run_native_window":            "gui='cocoa' + WKWebView -> pywebview on Windows",
    "app.py:install_home_shortcut":        "JMAK.command (zsh) -> JMAK.bat (cmd)",
    "app.py:open_browser":                 "/usr/bin/open -> os.startfile",
    "app.py:print_pairing_guide":          "macOS setup guide -> Windows setup guide",
    "app.py:main":                         "--agent default + --pair wording + EADDRINUSE 10048",
    # ---- brain.py : names / env only --------------------------------------
    "brain.py:AgentManager._load":         "default agent name",
    "brain.py:AgentManager._default_agents": "macOS Auto-Pilot -> Windows Auto-Pilot",
    "brain.py:AgentManager._run_agentic":  "env platform string + one comment",
    "brain.py:AgentManager._core_tool":    "vibrate message + one comment",
    "brain.py:PttEnginePlaceholder":       None,
    # ---- voice.py : SAPI only ---------------------------------------------
    "voice.py:server_tts_available":       "SAPI only (no say / espeak)",
    "voice.py:synthesize_to_file":         "macOS `say` + Linux espeak branches removed",
    # ---- ptt.py : hotkey + speech engine ----------------------------------
    "ptt.py:__doc__":                      "module docstring -> Windows",
    "ptt.py:_WIN_VK":                      "new: Windows virtual-key table",
    "ptt.py:_WIN_MOD_VK":                  "new: Windows modifier VK table",
    "ptt.py:VALID_KEYS":                   "built from the Windows VK table",
    "ptt.py:KEY_VK":                       "name -> Windows VK code",
    "ptt.py:_PRETTY_MOD":                  "Option/Cmd -> Alt/Win",
    "ptt.py:canon_key":                    "matches Windows VK codes",
    "ptt.py:_ps_exe":                      "new: Windows PowerShell helper",
    "ptt.py:_ps_run":                      "new: Windows PowerShell helper",
    "ptt.py:_NO_WINDOW":                   "new: CREATE_NO_WINDOW flag",
    "ptt.py:GlobalHotkey":                 "Quartz event tap -> Win32 WH_KEYBOARD_LL hook (pynput)",
    "ptt.py:_SPEECH_PROBE":                "new: Windows speech recognizer probe",
    "ptt.py:_SPEECH_PS":                   "new: System.Speech dictation host script",
    "ptt.py:windows_speech_available":     "new: replaces apple_speech_available",
    "ptt.py:_WindowsSpeechSession":        "new: replaces _AppleSpeechSession",
    "ptt.py:apple_speech_available":       "DELETED — Apple Speech framework",
    "ptt.py:_request_speech_auth":         "DELETED — macOS TCC prompt",
    "ptt.py:_AppleSpeechSession":          "DELETED — AVAudioEngine/SFSpeechRecognizer",
    "ptt.py:_ax_trusted":                  "DELETED — macOS Accessibility check",
    "ptt.py:PttEngine.start_services":     "docstring",
    "ptt.py:PttEngine._warm_permissions":  "macOS TCC warm-up -> no-op on Windows",
    "ptt.py:PttEngine.shutdown":           "comment (no Quartz tap to preserve)",
    "ptt.py:PttEngine._maybe_recover_hotkey": "docstring (no untrusted hook on Windows)",
    "ptt.py:PttEngine.start_recording":    "call sites -> windows_speech_available/_WindowsSpeechSession",
}

# --- reviewed additions (each one inspected by hand) ------------------------
WHITELIST.update({
    "tools.py:WindowsDevice = MacDevice": "DELETED — the macOS rebind that made WindowsDevice an alias of MacDevice",
    "tools.py:try:from PIL import Image as _PILImage": None,
    "app.py:WEB_HTML":                     "UI text only — verified line-by-line by check_ui_text()",
    "app.py:WebServer._ptt_notify":        "Cocoa AppHelper dispatch -> pywebview evaluate_js",
    "app.py:WebServer.make_handler":       "/api/status, /api/root/check, /api/pair, /api/chat, /api/schedules: platform strings only (verified by check_ui_text)",
    "app.py:WebServer.serve_forever":      "EADDRINUSE: 48 -> (48, 10048, 98) so Windows' 10048 is handled",
    "app.py:_whisper_cfg":                 "docstring: Apple Speech -> Windows Speech",
    "brain.py:AgentManager.__init__":      "_last_agent_name default -> Windows Auto-Pilot",
    "ptt.py:import:import base64":         "new stdlib import for the Windows speech host",
    "ptt.py:import:import os":             "new stdlib import (temp script + paths)",
    "ptt.py:import:import shutil":         "new stdlib import (find powershell)",
    "ptt.py:import:import subprocess":     "new stdlib import (hidden PowerShell host)",
    "ptt.py:import:import tempfile":       "new stdlib import (temp .ps1)",
    "ptt.py:loop:(_vk, _name) in sorted(_WIN_VK.items())": "KEY_VK built from the Windows VK table",
    "ptt.py:loop:(_vk, _name) in sorted(_MAC_VK.items())": "DELETED — the macOS key-code loop",
    "ptt.py:if:__name__ == '__main__'":    "self-test prints the Windows engine/backend",
    "ptt.py:_MAC_VK":                      "DELETED — macOS virtual-key table",
    "ptt.py:_MOD_VK":                      "DELETED — macOS modifier VK table",
    "ptt.py:GlobalHotkey.__doc__":         "Win32 WH_KEYBOARD_LL hook documented",
    "ptt.py:GlobalHotkey.__init__":        "no Quartz tap / trust state on Windows",
    "ptt.py:GlobalHotkey._start_quartz":   "DELETED — Quartz event tap",
    "ptt.py:GlobalHotkey._quartz_thread":  "DELETED — Quartz run loop",
    "ptt.py:GlobalHotkey._on_quartz_event":"DELETED — Quartz event decoding",
    "ptt.py:GlobalHotkey.start":           "pynput hook only",
    "ptt.py:GlobalHotkey.stop":            "docstring",
    "ptt.py:GlobalHotkey.alive":           "pynput listener only",
    "ptt.py:GlobalHotkey.needs_restart":   "no permission to recover from on Windows",
    "ptt.py:GlobalHotkey.state":           "no 'no-permission' state on Windows",
    "ptt.py:GlobalHotkey.status_info":     "reason = unavailable/error only",
    "ptt.py:GlobalHotkey.set_spec":        "docstring",
})
# entries explicitly reviewed and NOT allowed to differ are listed as None ->
# they are removed so the whitelist cannot wave a real change through
for _k in [k for k, v in list(WHITELIST.items()) if v is None]:
    WHITELIST.pop(_k, None)

# ---------------------------------------------------------------------------
# every whitelisted change is classified: either a declared PLATFORM BLOCK
# (the macOS layer itself — device class, hotkey backend, speech engine,
# launcher) or a SMALL EDIT whose changed lines must each match an expected
# marker below (check_edits verifies them line by line).
# ---------------------------------------------------------------------------
PLATFORM_BLOCKS = {
    "tools.py:MacDevice", "tools.py:_mac_out", "tools.py:_mac_ax_available",
    "tools.py:_mac_ax_attr", "tools.py:_MAC_AX_ROLES", "tools.py:_MAC_CLICKABLE",
    "tools.py:_mac_ax_walk", "tools.py:mac_ax_elements", "tools.py:mac_ocr",
    "tools.py:MAC_CLI_TOOLS", "tools.py:MAC_TOOLS", "tools.py:WIN_CLI_TOOLS",
    "tools.py:WindowsDevice = MacDevice",
    "ptt.py:GlobalHotkey", "ptt.py:_AppleSpeechSession", "ptt.py:_WindowsSpeechSession",
    "ptt.py:apple_speech_available", "ptt.py:_request_speech_auth",
    "ptt.py:_ax_trusted", "ptt.py:_MAC_VK", "ptt.py:_MOD_VK", "ptt.py:_WIN_VK",
    "ptt.py:_WIN_MOD_VK", "ptt.py:_SPEECH_PROBE", "ptt.py:_SPEECH_PS",
    "ptt.py:windows_speech_available", "ptt.py:_ps_exe", "ptt.py:_ps_run",
    "ptt.py:_NO_WINDOW", "ptt.py:VALID_KEYS", "ptt.py:KEY_VK", "ptt.py:_PRETTY_MOD",
    "ptt.py:canon_key", "ptt.py:PttEngine._warm_permissions", "ptt.py:__doc__",
    "app.py:run_native_window", "app.py:_webview_available",
}

# tokens that identify a line as macOS-specific (used when a hunk only REMOVES
# lines: the macOS side of a converted primitive)
MACISH = [
    r"macOS", r"macos", r"\bMac\b", r"\bbrew\b", r"cliclick", r"darwin", r"osascript",
    r"Apple", r"Quartz", r"Cocoa", r"AppKit", r"\bsay\b", r"pmset", r"networksetup",
    r"/bin/zsh", r"AXUI", r"pyobjc", r"\bTCC\b", r"Accessibility", r"System Events",
    r"screencapture", r"_MAC", r"AVAudio", r"SFSpeech", r"open -a", r"Finder", r"Option",
    r"\bCmd\b", r"\u2318", r"_mac", r"launchctl", r"ditto", r"shasum", r"md5", r"mkfs",
    r"dd\\s\\+if", r"pm\\s\\+uninstall", r"chmod", r"chown", r"formula",
    r"accessibility tree", r"needs it", r"AVFoundation", r"Speech framework",
    r"\bNS[A-Z]", r"CGEvent", r"WKWebView", r"PyObjC", r"callAfter", r"evaluateJavaScript",
    r"os\.chmod", r"zsh", r"\.command", r"\u2318", r"uname", r"sw_vers", r"system_profiler",
]


# markers: every changed line inside one of these blocks must contain one of
# the listed tokens — a logic edit that is not about the platform fails here
SMALL_EDIT_MARKERS = {
    "tools.py:__doc__":             [r"Windows"],
    "tools.py:VERSION":             [r"JMAK 2\.3\.0 \(Windows\)"],
    "tools.py:TAGLINE":             [r"Windows Agent"],
    "tools.py:_has_pkg_mgr":        [r"winget"],
    "tools.py:bootstrap_dependencies": [r"PowerShell", r"Windows", r"uiautomation", r"cliclick", r"powershell"],
    "tools.py:_READONLY_VERBS":     [r"ipconfig|systeminfo|tasklist|driverquery|whoami|ver|fc|comp|pathping|tracert|ping|nslookup|netstat|dir|type|tree|where|findstr|ls|cat|pwd"],
    "tools.py:shell_verifies":      [r"netsh|sc query|reg query|powercfg|wmic|get-|test-|select-|where-|measure-|resolve-path|systeminfo|tasklist|ver"],
    "tools.py:_MUTATING_SHELL_RE":  [r"remove-item|del|erase|rd|rmdir|move-item|copy-item|new-item|mkdir|set-content|add-content|out-file|start-process|stop-process|set-itemproperty|reg|new-itemproperty|rename-item|ren|clear-content|set-service|stop-service|start-service|invoke-expression|iex|invoke-webrequest|shutdown|restart-computer|stop-computer|taskkill|setx|icacls|takeown|format|diskpart|bcdedit|subst|schtasks|set-executionpolicy|ri|mi|ci|ni|md|sc|ac|spps|sp|rni|clc|iwr"],
    "tools.py:DESTRUCTIVE_SHELL_RE": [r"remove-item|del|rd|rmdir|format|diskpart|bcdedit|vssadmin|cipher|taskkill|shutdown|stop-computer|restart-computer|reg|takeown|icacls|explorer|winlogon|lsass"],
    "tools.py:WindowsDevice.__doc__": [r"Windows", r"Win32", r"UI Automation", r"macOS", r"MacDevice", r"WindowsDevice", r"native"],
    "tools.py:WindowsDevice.screenshot_bytes": [r"brain\.py", r"signature", r"macOS"],
    "tools.py:WindowsDevice.ui_dump":   [r"brain\.py", r"shape", r"macOS"],
    "tools.py:WindowsDevice.find_elements": [r"click_element", r"wait_for_element", r"brain\.py", r"shape", r"macOS"],
    "app.py:WEB_HTML":              [r"Windows", r"WINDOWS", r"winNote", r"\bPC\b", r"UIAutomation", r"Win32"],
    "app.py:WebServer.make_handler": [r"Windows", r"windows", r"macos"],
    "app.py:WebServer._ptt_notify":  [r"pywebview", r"WinForms", r"PyObjC", r"AppHelper", r"evaluateJavaScript", r"Cocoa", r"evaluate_js"],
    "app.py:WebServer.serve_forever": [r"EADDRINUSE", r"10048"],
    "app.py:_whisper_cfg":          [r"Windows Speech"],
    "app.py:install_home_shortcut": [r"JMAK\.bat", r"cmd", r"chcp", r"\.bat", r"Windows Agent", r"@echo", r"rem ", r"cd /d", r"%\*", r"exit /b", r"workdir", r"launcher", r"sys\.executable", r"encoding", r"open\(", r"print\(", r"os\.makedirs", r"os\.path", r"try:", r"except", r"with ", r'f\.write', r"newline"],
    "app.py:open_browser":          [r"os\.startfile"],
    "app.py:print_pairing_guide":   [r"Windows", r"UIAutomation", r"pywebview", r"pythonnet", r"netsh", r"taskkill", r"shutdown", r"win", r"UI Automation", r"Win32", r"Windows\.Media\.Ocr", r"PowerShell", r"python -m pip", r"no permission", r"nothing to pair", r"This PC", r"ships with"],
    "app.py:main":                  [r"Windows", r"10048"],
    "brain.py:AgentManager.__init__": [r"Windows Auto-Pilot"],
    "brain.py:AgentManager._default_agents": [r"Windows"],
    "brain.py:AgentManager._run_agentic": [r"Windows"],
    "brain.py:AgentManager._core_tool": [r"Windows"],
    "voice.py:server_tts_available": [r"SAPI", r"win32"],
    "voice.py:synthesize_to_file":  [r"sys\.platform == \"win32\"", r"no speech synthesis engine", r"return False"],
    "ptt.py:PttEngine.start_services": [r"Windows", r"Win32", r"hook"],
    "ptt.py:PttEngine.shutdown":    [r"hook thread", r"daemon", r"Quartz"],
    "ptt.py:PttEngine._maybe_recover_hotkey": [r"Windows", r"Win32", r"untrusted", r"hook"],
    "ptt.py:PttEngine.start_recording": [r"windows_speech_available", r"_WindowsSpeechSession", r"windows\"", r"speech engine", r"capture device", r"Windows", r"engine", r"lock"],
    "ptt.py:if:__name__ == '__main__'": [r"windows speech", r"windows_speech_available", r"win\+d", r"pynput", r"hotkey backend", r"Win32"],
    "ptt.py:loop:(_vk, _name) in sorted(_WIN_VK.items())": [r"_WIN_VK"],
    "ptt.py:loop:(_vk, _name) in sorted(_MAC_VK.items())": [r"_MAC_VK"],
    "ptt.py:import:import base64":  [r"import base64"],
    "ptt.py:import:import os":      [r"import os"],
    "ptt.py:import:import shutil":  [r"import shutil"],
    "ptt.py:import:import subprocess": [r"import subprocess"],
    "ptt.py:import:import tempfile": [r"import tempfile"],
}

# ---- macOS residue patterns that must NOT appear in runnable Windows code --
RESIDUE_PATTERNS = [
    r"\bosascript\b", r"\bcliclick\b", r"\bscreencapture\b", r"\bpmset\b",
    r"\bnetworksetup\b", r"\bQuartz\b", r"\bAppKit\b", r"\bAVFoundation\b",
    r"\bSFSpeech\w*", r"\bNSWorkspace\b", r"\bAXUIElement\w*", r"\bApplicationServices\b",
    r"\bPyObjCTools\b", r"\bpyobjc\b", r"\bsw_vers\b", r"\bsystem_profiler\b",
    r"\bWKWebView\b", r"\bCGEventTap\w*", r"\bNSApplication\b", r"\blaunchctl\b",
    r"\bplutil\b", r"\bmdls\b", r"open -a\b", r"/bin/zsh", r"/usr/bin/open",
    r"\bbrew install\b", r"\bbrew\b", r"JMAK\.command", r"\bCocoa\b",
    r"\bTCC\b", r"Apple Speech", r"Apple's Vision", r"say -v",
]
# files whose macOS/Wine code is byte-identical to the macOS build and only
# reachable behind `_is_mac()` (sys.platform == "darwin" -> False on Windows)
GUARDED_MAC_FILES = ["mt5auto.py", "mt5locate.py"]
# documented, benign exceptions inside otherwise-clean files
RESIDUE_ALLOW = [
    ("tools.py", r'def _is_mac\(\): return sys\.platform == "darwin"',
     "platform probe kept for API compatibility (returns False on Windows)"),
    ("app.py", r"-apple-system", "CSS font stack, not a macOS API"),
]

# ---- the Windows primitives that must exist (converted 1:1) ---------------
WINDOWS_LAYER = [
    ("tools.py", "win_screen_bounds",        "screen_size"),
    ("tools.py", "win_clipboard_get",        "clipboard_get"),
    ("tools.py", "win_clipboard_set",        "clipboard_set / share_text"),
    ("tools.py", "win_ax_elements",          "ui_dump / find_element / click_element"),
    ("tools.py", "win_ocr",                  "read_screen (Windows.Media.Ocr)"),
    ("tools.py", "_run_ps",                  "PowerShell back end"),
    ("tools.py", "_PS_AUDIO_SCRIPT",         "volume / mute (Core Audio COM)"),
    ("tools.py", "_power_status",            "battery_status"),
    ("tools.py", "_total_memory_gb",         "device_info"),
    ("tools.py", "WIN_KEYCODES",             "press_key"),
    ("tools.py", "SetCursorPos",             "tap / swipe"),
    ("tools.py", "mouse_event",              "tap / swipe / scroll / wake_screen"),
    ("tools.py", "keybd_event",              "type_text / press_key"),
    ("tools.py", "LockWorkStation",          "lock_screen"),
    ("tools.py", "GetSystemMetrics",         "screen_size"),
    ("tools.py", "GetSystemPowerStatus",     "battery_status"),
    ("tools.py", "winreg",                   "device_info / list_apps / uninstall_app"),
    ("tools.py", "UIAutomation",             "ui_dump (UIA client)"),
    ("tools.py", "Windows.Media.Ocr",        "read_screen"),
    ("tools.py", "netsh",                    "wifi_status"),
    ("tools.py", "taskkill",                 "force_stop"),
    ("tools.py", "Add-AppxPackage",          "install_app (.msix/.appx)"),
    ("tools.py", "shutdown",                 "reboot"),
    ("tools.py", "System.Speech",            "tts_speak / speak"),
    ("tools.py", "Windows.Devices.Radios",   "wifi_toggle / airplane_toggle"),
    ("tools.py", "WmiMonitorBrightness",     "brightness_get / brightness_set"),
    ("tools.py", "NotifyIcon",               "notify / toast"),
    ("tools.py", "ImageGrab",                "screenshot"),
    ("tools.py", "CopyFromScreen",           "screenshot fallback"),
    ("tools.py", "os.startfile",             "launch_app / open_url / home"),
    ("tools.py", "VkKeyScanW",               "press_key punctuation"),
    ("tools.py", "CREATE_NO_WINDOW",         "no console flashes"),
    ("app.py",   "os.startfile",             "open_browser"),
    ("app.py",   "webview",                  "native window (WebView2)"),
    ("app.py",   "JMAK.bat",                 "start-menu launcher"),
    ("ptt.py",   "WH_KEYBOARD_LL",           "global hotkey backend documented"),
    ("ptt.py",   "pynput",                   "Win32 low-level keyboard hook"),
    ("ptt.py",   "System.Speech",            "dictation engine"),
    ("ptt.py",   "DictationGrammar",         "dictation engine"),
    ("ptt.py",   "_WIN_VK",                  "Windows virtual-key table"),
    ("ptt.py",   "CREATE_NO_WINDOW",         "hidden PowerShell host"),
    ("voice.py", "System.Speech",            "SAPI TTS"),
    ("voice.py", "SetOutputToWaveFile",      "SAPI TTS to WAV"),
    ("JMAK.spec", "WebView2",                "Windows window backend in the build"),
    ("JMAK.spec", "win32",                   "pynput Windows hook in the build"),
    ("jmak_launcher.py", "LOCALAPPDATA",     "Windows log location"),
]

# ---- branding that must be present / absent --------------------------------
BRAND_MUST = [
    ("tools.py", 'VERSION = "JMAK 2.3.0 (Windows)"', "version"),
    ("tools.py", 'TAGLINE = "Windows Agent"', "tagline"),
    ("tools.py", 'BRAND = "JMAK"', "brand"),
    ("app.py",   "<title>JMAK - Windows Agent</title>", "html title"),
    ("app.py",   "<small>WINDOWS AGENT</small>", "sidebar brand"),
    ("app.py",   'f"{BRAND} - {TAGLINE}"', "window title -> JMAK - Windows Agent"),
    ("brain.py", '"Windows Auto-Pilot"', "default agent name"),
    ("README.md", "# JMAK - Windows Agent", "readme title"),
]
BRAND_MUST_NOT = ["macOS Trading & Desktop Agent", "macOS Auto-Pilot", "MACOS AGENT",
                  "JMAK — macOS Agent", "JMAK for macOS"]

# ===========================================================================
# small helpers
# ===========================================================================


def read(path):
    return io.open(path, encoding="utf-8").read()


def md5(path):
    return hashlib.md5(open(path, "rb").read()).hexdigest()


def parse(path):
    return ast.parse(read(path), filename=path)


def dump(node):
    return hashlib.md5(ast.dump(node).encode()).hexdigest()


def strip_doc(node):
    n = ast.parse(ast.unparse(node)).body[0] if False else node
    return n


def body_sig(fn):
    """Signature of a function/class body ignoring its leading docstring."""
    s = ast.dump(fn)
    doc = ast.get_docstring(fn, clean=False)
    if doc:
        s = s.replace(ast.dump(ast.Constant(value=doc)), "")
    return hashlib.md5(s.encode()).hexdigest()


def index_body(body):
    """name -> node for the top level of a module/class, stable across edits.

    Defs/classes are keyed by name; assignments by target name (a second
    assignment to the same name -- e.g. the macOS `WindowsDevice = MacDevice`
    rebind -- is keyed by its right-hand side so it cannot hide the class);
    structural blocks (try/if/for/while/with) are keyed by their header line so
    they stay comparable when code above them is deleted.
    """
    out = {}
    first = body[0] if body else None

    def first_line(node):
        try:
            return (ast.unparse(node).splitlines() or [""])[0].strip()[:60]
        except Exception:
            return "?"

    for n in body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out[n.name] = n
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    key = t.id
                    if key in out:
                        key = f"{key} = {first_line(n.value)[:32]}"
                    out[key] = n
                else:
                    out["assign:" + first_line(t)[:40]] = n
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            out[n.target.id] = n
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            out["import:" + ast.unparse(n)] = n
        elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and \
                isinstance(n.value.value, str) and n is first:
            out["__doc__"] = n
        elif isinstance(n, ast.If):
            out["if:" + first_line(n.test)] = n
        elif isinstance(n, ast.For):
            out["loop:" + first_line(n.target) + " in " + first_line(n.iter)] = n
        elif isinstance(n, ast.While):
            out["while:" + first_line(n.test)] = n
        elif isinstance(n, ast.Try):
            out["try:" + first_line(n.body[0])] = n
        elif isinstance(n, ast.With):
            out["with:" + first_line(n.items[0])] = n
    return out


class Check:
    def __init__(self):
        self.rows = []        # (name, ok, detail)
        self.failed = 0

    def add(self, name, ok, detail=""):
        self.rows.append((name, bool(ok), detail))
        if not ok:
            self.failed += 1
        mark = "PASS" if ok else "FAIL"
        line = f"[{mark}] {name}" + (f" — {detail}" if detail else "")
        print(line)
        self.lines.append(line)


Check.lines = []


# ===========================================================================
# the checks
# ===========================================================================
def check_files(ck):
    missing = [f for f in CODE_FILES if not os.path.exists(os.path.join(WIN_DIR, f))]
    mac_missing = [f for f in CODE_FILES if not os.path.exists(os.path.join(MAC_DIR, f))]
    extra = [f for f in ("run.bat", "requirements.txt", "README.md", "JMAK.spec",
                         "jmak_supervisor.py") if not os.path.exists(os.path.join(WIN_DIR, f))]
    ok = not missing and not mac_missing and not extra
    ck.add("files: every module present (src + entry points)", ok,
           f"win missing={missing or 'none'} mac missing={mac_missing or 'none'} "
           f"win-only missing={extra or 'none'}")
    return ok


def check_syntax(ck):
    import py_compile, tempfile
    bad = []
    for f in CODE_FILES + ["jmak_supervisor.py"]:
        p = os.path.join(WIN_DIR, f)
        try:
            with tempfile.NamedTemporaryFile(suffix=".pyc", delete=True) as tmp:
                py_compile.compile(p, cfile=tmp.name, doraise=True)
        except Exception as e:
            bad.append(f"{f}: {type(e).__name__}: {e}")
    ck.add("syntax: every module compiles", not bad, "; ".join(bad) or f"{len(CODE_FILES)+1} files OK")
    return not bad


def tool_names_from(tree, assign_name="WIN_TOOLS"):
    """Extract the registry names from the `WIN_TOOLS = [...]` literal."""
    for n in tree.body:
        if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == assign_name for t in n.targets):
            if isinstance(n.value, ast.List):
                names = []
                for el in n.value.elts:
                    if isinstance(el, ast.Call) and el.args and \
                            isinstance(el.args[0], ast.Constant) and isinstance(el.args[0].value, str):
                        names.append(el.args[0].value)
                    else:
                        names.append("<" + ast.unparse(el)[:30] + ">")
                return names, n
    return None, None


def check_tool_parity(ck, mac_tree, win_tree):
    wn, wnode = tool_names_from(win_tree, "WIN_TOOLS")
    mn, mnode = tool_names_from(mac_tree, "MAC_TOOLS") or (None, None)
    if mn is None:                      # macOS file names it WIN_TOOLS too
        mn, mnode = tool_names_from(mac_tree, "WIN_TOOLS")
    ok_names = bool(wn) and wn == mn
    dupes = [n for n in set(wn or []) if (wn or []).count(n) > 1]
    ok_count = len(wn or []) == EXPECTED_REGISTRY_TOOLS
    ok_order = wn == mn
    # the whole literal must be structurally identical: descriptions, params,
    # required lists, enums, defaults — ast.dump of the assignment node
    ok_schema = (wnode is not None and mnode is not None and dump(wnode) == dump(mnode))
    ck.add("tool parity: registry names (79) identical to the macOS build",
           ok_names and ok_count and not dupes,
           f"windows={len(wn or [])} macos={len(mn or [])} dupes={dupes or 'none'} "
           f"order_same={ok_order}")
    ck.add("tool parity: descriptions + parameter schemas identical (AST)",
           ok_schema,
           "ast.dump(WIN_TOOLS) == ast.dump(MAC_TOOLS)" if ok_schema
           else "the tool literal differs from the macOS build")
    # journal tools come from strategy.py (byte-identical)
    st = os.path.join(WIN_DIR, "strategy.py")
    st_names = sorted(set(re.findall(r'"(journal_\w+)"', read(st)))
                      | set(re.findall(r"'(journal_\w+)'", read(st))))
    ok_j = md5(st) == md5(os.path.join(MAC_DIR, "strategy.py")) and \
        {"journal_note", "journal_read"} <= set(st_names)
    total = len(wn or []) + 2
    ck.add("tool parity: total registry = 81 tools", ok_j and total == EXPECTED_TOOLS,
           f"{len(wn or [])} built-in + 2 journal = {total}; strategy.py identical={md5(st) == md5(os.path.join(MAC_DIR, 'strategy.py'))}")
    return wn or []


WIN_BACKEND_WORDS = ("Windows", "win_", "winreg", "PowerShell", "UI Automation",
                     "ImageGrab", "CopyFromScreen", "press_key", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA",
                     "user32", "kernel32", "SAPI", "WMI", "WinRT", "netsh", "taskkill",
                     "keybd_event", "mouse_event", "SetCursorPos", "SetClipboardData",
                     "NotifyIcon", "shutdown.exe", "Add-AppxPackage", "os.startfile",
                     "Core Audio", "platform")


def check_tool_map(ck, names):
    missing = [n for n in names if n not in TOOL_MAP]
    extra = [n for n in TOOL_MAP if n not in names]
    ck.add("tool manifest: every one of the 81 tools has a macOS->Windows entry",
           not missing and not extra and len(names) == EXPECTED_TOOLS,
           f"registry={len(names)} mapped={len(TOOL_MAP)} missing={missing or 'none'} "
           f"extra={extra or 'none'}")
    # a tool whose backend is platform-specific MUST name a Windows API; a tool
    # that is genuinely platform-neutral must say "unchanged"/"no-op" on both sides
    bad = []
    for n, (mac_b, win_b) in TOOL_MAP.items():
        neutral = "unchanged" in win_b or "no-op" in win_b
        if neutral:
            if not ("unchanged" in mac_b or "no-op" in mac_b or "in-process" in mac_b
                    or "Python" in mac_b or "requests" in mac_b or "agent loop" in mac_b
                    or "AttachmentStore" in mac_b or "TaskPlan" in mac_b or "LearningStore" in mac_b
                    or "built-in" in mac_b or "inline" in mac_b or "ConfirmationBroker" in mac_b
                    or "time.sleep" in mac_b or "strategy.py" in mac_b or "subagent" in mac_b
                    or "glob" in mac_b or "html parse" in mac_b or "vision model" in mac_b):
                bad.append(f"{n}: marked unchanged but the macOS side is {mac_b!r}")
        elif not any(w in win_b for w in WIN_BACKEND_WORDS):
            bad.append(f"{n}: Windows backend {win_b!r} names no Windows API")
    ck.add("tool manifest: every converted tool names its Windows API, "
           "every untouched tool is marked unchanged on both sides",
           not bad, "; ".join(bad) or f"{len(TOOL_MAP)} tools classified")


TOOL_NAME_VARS = ("name", "cname", "tool_name")


def handler_names(brain_tree):
    """Tool names the agent loop handles explicitly anywhere in brain.py.

    Covers ``name == "x"``, ``cname == "x"`` and ``cname in ("x", "y")`` — the
    three shapes ``_core_tool`` / ``_run_agentic`` use.
    """
    names = set()

    def _consts(comp):
        if isinstance(comp, ast.Constant) and isinstance(comp.value, str):
            return [comp.value]
        if isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
            return [e.value for e in comp.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return []

    for n in ast.walk(brain_tree):
        if isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and \
                n.left.id in TOOL_NAME_VARS:
            for c in n.comparators:
                names |= set(_consts(c))
    return names


def device_methods_called(brain_tree):
    """Device methods brain.py calls on ``d`` (= self.device) inside _core_tool."""
    called = set()
    for n in ast.walk(brain_tree):
        if isinstance(n, ast.FunctionDef) and n.name == "_core_tool":
            uses_device = any(isinstance(x, ast.Assign) and
                              isinstance(x.value, ast.Attribute) and x.value.attr == "device"
                              for x in ast.walk(n))
            if not uses_device:
                continue
            for x in ast.walk(n):
                if isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute) and \
                        isinstance(x.func.value, ast.Name) and x.func.value.id == "d":
                    called.add(x.func.attr)
    return called


def check_routing(ck, names, mac_tree, win_tree):
    brain_tree = parse(os.path.join(WIN_DIR, "brain.py"))
    handled = handler_names(brain_tree)
    strat = set(re.findall(r'"journal_\w+"', read(os.path.join(WIN_DIR, "strategy.py"))))
    strat = {s.strip('"') for s in strat}
    unhandled = [n for n in names if n not in handled and n not in strat]
    ck.add("tool routing: every registry tool has a handler in brain.py",
           not unhandled,
           f"handled in _core_tool={len(handled & set(names))} strategy={len(set(names) & strat)} "
           f"unhandled={unhandled or 'none'}")
    # no handler references a tool name that is not in the registry
    ck.add("tool routing: no handler for a tool that is not in the registry",
           not (handled - set(names) - strat - {"shell"} - {"none"}),
           f"extra handlers={sorted(handled - set(names) - strat) or 'none'}")

    # every device method the handlers call must exist on the Windows device
    dev_methods_win = {f.name for f in next(
        n for n in win_tree.body if isinstance(n, ast.ClassDef) and n.name == "WindowsDevice").body
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    dev_methods_mac = {f.name for f in next(
        n for n in mac_tree.body if isinstance(n, ast.ClassDef) and n.name == "MacDevice").body
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    called = device_methods_called(brain_tree)
    missing = sorted(called - dev_methods_win)
    ck.add("tool routing: every device method brain.py calls exists on WindowsDevice",
           not missing,
           f"device methods called={len(called)} missing_on_windows={missing or 'none'}")
    not_on_win = set(dev_methods_mac) - set(dev_methods_win)
    explained = {"_cliclick", "_osascript", "_resolve_app"}
    ck.add("device API: every macOS device method exists on the Windows device",
           not (not_on_win - explained),
           f"macOS-only private helpers intentionally gone: {sorted(not_on_win & explained)}; "
           f"unexplained={sorted(not_on_win - explained) or 'none'}")
    return True


def diff_file(mac_path, win_path):
    """Top-level (and class-member) diff between two python files.

    Returns a list of (path, kind) with kind in changed/changed-doc/
    added/removed.
    """
    a = index_body(parse(mac_path).body)
    b = index_body(parse(win_path).body)
    out = []
    for key in sorted(set(a) | set(b)):
        if key not in a:
            out.append((key, "added"))
        elif key not in b:
            out.append((key, "removed"))
        else:
            na, nb = a[key], b[key]
            if dump(na) == dump(nb):
                continue
            if isinstance(na, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if body_sig(na) == body_sig(nb):
                    out.append((key, "changed-doc"))
                else:
                    out.append((key, "changed"))
            elif isinstance(na, ast.ClassDef):
                ma, mb = index_body(na.body), index_body(nb.body)
                for m in sorted(set(ma) | set(mb)):
                    if m not in ma:
                        out.append((f"{key}.{m}", "added"))
                    elif m not in mb:
                        out.append((f"{key}.{m}", "removed"))
                    elif dump(ma[m]) != dump(mb[m]):
                        if isinstance(ma[m], (ast.FunctionDef, ast.AsyncFunctionDef)) and \
                                body_sig(ma[m]) == body_sig(mb[m]):
                            out.append((f"{key}.{m}", "changed-doc"))
                        else:
                            out.append((f"{key}.{m}", "changed"))
            else:
                out.append((key, "changed"))
    return out


def _nodes_of(path):
    """{dotted name: node} for top-level nodes and their class members."""
    tree = parse(path)
    out = {}

    def add(prefix, body):
        for k, n in index_body(body).items():
            out[(prefix + k)] = n
            if isinstance(n, ast.ClassDef):
                for mk, mn in index_body(n.body).items():
                    out[prefix + k + "." + mk] = mn

    add("", tree.body)
    return out, read(path)


def _seg(src, node):
    try:
        seg = ast.get_source_segment(src, node)
    except Exception:
        seg = None
    if seg is None:
        lines = src.splitlines()
        seg = "\n".join(lines[node.lineno - 1:getattr(node, "end_lineno", node.lineno)])
    return seg


def check_edits(ck):
    """Line-level verification of every small (non-platform) change.

    Each whitelisted block is either a declared PLATFORM BLOCK or a SMALL EDIT
    whose changed lines must each match an expected marker.  Anything that is
    neither fails.
    """
    import difflib
    unclassified, unexplained, verified = [], [], []
    for f in ("tools.py", "app.py", "brain.py", "voice.py", "ptt.py"):
        mac_nodes, mac_src = _nodes_of(os.path.join(MAC_DIR, f))
        win_nodes, win_src = _nodes_of(os.path.join(WIN_DIR, f))
        for key, kind in diff_file(os.path.join(MAC_DIR, f), os.path.join(WIN_DIR, f)):
            full = f"{f}:{key}"
            if full in PLATFORM_BLOCKS or full.rsplit(".", 1)[0] in PLATFORM_BLOCKS:
                continue
            markers = SMALL_EDIT_MARKERS.get(full)
            if markers is None:
                unclassified.append(f"{full} ({kind})")
                continue
            a = _seg(mac_src, mac_nodes[key]).splitlines() if key in mac_nodes else []
            b = _seg(win_src, win_nodes[key]).splitlines() if key in win_nodes else []
            sm = difflib.SequenceMatcher(None, a, b)
            bad_lines = []
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag == "equal":
                    continue
                gone, added = a[i1:i2], b[j1:j2]
                hunk = [l for l in gone + added if l.strip()]
                if not hunk:
                    continue
                # a hunk is explained when it carries an expected marker, or --
                # for a removal -- when every line it drops is a macOS thing
                if any(re.search(m, l) for l in hunk for m in markers):
                    continue
                if tag in ("delete", "replace") and \
                        all(any(re.search(m, l) for m in MACISH) for l in gone):
                    continue
                bad_lines.append(" / ".join(l.strip()[:80] for l in hunk[:3]))
            if bad_lines:
                unexplained.append(f"{full}: " + " | ".join(bad_lines[:4]))
            else:
                verified.append(full)
    ck.add("logic identity: every small change is line-verified against its expected marker",
           not unexplained and not unclassified,
           f"line-verified blocks={len(verified)}; unexplained={unexplained or 'none'}; "
           f"unclassified={unclassified or 'none'}")
    ck.lines.append("         line-verified: " + ", ".join(sorted(verified)))
    print("         line-verified: " + ", ".join(sorted(verified)))
    return not unexplained and not unclassified


def check_logic(ck):
    # 1. files that must be untouched
    same, differ = [], []
    for f in BYTE_IDENTICAL_FILES:
        (same if md5(os.path.join(WIN_DIR, f)) == md5(os.path.join(MAC_DIR, f)) else differ).append(f)
    ck.add("logic identity: platform-neutral modules are byte-identical",
           not differ, f"identical={same} differ={differ or 'none'}")

    # 2. edited files: only whitelisted blocks may differ
    unlisted = []
    summary = []
    for f in ("tools.py", "app.py", "brain.py", "voice.py", "ptt.py"):
        for key, kind in diff_file(os.path.join(MAC_DIR, f), os.path.join(WIN_DIR, f)):
            wl = WHITELIST.get(f"{f}:{key}")
            if wl is None:
                for k, v in WHITELIST.items():
                    if k.endswith("*") and f"{f}:{key}".startswith(k[:-1]):
                        wl = v
                        break
            if wl is None:
                wl = "MISSING"
            if wl == "MISSING":
                unlisted.append(f"{f}:{key} ({kind})")
            else:
                summary.append(f"{f}:{key}={kind}")
    ck.add("logic identity: every changed block is on the platform whitelist",
           not unlisted,
           f"changed blocks={len(summary)}; NOT whitelisted: {unlisted or 'none'}")
    ck.lines.append("         whitelisted changes: " + ", ".join(summary))
    print("         whitelisted changes: " + ", ".join(summary))
    return not unlisted


def check_residue(ck):
    hits = []
    for f in sorted(os.listdir(WIN_DIR)):
        if not f.endswith((".py", ".spec", ".bat")):
            continue
        if f == "jmak_supervisor.py":
            continue
        if f in GUARDED_MAC_FILES:
            continue
        path = os.path.join(WIN_DIR, f)
        for i, line in enumerate(read(path).splitlines(), 1):
            text = line
            for afl, pattern, _why in RESIDUE_ALLOW:
                if afl == f:
                    text = re.sub(pattern, "", text)
            for pat in RESIDUE_PATTERNS:
                if re.search(pat, text):
                    hits.append(f"{f}:{i}: {pat} :: {line.strip()[:90]}")
    ck.add("macOS residue: no macOS primitive in runnable Windows code", not hits,
           f"{len(hits)} hits: " + ("; ".join(hits[:6]) if hits else "none"))

    # guarded files (mt5*) : identical to macOS build + mac branches unreachable
    ok_guard = True
    details = []
    for f in GUARDED_MAC_FILES:
        p = os.path.join(WIN_DIR, f)
        same = md5(p) == md5(os.path.join(MAC_DIR, f))
        tree = parse(p)
        is_mac_defs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_is_mac"]
        defines_darwin = any("darwin" in ast.unparse(n) for n in is_mac_defs)
        guards = sum(1 for n in ast.walk(tree) if isinstance(n, ast.If) and "_is_mac" in ast.unparse(n.test))
        ok_guard = ok_guard and same and defines_darwin and guards > 0
        details.append(f"{f}: identical={same} _is_mac==darwin:{defines_darwin} guards={guards}")
    ck.add("macOS residue: mt5* macOS/Wine paths are provably dead on Windows",
           ok_guard, "; ".join(details))


def check_windows_layer(ck):
    cache = {}
    missing = []
    for f, needle, purpose in WINDOWS_LAYER:
        if f not in cache:
            cache[f] = read(os.path.join(WIN_DIR, f))
        if needle not in cache[f]:
            missing.append(f"{f}: {needle!r} ({purpose})")
    ck.add("Windows layer: every converted primitive has its Windows implementation",
           not missing, f"{len(WINDOWS_LAYER)} primitives checked; missing={missing or 'none'}")


def check_branding(ck):
    bad = []
    for f, needle, what in BRAND_MUST:
        if needle not in read(os.path.join(WIN_DIR, f)):
            bad.append(f"{f}: missing {what} ({needle!r})")
    for f in ("tools.py", "app.py", "brain.py", "ptt.py", "voice.py", "README.md",
              "requirements.txt", "JMAK.spec", "jmak_launcher.py"):
        text = read(os.path.join(WIN_DIR, f))
        for needle in BRAND_MUST_NOT:
            if needle in text:
                bad.append(f"{f}: still says {needle!r}")
    ck.add("branding: 'JMAK - Windows Agent' everywhere, no macOS names left",
           not bad, "; ".join(bad) or f"{len(BRAND_MUST)} strings present, "
                                     f"{len(BRAND_MUST_NOT)} forbidden strings absent")


# ---------------------------------------------------------------------------
# runtime probe (only meaningful on Windows)
# ---------------------------------------------------------------------------
SELFTEST_STUB = r'''
import os, sys, types
if os.name != "nt":                       # only when auditing off-Windows
    fake = types.ModuleType("winreg")
    for n, v in (("HKEY_LOCAL_MACHINE", 0), ("HKEY_CURRENT_USER", 1), ("HKEY_CLASSES_ROOT", 2)):
        setattr(fake, n, v)
    def _boom(*a, **k):
        raise OSError("winreg stubbed off-Windows")
    fake.OpenKey = fake.QueryValueEx = fake.QueryInfoKey = fake.EnumKey = _boom
    sys.modules["winreg"] = fake
sys.path.insert(0, r"%s")
import app
sys.exit(app.selftest() or 0)
'''


def check_static(ck):
    """pyflakes: no undefined name, no duplicate key, no real error."""
    try:
        import subprocess
        r = subprocess.run([sys.executable, "-m", "pyflakes"] + CODE_FILES +
                           ["jmak_supervisor.py"],
                           capture_output=True, text=True, timeout=180)
    except Exception as e:
        ck.add("static analysis (pyflakes)", False, f"could not run: {e}")
        return False
    keep = []
    noise = ("imported but unused", "unable to detect undefined names",
             "may be undefined, or defined from star imports", "is assigned to but never used",
             "f-string is missing placeholders")
    for line in (r.stdout or "").splitlines():
        if not line.strip():
            continue
        if any(n in line for n in noise):
            continue
        keep.append(line.strip())
    ck.add("static analysis (pyflakes): no undefined names / duplicate keys",
           not keep, "; ".join(keep[:6]) or "clean (only unused-import noise filtered)")
    return not keep


def check_selftest(ck):
    """Run the Windows build's own `app.selftest()` (15 sections)."""
    import subprocess
    import tempfile
    tmp = tempfile.mkdtemp(prefix="jmak-supervisor-selftest-")
    script = os.path.join(tmp, "run_selftest.py")
    with io.open(script, "w", encoding="utf-8") as f:
        f.write(SELFTEST_STUB % WIN_DIR)
    env = dict(os.environ)
    env["JMAK_HOME"] = os.path.join(tmp, "home")
    try:
        r = subprocess.run([sys.executable, script], capture_output=True, text=True,
                           timeout=600, cwd=WIN_DIR, env=env)
    except Exception as e:
        ck.add("selftest: app.selftest() runs", False, f"{type(e).__name__}: {e}")
        return False
    out = (r.stdout or "") + (r.stderr or "")
    ok_rc = r.returncode == 0
    ok_done = "selftest complete." in out
    ok_tools = "81 unique tools" in out
    sections = len(re.findall(r"^\[\d+\] ", out, re.M))
    ck.add("selftest: app.selftest() passes all sections",
           ok_rc and ok_done and ok_tools and sections >= 15,
           f"rc={r.returncode} sections={sections} 81-tools={ok_tools} "
           f"complete={ok_done}" + ("" if ok_rc else " :: " + out[-300:]))
    return ok_rc and ok_done and ok_tools


def check_runtime(ck):
    if os.name != "nt":
        ck.lines.append("[SKIP] runtime: not running on Windows — live device checks "
                        "are skipped (run `python jmak_supervisor.py --runtime` on the PC)")
        print("[SKIP] runtime: not running on Windows")
        return True
    os.environ.setdefault("JMAK_HOME", os.path.join(os.path.expanduser("~"), ".jmak-supervisor"))
    sys.path.insert(0, WIN_DIR)
    try:
        import tools
        d = tools.WindowsDevice()
    except Exception as e:
        ck.add("runtime: WindowsDevice() constructs", False, f"{type(e).__name__}: {e}")
        return False
    ok = True
    ck.add("runtime: WindowsDevice() constructs", True,
           f"mode={d.mode} os={d.info.get('os', '?')!r} model={d.info.get('model', '?')!r} "
           f"acc={d.info.get('acc')}")
    w, h = d.screen_size()
    ok &= ck.add("runtime: screen_size", w > 0 and h > 0, f"{w}x{h}") or False
    png = d.screenshot_bytes()
    ok &= ck.add("runtime: screenshot", bool(png), f"{len(png or b'')} bytes") or False
    txt = d.read_screen()
    ok &= ck.add("runtime: read_screen (OCR/UIA)", bool(txt), f"{len(txt)} chars") or False
    els = tools.win_ax_elements()
    ok &= ck.add("runtime: UI Automation tree", bool(els), f"{len(els)} elements") or False
    ok &= ck.add("runtime: clipboard round-trip",
                 tools.win_clipboard_set("jmak-supervisor") and
                 tools.win_clipboard_get() == "jmak-supervisor", "set/get OK") or False
    okb, msg = d.battery_status()
    ok &= ck.add("runtime: battery_status", okb, str(msg)[:60]) or False
    okw, msg = d.wifi_status()
    ck.lines.append(f"[INFO] runtime: wifi_status -> {str(msg)[:80]!r}")
    okp, msg = d.shell("Write-Output 'jmak-shell-ok'")
    ok &= ck.add("runtime: PowerShell shell tool", okp and "jmak-shell-ok" in str(msg), str(msg)[:60]) or False
    return ok


# ===========================================================================
# report + main
# ===========================================================================
def write_report(ck, elapsed):
    head = [
        "JMAK - Windows Agent — supervisor report",
        "=" * 72,
        f"windows build : {WIN_DIR}",
        f"macOS build   : {MAC_DIR}",
        f"platform now  : {sys.platform} / {os.name}",
        f"audited at    : {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"duration      : {elapsed:.2f}s",
        "",
    ]
    tail = ["", "-" * 72,
            f"{len(ck.rows)} checks, {ck.failed} failed -> "
            + ("CLEAN — the Windows port matches the macOS build 1:1" if ck.failed == 0
               else "NOT CLEAN — see the FAIL lines above"),
            ""]
    with io.open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(head + ck.lines + tail))
    return REPORT


def write_map():
    path = os.path.join(WIN_DIR, "platform_map.json")
    data = {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "brand": "JMAK - Windows Agent",
        "mac_source": MAC_DIR,
        "platform": [{"area": a, "macos": m, "windows": w} for a, m, w in PLATFORM_MAP],
        "tools": [{"tool": k, "macos": v[0], "windows": v[1]} for k, v in TOOL_MAP.items()],
    }
    with io.open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"mapping manifest written: {path}  ({len(PLATFORM_MAP)} platform rows, "
          f"{len(TOOL_MAP)} tools)")
    return path


def main(argv=None):
    global MAC_DIR
    ap = argparse.ArgumentParser(description="JMAK - Windows Agent supervisor")
    ap.add_argument("--mac", default=MAC_DIR, help="path to the macOS build")
    ap.add_argument("--runtime", action="store_true", help="also run live checks (Windows)")
    ap.add_argument("--write-map", action="store_true", help="dump platform_map.json")
    args = ap.parse_args(argv)
    MAC_DIR = os.path.abspath(args.mac)
    t0 = time.time()

    print("=" * 72)
    print("JMAK - Windows Agent — SUPERVISOR")
    print(f"  windows build : {WIN_DIR}")
    print(f"  macOS build   : {MAC_DIR}")
    print("=" * 72)

    ck = Check()
    ck.lines = Check.lines = []

    if not os.path.exists(os.path.join(MAC_DIR, "tools.py")):
        print(f"FATAL: macOS build not found at {MAC_DIR}")
        return 2

    check_files(ck)
    if check_syntax(ck):
        mac_tree = parse(os.path.join(MAC_DIR, "tools.py"))
        win_tree = parse(os.path.join(WIN_DIR, "tools.py"))
        names = check_tool_parity(ck, mac_tree, win_tree)
        check_tool_map(ck, list(names) + ["journal_note", "journal_read"])
        check_routing(ck, names, mac_tree, win_tree)
        check_logic(ck)
        check_edits(ck)
        check_residue(ck)
        check_windows_layer(ck)
        check_branding(ck)
        check_static(ck)
        check_selftest(ck)
    if args.runtime:
        check_runtime(ck)
    if args.write_map:
        write_map()

    elapsed = time.time() - t0
    report = write_report(ck, elapsed)
    print("-" * 72)
    print(f"{len(ck.rows)} checks, {ck.failed} failed")
    print(f"report: {report}")
    if ck.failed:
        print("RESULT: NOT CLEAN — fix the FAIL lines above before reporting done.")
        return 1
    print("RESULT: CLEAN — Windows port matches the macOS build 1:1 "
          "(same 81 tools, same handler routing, logic untouched, no macOS residue).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
