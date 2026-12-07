"""Offline portable-runtime check; no account or learning events are used."""
import json
import subprocess
import tempfile
from pathlib import Path


def hide_private_console():
    """Hide a launcher-created console, leaving a user's existing terminal alone."""
    import ctypes
    import os
    try:
        processes = (ctypes.c_ulong * 2)()
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetConsoleWindow.restype = ctypes.c_void_p
        count = kernel.GetConsoleProcessList(processes, len(processes))
        if count == 1 and processes[0] == os.getpid():
            window = kernel.GetConsoleWindow()
            if window:
                user = ctypes.WinDLL('user32', use_last_error=True)
                user.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
                user.ShowWindow(window, 0)
    except (AttributeError, OSError):
        pass


def self_test(root):
    import tkinter as tk
    from tkinter import ttk
    from playwright.sync_api import sync_playwright
    from .runner import launch
    from .ui import worker_command
    result = {}
    try:
        window = tk.Tk()
        window.withdraw()
        ttk.Checkbutton(window, text="Runtime check").pack()
        window.update_idletasks()
        window.destroy()
        result['tk'] = True
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
            context = launch(p, Path(tmp))
            try:
                page = context.pages[0]
                page.set_content('<title>portable-runtime</title>')
                result['playwright_browser'] = page.title() == 'portable-runtime'
            finally:
                context.close()
        child = subprocess.run([*worker_command(root, 'auth'), '--help'], capture_output=True,
                               timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
        result['worker'] = child.returncode == 0
        result['ok'] = all(result.values())
    except Exception as exc:
        result.update(ok=False, error=type(exc).__name__)
    print(json.dumps(result), flush=True)
    return 0 if result['ok'] else 1
