"""
JMAK - Windows Agent — launcher used by the frozen .exe
=======================================================
The bundled app runs windowed: there is no console, so ``sys.stdout`` and
``sys.stderr`` are ``None``.  This launcher sends them to a log file
(``%LOCALAPPDATA%\\JMAK\\logs\\jmak.log``) and then starts the real app.

Run ``python app.py`` while developing — this file is only the frozen entry
point (see ``JMAK.spec``).
"""
from __future__ import annotations

import os
import sys
import time


def _log_dir() -> str:
    """%LOCALAPPDATA%\\JMAK\\logs (falls back to the user profile)."""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "JMAK", "logs")


def _bootstrap_logging() -> None:
    """Redirect stdout/stderr to a log file when running as the bundled app.

    A windowed .exe has no console: the streams are None (or NUL), so every
    ``print`` would be lost.  When frozen we always log to
    ``%LOCALAPPDATA%\\JMAK\\logs\\jmak.log`` instead.
    """
    if not getattr(sys, "frozen", False) and sys.stdout is not None and sys.stderr is not None:
        return
    try:
        folder = _log_dir()
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "jmak.log")
        try:
            if os.path.exists(path) and os.path.getsize(path) > 2 * 1024 * 1024:
                os.replace(path, path + ".1")
        except Exception:
            pass
        fh = open(path, "a", buffering=1, encoding="utf-8", errors="replace")
        fh.write("\n==== %s — JMAK starting ====\n"
                 % time.strftime("%Y-%m-%d %H:%M:%S"))
        # a windowed build usually has None or NUL streams — always log
        sys.stdout = fh
        sys.stderr = fh
    except Exception:
        pass


_bootstrap_logging()

import app  # noqa: E402  (import after the streams exist)


def _run() -> int:
    try:
        return int(app.main() or 0)
    except SystemExit as e:                                   # argparse --help etc.
        return int(e.code or 0)
    except Exception:
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(_run())
