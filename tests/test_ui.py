import json
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from afk_zen.ui import gui


class ModeUITests(unittest.TestCase):
    def test_timer_mode_hides_course_controls_and_keeps_shared_features(self):
        import tkinter as tk
        from tkinter import ttk
        original = tk.Tk
        results = []
        failures = []
        with tempfile.TemporaryDirectory() as tmp:
            root_path = Path(tmp)
            def factory():
                window = original()
                schedule = window.after
                window.after = lambda delay, callback=None, *args: ("auth-check-suppressed" if delay == 300 else schedule(delay, callback, *args))
                def inspect():
                    try:
                        def descendants(widget):
                            for child in widget.winfo_children():
                                yield child
                                yield from descendants(child)
                        window.update()
                        window.update_idletasks()
                        widgets = list(descendants(window))
                        self.assertEqual(window.title(), 'AFK-Zen — 背景播放')
                        self.assertTrue(any(isinstance(w, ttk.Label) and w.cget('text') == 'AFK-Zen' for w in widgets))
                        course_text = next(w for w in widgets if isinstance(w, tk.Text))
                        self.assertTrue(course_text.winfo_ismapped())
                        limit = next(w for w in widgets if isinstance(w, ttk.Checkbutton) and w.cget('text') == '播放指定時間後停止')
                        limit_entries = [w for w in limit.master.winfo_children() if isinstance(w, ttk.Entry)]
                        self.assertTrue(all(str(w.cget('state')) == 'disabled' for w in limit_entries))
                        limit.invoke()
                        window.globalsetvar(limit_entries[0].cget('textvariable'), '1.5')
                        window.globalsetvar(limit_entries[1].cget('textvariable'), '5')
                        limit.invoke()
                        limit.invoke()
                        data = json.loads((root_path / 'config.json').read_text(encoding='utf8'))
                        self.assertTrue(data['course_stop_enabled'])
                        self.assertEqual(data['course_stop_minutes'], 95)
                        self.assertEqual(data['playback_mode'], 'random')
                        radios = {str(w.cget('value')): w for w in widgets if isinstance(w, ttk.Radiobutton)}
                        radios['timer'].invoke()
                        window.update_idletasks()
                        self.assertFalse(course_text.winfo_ismapped())
                        self.assertFalse(limit.winfo_ismapped())
                        self.assertTrue(any(isinstance(w, ttk.Entry) and w.winfo_ismapped() and w.get() == '1' for w in widgets))
                        for label in ('登入帳號', '登出', '立即查詢數據', '停止'):
                            button = next(w for w in widgets if isinstance(w, ttk.Button) and w.cget('text') == label)
                            self.assertTrue(button.winfo_ismapped())
                        data = json.loads((root_path / 'config.json').read_text(encoding='utf-8'))
                        self.assertEqual(data['activity_mode'], 'timer')
                        self.assertEqual(data['timer_minutes'], 60)
                        radios['courses'].invoke()
                        window.update_idletasks()
                        self.assertTrue(course_text.winfo_ismapped())
                        results.append(True)
                    except Exception as exc:
                        failures.append(exc)
                    finally:
                        window.destroy()
                # Inspect after construction, before starting account/network callbacks.
                window.mainloop = inspect
                return window
            worker = MagicMock()
            worker.stdout = io.StringIO('')
            worker.wait.return_value = 0
            with patch('tkinter.Tk', factory), patch('afk_zen.ui.subprocess.Popen', return_value=worker):
                gui(root_path)
        if failures:
            raise failures[0]
        self.assertEqual(results, [True])


if __name__ == '__main__':
    unittest.main(verbosity=2)
