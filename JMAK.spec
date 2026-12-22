# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for **JMAK.exe** (Windows)

    pyinstaller --noconfirm --clean JMAK.spec

Produces  dist\\JMAK\\JMAK.exe  — a windowed Windows app that

  * opens JMAK in its own window (pywebview / WebView2 — Edge Chromium) with no
    browser tab,
  * shows no console window,
  * bundles pynput (the Win32 WH_KEYBOARD_LL hook behind the push-to-talk key),
    the Whisper fallback and pywebview's Windows backends,
  * needs no macOS framework and no permission strings: Win32 input, UI
    Automation, Windows.Media.Ocr, SAPI speech, PowerShell and netsh are all
    part of Windows.
"""
import os

from PyInstaller.utils.hooks import collect_all

PROJECT = os.path.abspath(".")

# ── pywebview: its JS + localization data files ──
wv_datas, wv_binaries, wv_hidden = collect_all("webview")

# ── lazily imported modules the bundler cannot see by scanning ──
hidden = [
    # the app's own modules (imported by app.py, listed for safety)
    "tools", "brain", "voice", "strategy", "desk", "mt5auto", "mt5locate", "ptt",
    # pywebview on Windows: WinForms + WebView2 (Edge Chromium) through pythonnet
    "clr", "webview.platforms.winforms", "webview.platforms.edgechromium",
    "webview.platforms.mshtml", "Microsoft.Web.WebView2.Core",
    "Microsoft.Web.WebView2.WinForms",
    # global push-to-talk key: Win32 low-level keyboard hook
    "pynput", "pynput.keyboard", "pynput.keyboard._win32",
    "pynput.mouse", "pynput.mouse._win32", "pynput._util", "pynput._util.win32",
    # hold-to-talk Whisper fallback
    "sounddevice", "numpy",
    # webview dependencies
    "bottle", "proxy_tools", "typing_extensions",
    # misc
    "requests", "PIL", "PIL.Image",
] + list(wv_hidden)

a = Analysis(
    ["jmak_launcher.py"],
    pathex=[PROJECT],
    binaries=list(wv_binaries),
    datas=list(wv_datas),
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "PyQt5", "PyQt6", "PySide2", "PySide6", "wx", "gi"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="JMAK",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,               # ← no console window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="JMAK",
)
