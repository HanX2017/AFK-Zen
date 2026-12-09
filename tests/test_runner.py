import contextlib
import functools
import io
import json
import math
import itertools
import random
import tempfile
import threading
import time
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from afk_zen import runner
from afk_zen.ui import permissions, timer_target_minutes


class ConfigTests(unittest.TestCase):
    def test_portable_worker_relaunches_same_executable(self):
        import sys
        from afk_zen.ui import worker_command
        with patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', 'X:/Portable/AFK-Zen.exe'):
            self.assertEqual(worker_command(Path('X:/Portable'), 'auth'), ['X:/Portable/AFK-Zen.exe', 'auth'])

    def test_missing_chrome_falls_back_to_edge_without_masking_other_errors(self):
        from unittest.mock import MagicMock
        from playwright.sync_api import Error
        browser = MagicMock()
        browser.chromium.launch_persistent_context.side_effect = [Error("Chromium distribution 'chrome' is not found at a path"), 'edge-context']
        self.assertEqual(runner.launch(browser, Path('portable')), 'edge-context')
        calls = browser.chromium.launch_persistent_context.call_args_list
        self.assertEqual([call.kwargs['channel'] for call in calls], ['chrome', 'msedge'])
        browser.reset_mock()
        browser.chromium.launch_persistent_context.side_effect = Error('Profile is in use')
        with self.assertRaises(Error):
            runner.launch(browser, Path('portable'))
        self.assertEqual(browser.chromium.launch_persistent_context.call_count, 1)

    def test_only_single_lesson_urls_and_remove_query(self):
        self.assertEqual(runner.canonical_course(
            "https://ai-zens.com/learn/lesson5/a-b?debug=1"),
            "https://www.ai-zens.com/learn/lesson5/a-b")
        for url in ("https://evil.test/learn/lesson5/a", "https://www.ai-zens.com@evil.test/learn/lesson5/a",
                    "http://www.ai-zens.com/learn/lesson5/a", "https://www.ai-zens.com/account/profile",
                    "https://www.ai-zens.com/learn/plan-videos5/a/extra"):
            with self.subTest(url=url), self.assertRaises(runner.TesterError):
                runner.canonical_course(url)

    def test_default_list_and_course_time_limit_validation(self):
        self.assertEqual(len(runner.DEFAULTS['courses']), 8)
        self.assertEqual(runner.DEFAULTS['courses'].count(runner.SITE + '/learn/lesson5/04cee507-0451f'), 2)
        self.assertEqual(runner.DEFAULTS['playback_mode'], 'random')
        self.assertFalse(runner.DEFAULTS['course_stop_enabled'])
        self.assertEqual(runner.canonical_course(runner.DEFAULTS['courses'][4]), runner.DEFAULTS['courses'][4])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            for bad in (0, -1, True, 1.5, 10081):
                path.write_text(json.dumps({'course_stop_minutes': bad}))
                with self.assertRaises(runner.TesterError):
                    runner.load_config(path)

    def test_course_deadline_and_manual_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, clock = Path(tmp) / 'stop', [10]
            stop = runner.CourseStop(path, 90, clock=lambda: clock[0])
            clock[0] = 5409
            runner.check_stop(stop)
            clock[0] = 5410
            with self.assertRaises(runner.TimeLimitReached):
                runner.check_stop(stop)
            path.touch()
            with self.assertRaises(runner.Stopped) as caught:
                runner.check_stop(stop)
            self.assertNotIsInstance(caught.exception, runner.TimeLimitReached)

    def test_event_records_exclude_identity_and_authentication(self):
        body = [{"event_name": "video_status", "event_timestamp": 1,
                 "user_id": "private", "session_id": "secret", "device_id": "secret",
                 "event_params": {"status": "play", "current_time": 0, "token": "secret"}}]
        clean = runner.safe_events(body)
        self.assertEqual(clean, [{"event_name": "video_status", "event_timestamp": 1,
                                 "event_params": {"status": "play", "current_time": 0}}])

    def test_config_rejects_invalid_poll_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            for value in (-1, math.nan, True):
                path.write_text(json.dumps({"courses": ["https://www.ai-zens.com/learn/lesson5/a"],
                                            "poll_seconds": value}), encoding="utf-8")
                with self.assertRaises(runner.TesterError):
                    runner.load_config(path)

    def test_profile_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            with runner.profile_lock(Path(tmp)):
                with self.assertRaises(runner.TesterError):
                    with runner.profile_lock(Path(tmp)):
                        self.fail("parallel profile use must not be allowed")
            with runner.profile_lock(Path(tmp)):
                pass

    def test_playlist_modes_and_random_rounds(self):
        self.assertEqual(list(runner.playlist(["a", "b"], "once")), ["a", "b"])
        self.assertEqual(list(itertools.islice(runner.playlist(["a", "b"], "loop"), 5)), ["a", "b", "a", "b", "a"])
        shuffled = list(itertools.islice(runner.playlist(["a", "b", "c"], "random", random.Random(7)), 30))
        for offset in range(0, 30, 3):
            self.assertEqual(set(shuffled[offset:offset + 3]), {"a", "b", "c"})
        self.assertTrue(all(a != b for a, b in zip(shuffled, shuffled[1:])))
        self.assertEqual(list(itertools.islice(runner.playlist(["a"], "random"), 3)), ["a"] * 3)

    def test_login_gating_and_query_during_playback(self):
        for auth in ("unknown", "unauthenticated"):
            allowed = permissions(auth, None)
            self.assertFalse(allowed["start"])
            self.assertFalse(allowed["stats"])
            self.assertFalse(allowed["auto_stats"])
            self.assertTrue(allowed["login"])
            self.assertFalse(allowed["logout"])
        allowed = permissions("authenticated", "run")
        self.assertFalse(allowed["start"])
        self.assertTrue(allowed["stats"])
        self.assertTrue(allowed["auto_stats"])
        self.assertTrue(allowed["logout"])
        self.assertFalse(permissions("authenticated", "run", True)["stats"])

    def test_timer_config_does_not_require_course_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"activity_mode": "timer", "courses": [], "timer_minutes": 90}))
            self.assertEqual(runner.load_config(path)["timer_minutes"], 90)
            for minutes in (0, -1, True, 1.5, 10081):
                path.write_text(json.dumps({"activity_mode": "timer", "timer_minutes": minutes}))
                with self.assertRaises(runner.TesterError):
                    runner.load_config(path)

    def test_timer_targets_and_supported_session_splitting(self):
        self.assertEqual(timer_target_minutes("1.5", "0"), 90)
        self.assertEqual(timer_target_minutes("0", "1"), 1)
        self.assertEqual(timer_target_minutes("2", "15"), 135)
        for h, m in (("nan", "0"), ("0", "0"), ("1", "60"), ("-1", "0"), ("0.333", "0")):
            with self.assertRaises(ValueError):
                timer_target_minutes(h, m)
        allowed = {h * 60 + m for h in range(7) for m in (*range(11), *range(15, 60, 5))}
        for total in (1, 11, 14, 59, 415, 416, 600, 10080):
            chunks = list(runner.timer_sessions(total))
            self.assertEqual(sum(chunks), total)
            self.assertTrue(all(chunk > 0 and chunk in allowed for chunk in chunks))
        self.assertEqual(list(runner.timer_sessions(60)), [60])

    def test_session_keeper_uses_real_site_page_without_changing_media_or_storage(self):
        from unittest.mock import MagicMock
        context, source, report = MagicMock(), MagicMock(), MagicMock()
        context.new_page.return_value.url = "https://www.ai-zens.com/product/home"
        source.evaluate.side_effect = [{"session": "s", "age": 21 * 60 * 1000}, {"session": "s", "age": 1000}]
        keeper = runner.SiteSessionKeeper(context, source, report)
        keeper.tick()
        helper = context.new_page.return_value
        helper.url = "https://www.ai-zens.com/product/home"
        helper.goto.assert_called_once()
        self.assertTrue(helper.goto.call_args.args[0].endswith('/product/home'))
        helper.wait_for_function.assert_called_once()
        helper.close.assert_called_once()
        source.goto.assert_not_called()
        self.assertTrue(all('setItem' not in c.args[0] for c in source.evaluate.call_args_list))

    def test_session_keeper_skips_recent_activity_and_rejects_changed_session(self):
        from unittest.mock import MagicMock
        context, source, report = MagicMock(), MagicMock(), MagicMock()
        clock = [0]
        source.evaluate.side_effect = [{"session": "s", "age": 0}, {"session": "changed", "age": 1000}]
        keeper = runner.SiteSessionKeeper(context, source, report, clock=lambda: clock[0])
        keeper.tick()
        context.new_page.assert_not_called()
        clock[0] = 31
        with self.assertRaises(runner.EventDeliveryError):
            keeper.tick()

    def test_tracking_receipt_requires_ack_account_and_same_session(self):
        from unittest.mock import MagicMock
        report = MagicMock()
        delivery = runner.TrackingDelivery(report)
        delivery.expected_member = "member-a"
        def send(status, session="s1", member="member-a", timestamp=10):
            request = MagicMock()
            request.post_data_json = [{"event_name": "timer_status", "event_timestamp": timestamp,
                "event_params": {"status": status, "current_time": 0 if status == "start" else 60},
                "user_id": member, "session_id": session, "device_id": "private-device",
                "page_location": "https://www.ai-zens.com/learn/timer"}]
            delivery.request(request)
            return request
        start = send("start")
        delivery.response(start, 202)
        end = send("ended", timestamp=20)
        self.assertFalse(delivery.receipt("timer_status", "ended", "/learn/timer", 15)["verified"])
        delivery.response(end, 202)
        self.assertTrue(delivery.receipt("timer_status", "ended", "/learn/timer", 15)["verified"])
        paired = delivery.receipt("timer_status", "ended", "/learn/timer", 15,
                                  start_after=10, player_seconds=59)
        self.assertEqual(paired["start_event"], {"timestamp": 10, "position_seconds": 0,
                                                "delivery": "accepted", "http_status": 202,
                                                "account_matches": True, "same_session": True, "same_device": True})
        self.assertEqual(paired["position_difference_seconds"], 1)
        for private_value in ("member-a", "s1", "private-device"):
            self.assertNotIn(private_value, json.dumps(paired))
        stale = delivery.receipt("timer_status", "ended", "/learn/timer", 15, start_after=15)
        self.assertEqual(stale["start_event"]["delivery"], "not_observed")
        self.assertTrue(stale["verified"])
        changed = send("ended", session="s2", timestamp=30)
        delivery.response(changed, 202)
        receipt = delivery.receipt("timer_status", "ended", "/learn/timer", 25)
        self.assertFalse(receipt["verified"])
        self.assertFalse(receipt["session_consistent"])
        with self.assertRaises(runner.EventDeliveryError):
            runner.require_delivery(receipt)

    def test_tracking_rejects_wrong_account_and_http_error(self):
        from unittest.mock import MagicMock
        delivery = runner.TrackingDelivery(MagicMock())
        delivery.expected_member = "right"
        request = MagicMock()
        request.post_data_json = [{"event_name": "video_status", "event_timestamp": 10,
            "event_params": {"status": "ended"}, "user_id": "wrong", "session_id": "s",
            "page_location": "https://www.ai-zens.com/learn/lesson5/test"}]
        delivery.request(request)
        delivery.response(request, 202)
        receipt = delivery.receipt("video_status", "ended", "/learn/lesson5/test", 0)
        self.assertFalse(receipt["account_matches"])
        self.assertFalse(receipt["verified"])
        self.assertNotIn("wrong", json.dumps(receipt))
        delivery.request(request)
        delivery.response(request, 500)
        self.assertEqual(delivery.receipt("video_status", "ended", "/learn/lesson5/test", 0)["delivery"], "rejected")

    def test_tracking_wait_keeps_document_alive_until_async_ack(self):
        from unittest.mock import MagicMock
        report = MagicMock()
        delivery = runner.TrackingDelivery(report)
        delivery.expected_member = "member"
        request = MagicMock()
        request.post_data_json = [{"event_name": "video_status", "event_timestamp": 20,
            "event_params": {"status": "ended"}, "user_id": "member", "session_id": "s",
            "page_location": "https://www.ai-zens.com/learn/lesson5/test"}]
        page = MagicMock()
        page.url = "https://www.ai-zens.com/learn/lesson5/test"
        page.is_closed.return_value = False
        calls = [0]
        def progress(_):
            calls[0] += 1
            if calls[0] == 1:
                delivery.request(request)
            elif calls[0] == 2:
                delivery.response(request, 202)
        page.wait_for_timeout.side_effect = progress
        self.assertTrue(delivery.wait(page, "video_status", "ended", 10, timeout=1)["verified"])
        self.assertEqual(calls[0], 2)
        page.goto.assert_not_called()

    def test_optional_logs_and_runtime_logging_toggle(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            disabled = runner.Report(root, enabled=False)
            disabled.emit("auth", email="private@example.invalid")
            disabled.finish("completed")
            self.assertFalse((root / "logs").exists())
            log = runner.Report(root, enabled=True)
            log.emit("auth", email="private@example.invalid")
            log.enabled = False
            log.emit("should_not_be_recorded")
            log.finish("completed")
            data = log.path.read_text(encoding="utf-8")
            self.assertNotIn("private@example.invalid", data)
            self.assertNotIn("should_not_be_recorded", data)
            self.assertFalse(log.pending.exists())

    def test_queries_can_toggle_live_and_immediate_works_when_auto_off(self):
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            path = root / "control.json"
            controls = runner.RuntimeControls(runner.DEFAULTS, path)
            log = runner.Report(root, enabled=False)
            clock = [0]
            context = MagicMock()
            page = context.new_page.return_value
            page.is_closed.return_value = False
            queries = runner.PlaybackQueries(context, log, controls, clock=lambda: clock[0])
            with patch.object(runner, "read_stats", return_value={"aggVideoTime": 1, "aggVideoCount": 2}) as read:
                queries.tick()
                read.assert_not_called()
                path.write_text(json.dumps({"stats_enabled": True, "poll_seconds": 5, "logging_enabled": False}))
                queries.tick()
                clock[0] = 4
                queries.tick()
                read.assert_not_called()
                clock[0] = 5
                queries.tick()
                self.assertEqual(read.call_count, 1)
                path.write_text(json.dumps({"stats_enabled": False, "logging_enabled": False}))
                clock[0] = 30
                queries.tick()
                self.assertEqual(read.call_count, 1)
                path.write_text(json.dumps({"query_id": 1}))
                queries.tick()
                self.assertEqual(read.call_count, 2)
                queries.tick()
                self.assertEqual(read.call_count, 2)
            log.finish("completed")

    def test_stats_callback_is_not_called_after_media_ended(self):
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            report = runner.Report(root, enabled=False)
            page = MagicMock()
            page.url = "https://www.ai-zens.com/learn/lesson5/test"
            state = {"current_time": 2, "duration": 2, "paused": True, "ended": True,
                     "ready_state": 4, "playback_rate": 1, "error_code": None}
            callback = MagicMock()
            with patch.object(runner, "start_media"), patch.object(runner, "media_state", return_value=(None, state)):
                result = runner.play_course(page, page.url, runner.DEFAULTS, report, root / "stop", on_tick=callback)
            self.assertEqual(result["status"], "ended")
            callback.assert_not_called()
            report.finish("completed")


class Fixture(BaseHTTPRequestHandler):
    events = []
    stats_reads = 0
    tone = b""
    authenticated = True
    logout_calls = 0
    profile_mode = 'normal'

    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path.startswith("/member/data"):
            data = json.dumps({"email": "tester@example.invalid"}).encode()
            if not Fixture.authenticated:
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            mime = "application/json"
        elif self.path.startswith("/account/profile"):
            if Fixture.profile_mode == 'redirect':
                self.send_response(302)
                self.send_header('Location', '/login')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if Fixture.profile_mode == 'silent':
                data = b'<p>Loading</p>'
            elif not Fixture.authenticated:
                # Actual SPA behavior: inline login, same URL, no /member/data.
                data = b'''<script>setTimeout(()=>document.body.innerHTML='<button data-testid="login-submit-button">Login</button>',100)</script>'''
            else:
                data = b'''<span id="email"></span>
              <button id="account" data-testid="topbar-user-menu-trigger" onclick="document.getElementById('logout').hidden=false">Account</button>
              <button id="logout" hidden data-testid="topbar-menu-logout" onclick="fetch('/v1/auth/logout',{method:'POST',body:'{}'}).then(()=>{document.getElementById('account').remove();this.remove()})">Logout</button>
              <script>fetch('/member/data').then(r=>r.json()).then(d=>document.getElementById('email').innerText=d.email)</script>'''
            mime = "text/html"
        elif self.path.startswith('/login'):
            data, mime = b'<button data-testid="login-submit-button">Login</button>', 'text/html'
        elif self.path.startswith("/learn/timer"):
            hours = ''.join(f'<option value="{h}">{h}</option>' for h in range(7))
            minutes = ''.join(f'<option value="{m}">{m}</option>' for m in (*range(11), *range(15, 60, 5)))
            data = ('''<select id="h" data-testid="timer-hour-digit">''' + hours + '''</select>
              <select id="m" data-testid="timer-minute-digit">''' + minutes + '''</select>
              <button id="play" data-testid="timer-play-pause">Play</button>
              <svg><circle id="c" stroke-dasharray="100" stroke-dashoffset="0"></circle></svg>
              <script>let running=false, ticks=0, timer=null;
              const h=document.getElementById('h'),m=document.getElementById('m'),b=document.getElementById('play');
              b.onclick=()=>{if(running){clearInterval(timer);running=false;h.disabled=m.disabled=false;return}
                running=true;h.disabled=m.disabled=true;ticks=2;
                timer=setInterval(()=>{ticks--;document.getElementById('c').setAttribute('stroke-dashoffset',String(100-ticks*50));
                  h.value='0';m.value='0';if(ticks===0){clearInterval(timer);running=false;h.disabled=m.disabled=false;b.disabled=true}},1000)};
              </script>''').encode()
            mime = "text/html"
        elif self.path == "/tone.wav":
            data, mime = self.tone, "audio/wav"
        elif self.path == "/assets/index-test.js":
            data = b"""export const d = { async get(url) {
                if (url !== 'https://aire.ai-zens.com/api/my-data') throw new Error('wrong URL');
                return (await fetch('/api/my-data')).json();
            } };"""
            mime = "text/javascript"
        elif self.path.startswith("/api/my-data"):
            Fixture.stats_reads += 1
            # Deliberately unchanged, to verify unchanged data is not a playback failure.
            data = json.dumps({"aggVideoTime": 239.9, "aggVideoCount": 16,
                               "avgTime30d": 6.6}).encode()
            mime = "application/json"
        elif self.path.startswith("/account/my-data"):
            data = b'<script>fetch("/api/my-data").then(r=>r.json()).then(d=>document.body.innerText=JSON.stringify(d))</script>'
            mime = "text/html"
        elif self.path == "/iframe":
            data = b'<iframe src="/player" width="800" height="600"></iframe>'
            mime = "text/html"
        else:
            data = '''<!doctype html><meta charset="utf-8">
              <script type="module" src="/assets/index-test.js"></script>
              <video id="v" src="/tone.wav" controls preload="auto"></video>
              <button onclick="v.play()">播放影片</button>
              <script>for(const type of ['play','pause','ended']) {
                v.addEventListener(type,()=>fetch('/e/i', {method:'POST',headers:{'Content-Type':'application/json'},
                body:JSON.stringify({status:type,current_time:v.currentTime,rate:v.playbackRate})}));
              }</script>'''.encode()
            mime = "text/html"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path == "/v1/auth/logout":
            Fixture.logout_calls += 1
            Fixture.authenticated = False
            self.send_response(204)
            self.end_headers()
            return
        Fixture.events.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(8000)
            wav.writeframes(b"\0\0" * 16000)  # two seconds of real media
        Fixture.tone = output.getvalue()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        Fixture.events = []
        Fixture.stats_reads = 0
        Fixture.authenticated = True
        Fixture.logout_calls = 0
        Fixture.profile_mode = 'normal'

    def test_full_run_plays_without_any_post_playback_stats(self):
        config = {**runner.DEFAULTS, "courses": [self.base + "/player"], "playback_mode": "once"}
        identity = functools.partial(runner.read_identity, base=self.base)
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            with patch.object(runner, "read_identity", identity):
                code = runner.run(root, config, root / "stop")
            rows = [json.loads(line) for line in next((root / "logs").glob("*.log")).read_text(encoding="utf-8").splitlines()]
            summary = next(row for row in rows if row["kind"] == "summary")
            self.assertEqual(code, 0)
            self.assertEqual(summary["status"], "completed")
            self.assertEqual(summary["courses"][0]["status"], "ended")
            self.assertGreaterEqual(summary["courses"][0]["current_time"], 1.9)
            self.assertEqual(Fixture.stats_reads, 0)
            self.assertIn("play", [e["status"] for e in Fixture.events])
            self.assertIn("ended", [e["status"] for e in Fixture.events])
            self.assertTrue(all(e["rate"] == 1 for e in Fixture.events))

    def test_real_identity_and_logged_out_state(self):
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
            context = runner.launch(p, Path(tmp))
            try:
                page = context.pages[0]
                identity = runner.read_identity(page, base=self.base)
                self.assertEqual(identity["state"], "authenticated")
                self.assertEqual(identity["email"], "tester@example.invalid")
                Fixture.authenticated = False
                identity = runner.read_identity(page, base=self.base)
                self.assertEqual(identity["state"], "unauthenticated")
                self.assertIsNone(identity["email"])
            finally:
                context.close()

    def test_inline_login_and_redirect_return_before_member_timeout(self):
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
            context = runner.launch(p, Path(tmp))
            try:
                Fixture.authenticated = False
                for mode in ('normal', 'redirect'):
                    Fixture.profile_mode = mode
                    page = context.new_page()
                    started = time.monotonic()
                    identity = runner.read_identity(page, base=self.base, timeout=5000)
                    self.assertEqual(identity['state'], 'unauthenticated')
                    self.assertLess(time.monotonic() - started, 2)
                    if mode == 'normal':
                        self.assertTrue(page.url.endswith('/account/profile'))
                    page.close()
            finally:
                context.close()

    def test_identity_silent_page_is_unknown_and_keeps_login_available(self):
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
            context = runner.launch(p, Path(tmp))
            try:
                Fixture.profile_mode = 'silent'
                started = time.monotonic()
                identity = runner.read_identity(context.pages[0], base=self.base, timeout=500)
                self.assertEqual(identity['state'], 'unknown')
                self.assertTrue(permissions(identity['state'], None)['login'])
                self.assertFalse(permissions(identity['state'], None)['start'])
                self.assertLess(time.monotonic() - started, 2)
            finally:
                context.close()

    def test_course_limit_pauses_real_media_without_counting_partial_course(self):
        clock = [0]
        stop_class, original_emit = runner.CourseStop, runner.Report.emit
        class TestStop(stop_class):
            def __init__(self, path, minutes):
                super().__init__(path, minutes, clock=lambda: clock[0])
        def emit(report, kind, **data):
            original_emit(report, kind, **data)
            if kind == 'playback':
                clock[0] = 61
        config = {**runner.DEFAULTS, 'courses': [self.base + '/player'],
                  'course_stop_enabled': True, 'course_stop_minutes': 1}
        identity = functools.partial(runner.read_identity, base=self.base)
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            with patch.object(runner, 'read_identity', identity), \
                 patch.object(runner, 'CourseStop', TestStop), patch.object(runner.Report, 'emit', emit):
                code = runner.run(root, config, root / 'stop')
            rows = [json.loads(line) for line in next((root / 'logs').glob('*.log')).read_text(encoding='utf8').splitlines()]
            summary = next(row for row in rows if row['kind'] == 'summary')
            self.assertEqual(code, 0)
            self.assertEqual(summary['stop_reason'], 'time_limit')
            self.assertEqual(summary['courses_finished'], 0)
            self.assertEqual(summary['courses'][0]['status'], 'stopped')
            self.assertIn('pause', [e['status'] for e in Fixture.events])
            self.assertNotIn('ended', [e['status'] for e in Fixture.events])

    def test_logout_uses_site_button_and_revokes_current_session(self):
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), sync_playwright() as p:
            root = Path(tmp)
            context = runner.launch(p, root)
            report = runner.Report(root, action="logout", enabled=False)
            try:
                runner.logout_page(context.pages[0], report, base=self.base)
                self.assertEqual(Fixture.logout_calls, 1)
                self.assertFalse(Fixture.authenticated)
                identity = runner.read_identity(context.pages[0], base=self.base)
                self.assertEqual(identity["state"], "unauthenticated")
            finally:
                context.close()
                report.finish("completed")

    def test_timer_runs_without_course_list_and_reaches_site_end_state(self):
        from playwright.sync_api import sync_playwright
        config = {**runner.DEFAULTS, "activity_mode": "timer", "timer_minutes": 1}
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), sync_playwright() as p:
            root = Path(tmp)
            context = runner.launch(p, root)
            report = runner.Report(root, enabled=False)
            try:
                result = runner.run_timer(context.pages[0], config, report, root / "stop", base=self.base)
                self.assertEqual(result["status"], "ended")
                self.assertEqual(result["completed_seconds"], 60)
                self.assertEqual(result["sessions_completed"], 1)
                self.assertEqual(report.summary["courses_finished"], 0)
                self.assertEqual(Fixture.stats_reads, 0)
            finally:
                context.close()
                report.finish("completed")

    def test_stopping_timer_pauses_site_and_does_not_complete_session(self):
        from playwright.sync_api import sync_playwright
        config = {**runner.DEFAULTS, "activity_mode": "timer", "timer_minutes": 1}
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), sync_playwright() as p:
            root = Path(tmp)
            context = runner.launch(p, root)
            report = runner.Report(root, enabled=False)
            stop = root / "stop"
            original = report.emit
            def cancel(kind, **data):
                original(kind, **data)
                if kind == "timer_progress":
                    stop.touch()
            report.emit = cancel
            try:
                with self.assertRaises(runner.Stopped):
                    runner.run_timer(context.pages[0], config, report, stop, base=self.base)
                result = report.summary["timer"]
                self.assertEqual(result["status"], "stopped")
                self.assertEqual(result["completed_seconds"], 0)
                self.assertFalse(runner.timer_state(context.pages[0], 60)["running"])
            finally:
                context.close()
                report.finish("stopped")

    def test_query_reads_stats_in_player_without_navigation_or_new_tab(self):
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), sync_playwright() as p:
            root = Path(tmp)
            context = runner.launch(p, root)
            page = context.pages[0]
            report = runner.Report(root, enabled=False)
            controls = runner.RuntimeControls(runner.DEFAULTS)
            controls.values["query_id"] = 1
            queries = runner.PlaybackQueries(context, report, controls, source_page=page)
            try:
                result = runner.play_course(page, self.base + "/player", runner.DEFAULTS, report, root / "stop", on_tick=queries.tick)
                self.assertEqual(result["status"], "ended")
                self.assertEqual(page.url, self.base + "/player")
                self.assertEqual(context.pages, [page])
                self.assertEqual(Fixture.stats_reads, 1)
                self.assertEqual(report.summary["stats_samples"][0]["data"]["aggVideoTime"], 239.9)
                self.assertEqual(len([e for e in Fixture.events if e["status"] == "play"]), 1)
            finally:
                context.close()
                report.finish("completed")

    def test_unauthenticated_runner_cannot_start_a_course(self):
        config = {**runner.DEFAULTS, "courses": [self.base + "/player"], "logging_enabled": False}
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            with patch.object(runner, "read_identity", return_value={"state": "unauthenticated", "email": None, "message": "尚未登入"}), patch.object(runner, "play_course") as play:
                self.assertEqual(runner.run(root, config, root / "stop"), 1)
                play.assert_not_called()
            self.assertFalse((root / "logs").exists())

    def test_stop_pauses_media_and_never_reports_completed(self):
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), sync_playwright() as p:
            root = Path(tmp)
            context = runner.launch(p, root)
            page = context.pages[0]
            stop = root / "stop"
            report = runner.Report(root)
            emit = report.emit
            def stop_after_actual_playback(kind, **data):
                emit(kind, **data)
                if kind == "playback":
                    stop.touch()
            report.emit = stop_after_actual_playback
            try:
                with self.assertRaises(runner.Stopped):
                    runner.play_course(page, self.base + "/player", runner.DEFAULTS, report, stop)
                self.assertEqual(report.summary["courses"][0]["status"], "stopped")
                _, state = runner.media_state(page)
                self.assertTrue(state["paused"])
            finally:
                context.close()
                report.finish("stopped")

    def test_iframe_media_is_observed_to_actual_end(self):
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), sync_playwright() as p:
            root = Path(tmp)
            context = runner.launch(p, root)
            report = runner.Report(root)
            try:
                result = runner.play_course(context.pages[0], self.base + "/iframe", runner.DEFAULTS, report, root / "stop")
                self.assertEqual(result["status"], "ended")
            finally:
                context.close()
                report.finish("completed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
