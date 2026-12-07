import json
import os
import queue
import subprocess
import sys
import threading
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .runner import DEFAULTS, TesterError, load_config

MODES = {"依序循環": "loop", "隨機循環": "random", "依序一次": "once"}


def worker_command(root, command):
    if getattr(sys, "frozen", False):
        return [sys.executable, command]
    python = Path(sys.executable).with_name("python.exe") if os.name == "nt" else Path(sys.executable)
    return [str(python), "-u", str(root / "app.py"), command]


def configure_checkmarks(window, style):
    import tkinter as tk

    scale = float(window.tk.call("tk", "scaling")) / (96 / 72)
    size = max(16, round(18 * scale))

    def indicator(selected, disabled=False):
        image = tk.PhotoImage(master=window, width=size, height=size)
        border = "#bac4cf" if disabled else "#8493a3"
        fill = ("#91a8bb" if disabled else "#1677c7") if selected else ("#edf1f5" if disabled else "#ffffff")
        points = ((.23 * size, .50 * size), (.43 * size, .70 * size), (.78 * size, .29 * size))

        def on_check(x, y):
            for (ax, ay), (bx, by) in zip(points, points[1:]):
                length = (bx - ax) ** 2 + (by - ay) ** 2
                t = max(0, min(1, ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / length))
                if (x - ax - t * (bx - ax)) ** 2 + (y - ay - t * (by - ay)) ** 2 <= (size * .065) ** 2:
                    return True
            return False

        rows = []
        for y in range(size):
            colors = []
            for x in range(size):
                color = "#f4f6fa"
                if 1 <= x < size - 1 and 1 <= y < size - 1:
                    color = border if x in (1, size - 2) or y in (1, size - 2) else fill
                    if selected and on_check(x, y):
                        color = "#ffffff"
                colors.append(color)
            rows.append("{" + " ".join(colors) + "}")
        image.put(" ".join(rows))
        return image

    unchecked, checked = indicator(False), indicator(True)
    disabled_unchecked, disabled_checked = indicator(False, True), indicator(True, True)
    window._checkmark_images = (unchecked, checked, disabled_unchecked, disabled_checked)
    style.element_create("Aizen.CheckIndicator", "image", unchecked,
                         ("disabled", "selected", disabled_checked), ("selected", checked),
                         ("disabled", disabled_unchecked), sticky="")

    def replace(nodes):
        result = []
        for name, options in nodes:
            options = dict(options)
            if "children" in options:
                options["children"] = replace(options["children"])
            result.append(("Aizen.CheckIndicator" if name.endswith(".indicator") else name, options))
        return result

    style.layout("TCheckbutton", replace(style.layout("TCheckbutton")))
    style.configure("TCheckbutton", background="#f4f6fa", font=("Microsoft JhengHei UI", 10), padding=(2, 2))


def timer_target_minutes(hours, minutes):
    try:
        h, m = Decimal(str(hours)), Decimal(str(minutes))
        total = h * 60 + m
        if (not h.is_finite() or not m.is_finite() or h < 0 or not 0 <= m < 60
                or m != m.to_integral_value() or total != total.to_integral_value()
                or not 1 <= total <= 10080):
            raise ValueError()
        return int(total)
    except (InvalidOperation, ValueError):
        raise ValueError("請輸入至少1分鐘、最多168小時的目標；小時可用小數，合計須為整數分鐘。")


def permissions(auth, action, pending=False):
    ready = auth == "authenticated"
    return {"start": ready and action is None, "stats": ready and action in (None, "run") and not pending,
            "login": action is None, "refresh": action is None,
            "logout": ready and action in (None, "run"),
            "auto_stats": ready and action in (None, "run"), "stop": action is not None}


def gui(root):
    import tkinter as tk
    from tkinter import messagebox, ttk

    class App:
        def __init__(self):
            self.window = tk.Tk()
            self.window.title("AFK-Zen — 背景播放")
            self.window.geometry("1000x980")
            self.window.minsize(900, 920)
            self.process = self.action = self.stop_path = self.control_path = None
            self.auth = "unknown"
            self.email = None
            self.query_id = self.count = 0
            self.pending = self.closing = False
            self.after_stop = None
            self.delivery_issue = False
            self.messages = queue.Queue()
            self.config_path = root / "config.json"
            try:
                disk = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                disk = {}
            self.saved = {**DEFAULTS, **disk}
            if disk.get("mute_default_version", 0) < 1:
                self.saved.update(mute_audio=True, mute_default_version=1)
            self.saved.pop("observe_seconds", None)
            if "stats_enabled" not in disk:
                self.saved.update(stats_enabled=False, poll_seconds=300)
            style = ttk.Style(self.window)
            style.theme_use("clam")
            style.configure("TFrame", background="#f4f6fa")
            style.configure("TLabel", background="#f4f6fa", font=("Microsoft JhengHei UI", 10))
            style.configure("TButton", font=("Microsoft JhengHei UI", 10), padding=(10, 7))
            configure_checkmarks(self.window, style)
            style.layout("Mode.TRadiobutton", style.layout("TButton"))
            style.configure("Mode.TRadiobutton", font=("Microsoft JhengHei UI", 12, "bold"),
                            padding=(18, 14), anchor="w", justify="left", borderwidth=2)
            for name, accent, hover in (("Course", "#1768b2", "#eaf3ff"),
                                        ("Timer", "#087c78", "#e6f6f3")):
                style.map(name + ".Mode.TRadiobutton",
                          background=[("selected", accent), ("disabled", "#edf1f5"), ("active", hover), ("!selected", "#ffffff")],
                          foreground=[("selected", "#ffffff"), ("disabled", "#8290a0"), ("!selected", "#26384c")],
                          bordercolor=[("selected", accent), ("!selected", "#bdcbd9")],
                          lightcolor=[("selected", accent), ("!selected", "#ffffff")],
                          darkcolor=[("selected", accent), ("!selected", "#ffffff")])
            self.window.configure(bg="#f4f6fa")
            outer = ttk.Frame(self.window, padding=22)
            outer.pack(fill="both", expand=True)
            ttk.Label(outer, text="AFK-Zen", font=("Segoe UI", 23, "bold")).pack(anchor="w")
            ttk.Label(outer, text="背景播放課程，隨時查看學習數據", foreground="#607084").pack(anchor="w", pady=(0, 12))
            account = ttk.Frame(outer)
            account.pack(fill="x", pady=(0, 12))
            self.lamp = tk.Canvas(account, width=20, height=20, bg="#f4f6fa", highlightthickness=0)
            self.lamp.pack(side="left", padx=(0, 6))
            self.light = self.lamp.create_oval(4, 4, 16, 16, fill="#d59a21", outline="")
            self.account_text = tk.StringVar(value="正在確認登入狀態…")
            ttk.Label(account, textvariable=self.account_text).pack(side="left")
            self.buttons = {}
            self.buttons["login"] = ttk.Button(account, text="登入帳號", command=lambda: self.begin("login"))
            self.buttons["login"].pack(side="right")
            self.buttons["logout"] = ttk.Button(account, text="登出", command=self.logout)
            self.buttons["logout"].pack(side="right", padx=(8, 0))
            self.buttons["refresh"] = ttk.Button(account, text="重新確認登入", command=lambda: self.begin("auth"))
            self.buttons["refresh"].pack(side="right", padx=8)
            modes = ttk.Frame(outer)
            modes.pack(fill="x", pady=(4, 14))
            ttk.Label(modes, text="選擇執行模式", font=("Microsoft JhengHei UI", 14, "bold")).pack(anchor="w", pady=(0, 8))
            cards = ttk.Frame(modes)
            cards.pack(fill="x")
            cards.columnconfigure(0, weight=1, uniform="activity")
            cards.columnconfigure(1, weight=1, uniform="activity")
            self.activity = tk.StringVar(value=self.saved.get("activity_mode", "courses"))
            self.activity_buttons = []
            self.activity_labels = {
                "courses": "刷課程\n依網址列表播放，可循環或隨機",
                "timer": "只刷時數｜冥想計時器\n設定目標時長，倒數完成後結束"}
            for column, (value, name) in enumerate((("courses", "Course"), ("timer", "Timer"))):
                radio = ttk.Radiobutton(cards, text=self.activity_labels[value], variable=self.activity,
                                        value=value, style=name + ".Mode.TRadiobutton", command=self.choose_activity)
                radio.grid(row=0, column=column, sticky="ew", padx=(0, 6) if column == 0 else (6, 0))
                self.activity_buttons.append(radio)
            self.activity_caption = tk.StringVar()
            self.activity_caption_label = ttk.Label(modes, textvariable=self.activity_caption,
                                                    font=("Microsoft JhengHei UI", 10, "bold"))
            self.activity_caption_label.pack(anchor="w", pady=(7, 0))
            self.course_frame = ttk.Frame(outer)
            self.course_frame.pack(fill="x")
            ttk.Label(self.course_frame, text="課程網址（每行一個）").pack(anchor="w")
            self.urls = tk.Text(self.course_frame, height=5, font=("Consolas", 10), relief="flat", padx=10, pady=10, wrap="none")
            self.urls.pack(fill="x", pady=(6, 10))
            self.urls.insert("1.0", "\n".join(self.saved.get("courses", [])))
            row = ttk.Frame(self.course_frame)
            row.pack(fill="x", pady=(0, 10))
            ttk.Label(row, text="播放方式").pack(side="left")
            self.mode = tk.StringVar(value=next((k for k, v in MODES.items() if v == self.saved["playback_mode"]), "隨機循環"))
            self.mode_box = ttk.Combobox(row, state="readonly", textvariable=self.mode, values=list(MODES), width=13)
            self.mode_box.pack(side="left", padx=(8, 20))
            self.mode_box.bind("<<ComboboxSelected>>", lambda _: self.settings_changed())
            limit_row = ttk.Frame(self.course_frame)
            limit_row.pack(fill="x", pady=(0, 10))
            self.course_stop = tk.BooleanVar(value=self.saved.get("course_stop_enabled", False))
            self.course_stop_check = ttk.Checkbutton(limit_row, text="播放指定時間後停止", variable=self.course_stop,
                                                    command=self.limit_changed)
            self.course_stop_check.pack(side="left", padx=(0, 12))
            limit_minutes = self.saved.get("course_stop_minutes", 60)
            self.course_hours = tk.StringVar(value=str(limit_minutes // 60))
            self.course_minutes = tk.StringVar(value=str(limit_minutes % 60))
            self.course_limit_entries = []
            for variable, label in ((self.course_hours, "小時"), (self.course_minutes, "分鐘")):
                entry = ttk.Entry(limit_row, textvariable=variable, width=7)
                entry.pack(side="left", padx=(0, 6))
                entry.bind("<FocusOut>", lambda _: self.settings_changed())
                entry.bind("<Return>", lambda _: self.settings_changed())
                self.course_limit_entries.append(entry)
                ttk.Label(limit_row, text=label).pack(side="left", padx=(0, 12))
            self.timer_frame = ttk.Frame(outer, padding=(0, 12, 0, 20))
            self.timer_hours = tk.StringVar(value=str(self.saved.get("timer_minutes", 60) // 60))
            self.timer_minutes = tk.StringVar(value=str(self.saved.get("timer_minutes", 60) % 60))
            ttk.Label(self.timer_frame, text="目標時間").pack(side="left", padx=(0, 10))
            self.timer_entries = []
            for variable, label in ((self.timer_hours, "小時"), (self.timer_minutes, "分鐘")):
                entry = ttk.Entry(self.timer_frame, textvariable=variable, width=8)
                entry.pack(side="left", padx=(0, 6))
                entry.bind("<FocusOut>", lambda _: self.settings_changed())
                entry.bind("<Return>", lambda _: self.settings_changed())
                self.timer_entries.append(entry)
                ttk.Label(self.timer_frame, text=label).pack(side="left", padx=(0, 14))
            ttk.Label(self.timer_frame, text="依網站實際倒數運行，較長目標自動分段", foreground="#607084").pack(side="left")
            self.options_row = ttk.Frame(outer)
            self.options_row.pack(fill="x", pady=(0, 10))
            self.mute = tk.BooleanVar(value=self.saved.get("mute_audio", True))
            ttk.Checkbutton(self.options_row, text="靜音", variable=self.mute, command=self.settings_changed).pack(side="left")
            self.logging = tk.BooleanVar(value=self.saved.get("logging_enabled", True))
            ttk.Checkbutton(self.options_row, text="記錄運行日誌", variable=self.logging, command=self.settings_changed).pack(side="right")
            row = ttk.Frame(outer)
            row.pack(fill="x", pady=(0, 12))
            self.auto = tk.BooleanVar(value=self.saved.get("stats_enabled", False))
            self.buttons["auto_stats"] = ttk.Checkbutton(row, text="運行中持續查詢數據", variable=self.auto, command=self.settings_changed)
            self.buttons["auto_stats"].pack(side="left")
            ttk.Label(row, text="更新時間（秒）").pack(side="left", padx=(14, 6))
            self.interval = tk.StringVar(value=str(self.saved.get("poll_seconds", 300)))
            self.interval_entry = ttk.Entry(row, textvariable=self.interval, width=9)
            self.interval_entry.pack(side="left")
            self.interval_entry.bind("<FocusOut>", lambda _: self.settings_changed())
            self.interval_entry.bind("<Return>", lambda _: self.settings_changed())
            ttk.Label(row, text="可在運行期間隨時切換", foreground="#607084").pack(side="left", padx=12)
            row = ttk.Frame(outer)
            row.pack(fill="x", pady=(0, 14))
            for key, label, callback in (("start", "開始背景播放", lambda: self.begin("run")),
                                         ("stop", "停止", self.stop), ("stats", "立即查詢數據", self.query)):
                self.buttons[key] = ttk.Button(row, text=label, command=callback)
                self.buttons[key].pack(side="right" if key == "stats" else "left", padx=(0, 8))
            playing = ttk.LabelFrame(outer, text="目前播放", padding=16)
            playing.pack(fill="x", pady=(0, 12))
            self.play_text = tk.StringVar(value="尚未開始播放")
            ttk.Label(playing, textvariable=self.play_text, wraplength=880).pack(anchor="w")
            self.progress = ttk.Progressbar(playing, maximum=100)
            self.progress.pack(fill="x", pady=(12, 6))
            self.position = tk.StringVar(value="0:00 / --:--　　本次播放完成：0 次")
            ttk.Label(playing, textvariable=self.position, foreground="#607084").pack(anchor="w")
            stats = ttk.LabelFrame(outer, text="目前學習數據", padding=16)
            stats.pack(fill="x")
            self.stats_text = tk.StringVar(value="累計冥想時間：-- 分鐘　　　　學習課程：-- 堂")
            ttk.Label(stats, textvariable=self.stats_text, font=("Microsoft JhengHei UI", 15)).pack(anchor="w", pady=8)
            self.stats_time = tk.StringVar(value="尚未查詢")
            ttk.Label(stats, textvariable=self.stats_time, foreground="#607084").pack(anchor="w")
            self.status = tk.StringVar(value="正在確認登入狀態，完成前需要登入的功能暫時鎖定。")
            ttk.Label(outer, textvariable=self.status, wraplength=920).pack(anchor="w", pady=(14, 4))
            self.log_status = tk.StringVar(value="動作結束後，運行日誌保存於 logs/。")
            ttk.Label(outer, textvariable=self.log_status, foreground="#607084", wraplength=920).pack(anchor="w")
            ttk.Label(outer, text="電腦需保持喚醒與連線。課程循環持續到停止，計時器達目標後結束。", foreground="#607084").pack(anchor="w", side="bottom")
            self.window.protocol("WM_DELETE_WINDOW", self.close)
            self.refresh_controls()
            self.choose_activity(save=False)
            self.window.after(200, self.update)
            self.window.after(300, lambda: self.begin("auth"))

        def values(self):
            seconds = float(self.interval.get())
            if not 5 <= seconds <= 86400:
                raise ValueError("數據更新時間須介於 5 至 86400 秒。")
            return {"stats_enabled": self.auto.get(), "poll_seconds": seconds,
                    "logging_enabled": self.logging.get(), "query_id": self.query_id}

        def choose_activity(self, save=True):
            selected = self.activity.get()
            for button in self.activity_buttons:
                value = str(button.cget("value"))
                button.configure(text=("✓ 已選取　" if value == selected else "切換至　") + self.activity_labels[value])
            self.activity_caption.set("目前模式：只刷時數（冥想計時器）" if selected == "timer" else "目前模式：刷課程")
            self.activity_caption_label.configure(foreground="#087c78" if selected == "timer" else "#1768b2")
            self.course_frame.pack_forget()
            self.timer_frame.pack_forget()
            frame = self.timer_frame if self.activity.get() == "timer" else self.course_frame
            frame.pack(fill="x", before=self.options_row)
            self.buttons["start"].configure(text="開始計時" if self.activity.get() == "timer" else "開始刷課程")
            if save:
                self.settings_changed()

        def settings_changed(self):
            try:
                values = self.values()
                self.saved.update({k: v for k, v in values.items() if k != "query_id"})
                self.saved.update(playback_mode=MODES[self.mode.get()], mute_audio=self.mute.get())
                self.saved["activity_mode"] = self.activity.get()
                self.saved["course_stop_enabled"] = self.course_stop.get()
                if self.course_stop.get() and self.activity.get() == "courses":
                    self.saved["course_stop_minutes"] = timer_target_minutes(self.course_hours.get(), self.course_minutes.get())
                if self.activity.get() == "timer":
                    self.saved["timer_minutes"] = timer_target_minutes(self.timer_hours.get(), self.timer_minutes.get())
                temp = self.config_path.with_suffix(".json.tmp")
                temp.write_text(json.dumps(self.saved, ensure_ascii=False, indent=2), encoding="utf-8")
                temp.replace(self.config_path)
                self.publish()
            except (ValueError, OSError) as exc:
                self.status.set(f"設定尚未保存：{exc}")

        def limit_changed(self):
            self.refresh_controls()
            self.settings_changed()

        def publish(self):
            if self.control_path:
                temp = self.control_path.with_suffix(".tmp")
                temp.write_text(json.dumps(self.values()), encoding="utf-8")
                temp.replace(self.control_path)

        def refresh_controls(self):
            allowed = permissions(self.auth, self.action, self.pending)
            for key, widget in self.buttons.items():
                widget.configure(state="normal" if allowed[key] else "disabled")
            self.interval_entry.configure(state="normal" if allowed["auto_stats"] else "disabled")
            self.mode_box.configure(state="readonly" if self.action is None else "disabled")
            self.urls.configure(state="normal" if self.action is None else "disabled")
            for widget in (*self.activity_buttons, *self.timer_entries):
                widget.configure(state="normal" if self.action is None else "disabled")
            self.course_stop_check.configure(state="normal" if self.action is None else "disabled")
            for widget in self.course_limit_entries:
                widget.configure(state="normal" if self.action is None and self.course_stop.get() else "disabled")

        def set_auth(self, item):
            state, email = item["state"], item.get("email")
            if email != self.email or state != "authenticated":
                self.stats_text.set("累計冥想時間：-- 分鐘　　　　學習課程：-- 堂")
                self.stats_time.set("尚未查詢")
            self.auth, self.email = state, email
            self.lamp.itemconfigure(self.light, fill={"authenticated": "#1a9b61", "unauthenticated": "#d65353"}.get(state, "#d59a21"))
            self.account_text.set(f"已登入　{email}" if state == "authenticated" else item.get("message", "尚未登入"))
            self.refresh_controls()

        def consume(self, stream, child):
            with stream:
                for line in stream:
                    self.messages.put(("line", line.rstrip()))
            self.messages.put(("exit", child.wait()))

        def begin(self, command):
            if self.process:
                return
            if command in ("run", "stats") and not permissions(self.auth, self.action)["start" if command == "run" else "stats"]:
                self.status.set("請先登入並確認登入狀態。")
                return
            try:
                self.values()
                if command == "run":
                    draft = {**self.saved, **self.values(), "playback_mode": MODES[self.mode.get()],
                             "activity_mode": self.activity.get(),
                             "mute_audio": self.mute.get(), "courses": [s.strip() for s in self.urls.get("1.0", "end").splitlines() if s.strip()]}
                    if self.activity.get() == "timer":
                        draft["timer_minutes"] = timer_target_minutes(self.timer_hours.get(), self.timer_minutes.get())
                    draft["course_stop_enabled"] = self.course_stop.get()
                    if self.activity.get() == "courses" and self.course_stop.get():
                        draft["course_stop_minutes"] = timer_target_minutes(self.course_hours.get(), self.course_minutes.get())
                    draft.pop("query_id", None)
                    temp = root / ".config-pending.json"
                    temp.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
                    self.saved = load_config(temp)
                    temp.unlink(missing_ok=True)
                self.settings_changed()
                directory = root / ".control"
                directory.mkdir(exist_ok=True)
                stem = uuid.uuid4().hex
                self.stop_path, self.control_path = directory / (stem + ".stop"), directory / (stem + ".json")
                self.query_id = 0
                self.publish()
                args = [*worker_command(root, command), "--stop-file", str(self.stop_path),
                        "--control-file", str(self.control_path), "--logging", "on" if self.logging.get() else "off"]
                self.process = subprocess.Popen(args, cwd=root, env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            except (OSError, ValueError, TesterError) as exc:
                messagebox.showerror("無法開始", str(exc), parent=self.window)
                return
            self.action = command
            if command in ("auth", "login", "logout"):
                self.auth = "unknown"
                self.lamp.itemconfigure(self.light, fill="#d59a21")
                self.account_text.set({"auth": "正在確認登入狀態…", "login": "等待完成登入…", "logout": "正在登出…"}[command])
            if command == "run":
                self.count = 0
                self.delivery_issue = False
                self.progress["value"] = 0
            self.status.set({"auth": "正在確認帳號…", "login": "請在專用視窗完成登入。", "logout": "正在登出帳號…", "stats": "正在查詢目前數據…", "run": "正在啟動背景工作…"}[command])
            self.refresh_controls()
            threading.Thread(target=self.consume, args=(self.process.stdout, self.process), daemon=True).start()

        def query(self):
            if self.action == "run":
                if not permissions(self.auth, self.action, self.pending)["stats"]:
                    return
                self.query_id += 1
                try:
                    self.publish()
                    self.pending = True
                    self.status.set("已要求查詢，目前工作會繼續運行。")
                    self.refresh_controls()
                except (ValueError, OSError) as exc:
                    self.status.set(str(exc))
            else:
                self.begin("stats")

        def stop(self):
            if self.process and self.stop_path:
                self.stop_path.touch()
                self.status.set("正在停止並整理日誌…")

        def logout(self):
            if self.action == "run":
                self.after_stop = "logout"
                self.stop()
                self.status.set("正在停止目前工作，完成後會登出帳號…")
            elif self.process is None:
                self.begin("logout")

        @staticmethod
        def clock(value):
            if value is not None and value >= 3600:
                return f"{int(value)//3600}:{int(value)%3600//60:02d}:{int(value)%60:02d}"
            return f"{int(value) // 60}:{int(value) % 60:02d}" if value is not None else "--:--"

        def update(self):
            while True:
                try:
                    kind, value = self.messages.get_nowait()
                except queue.Empty:
                    break
                if kind == "exit":
                    action = self.action
                    self.process = self.action = None
                    self.pending = False
                    for path in (self.stop_path, self.control_path):
                        if path:
                            path.unlink(missing_ok=True)
                    self.control_path = self.stop_path = None
                    self.refresh_controls()
                    if value == 0:
                        self.status.set("尚未登入，請按「登入帳號」。" if self.auth == "unauthenticated" else
                                        ("已達指定播放時間；暫停事件送達未確認，請檢查日誌。" if self.delivery_issue else "已達指定播放時間，已停止播放。") if action == "timed_stop" else
                                        "工作已完成，結束事件已驗證送達；網站入帳仍待確認。" if action == "finishing" else "已完成。")
                    elif value == 2:
                        self.status.set("已停止；暫停事件送達未確認，請檢查連線與日誌。" if self.delivery_issue else "已停止。")
                    elif self.auth != "authenticated":
                        self.status.set("需要登入的功能已鎖定。請登入或重新確認帳號。")
                    if self.after_stop:
                        followup, self.after_stop = self.after_stop, None
                        self.window.after(100, lambda command=followup: self.begin(command))
                        continue
                    if self.closing:
                        self.window.destroy()
                        return
                    continue
                try:
                    item = json.loads(value)
                except ValueError:
                    continue
                event = item.get("kind")
                if event == "auth":
                    self.set_auth(item)
                elif event == "time_limit_reached":
                    self.action = "timed_stop"
                    self.status.set(item["message"])
                elif event == "course_loading":
                    self.play_text.set(item["url"])
                    self.status.set("正在載入課程…")
                    self.progress["value"] = 0
                elif event == "playback":
                    duration, current = item.get("duration"), item["current_time"]
                    self.progress["value"] = min(100, current / duration * 100) if duration else 0
                    self.position.set(f"{self.clock(current)} / {self.clock(duration)}　　本次播放完成：{self.count} 次")
                    if not self.pending:
                        self.status.set("背景播放中")
                elif event == "timer_loading":
                    self.play_text.set("冥想計時器　目標 " + self.clock(item["target_seconds"]))
                    self.progress["value"] = 0
                    self.position.set("正在載入計時器…")
                elif event == "timer_progress":
                    elapsed, target = item["elapsed_seconds"], item["target_seconds"]
                    self.progress["value"] = min(100, elapsed / target * 100)
                    self.position.set(f"已運行 {self.clock(elapsed)} / {self.clock(target)}　　完成分段：{item['sessions_completed']}")
                    if not self.pending:
                        self.status.set("冥想計時器運行中")
                elif event == "timer_ended":
                    self.progress["value"] = 100
                    self.position.set("計時器已完成　" + self.clock(item["target_seconds"]))
                elif event == "course_ended":
                    self.count = item["count"]
                    self.position.set(f"本次播放完成：{self.count} 次")
                elif event == "finishing":
                    self.action = "finishing"
                    self.pending = False
                    self.status.set("工作已結束，正在關閉背景頁面與整理日誌…")
                    self.refresh_controls()
                elif event == "stats_query_started":
                    self.pending = True
                    self.status.set("正在查詢數據，目前工作繼續運行…")
                    self.refresh_controls()
                elif event == "stats":
                    data = item["data"]
                    minutes = f"{data['aggVideoTime']:.1f}".rstrip("0").rstrip(".")
                    self.stats_text.set(f"累計冥想時間：{minutes} 分鐘　　　　學習課程：{data.get('aggVideoCount', '--')} 堂")
                    self.stats_time.set("最近更新：" + datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                    self.pending = False
                    self.status.set(("冥想計時器運行中" if self.activity.get() == "timer" else "背景播放中") if self.action == "run" else "數據已更新。")
                    self.refresh_controls()
                elif event == "stats_error":
                    self.pending = False
                    self.stats_time.set("查詢失敗，以上保留最近一次結果。")
                    self.status.set(item["message"])
                    self.refresh_controls()
                elif event == "finished":
                    path = item.get("log_file")
                    self.log_status.set("運行日誌：" + path if path else "本次動作未記錄運行日誌。")
                elif event in ("error", "login", "logout_done"):
                    self.status.set(item["message"])
                elif event == "tracking_terminal" and not item.get("verified"):
                    self.delivery_issue = True
                    self.status.set("網站事件送達驗證未通過，尚不能確認入帳。")
                elif event == "tracking_waiting":
                    self.status.set("正在等待網站確認記錄送達，請稍候…")
            self.window.after(200, self.update)

        def close(self):
            if self.process:
                self.closing = True
                self.stop()
            else:
                self.settings_changed()
                self.window.destroy()

    App().window.mainloop()
