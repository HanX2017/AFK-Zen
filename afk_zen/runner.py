from __future__ import annotations

import contextlib
import json
import math
import os
import random
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

SITE = "https://www.ai-zens.com"
DEFAULT_COURSES = [SITE + path for path in (
    "/learn/lesson5/c9c0a1b8-4bada",
    "/learn/lesson5/7c6b08d2-c1e2c",
    "/learn/lesson5/46d6fc3f-1aea2",
    "/learn/lesson5/1e80e0f7-91313",
    "/learn/plan-videos5/deeply-relax-and-fall-into-deep-sleep",
    "/learn/lesson5/04cee507-0451f",
    "/learn/lesson5/04cee507-0451f",
    "/learn/lesson5/x2orljz8-qz3n9a",
)]
STAT_KEYS = ("aggVideoTime", "aggVideoCount", "avgTime30d", "avgCompare",
             "dateLast14Days", "timeLast14Days")
DEFAULTS = {
    "courses": DEFAULT_COURSES, "max_course_minutes": 180, "stall_timeout_seconds": 90,
    "playback_mode": "random", "poll_seconds": 300, "mute_audio": True,
    "stats_enabled": False, "logging_enabled": True,
    "activity_mode": "courses", "timer_minutes": 60,
    "course_stop_enabled": False, "course_stop_minutes": 60,
}


class TesterError(Exception):
    pass


class Stopped(TesterError):
    pass


class TimeLimitReached(Stopped):
    pass


class CourseStop:
    def __init__(self, path, minutes, clock=time.monotonic):
        self.path, self.clock = path, clock
        self.deadline = clock() + minutes * 60

    def check(self):
        if self.path.exists():
            raise Stopped("使用者停止")
        if self.clock() >= self.deadline:
            raise TimeLimitReached("已達指定播放時間")


class AuthenticationRequired(TesterError):
    pass


class EventDeliveryError(TesterError):
    pass


class TrackingDelivery:
    """Observe real site events and acknowledgements; never create/replay them."""
    def __init__(self, report):
        self.report = report
        self.expected_member = None
        self.batches = {}
        self.records = []
        self.sessions = {}
        self.sequence = 0

    @staticmethod
    def applies(page):
        return urlsplit(page.url).hostname in ("www.ai-zens.com", "ai-zens.com")

    def request(self, req):
        try:
            body = req.post_data_json
        except Exception:
            return
        rows = body if isinstance(body, list) else [body]
        self.sequence += 1
        batch = []
        for row in rows:
            if not isinstance(row, dict) or row.get("event_name") not in ("video_status", "timer_status"):
                continue
            params = row.get("event_params") or {}
            path = urlsplit(row.get("page_location", "")).path
            status = params.get("status")
            key = (row["event_name"], path)
            session = str(row.get("session_id", ""))
            if status in ("play", "start"):
                self.sessions[key] = session
            position = params.get("current_time")
            if type(position) not in (int, float) or not math.isfinite(position):
                position = None
            record = {"name": row["event_name"], "status": status, "path": path,
                      "timestamp": row.get("event_timestamp", 0), "batch": self.sequence,
                      "account_present": row.get("user_id") is not None,
                      "_member": str(row.get("user_id")),
                      "_device": row.get("device_id"),
                      "_session": row.get("session_id"),
                      "position_seconds": position,
                      "session_consistent": key not in self.sessions or self.sessions[key] == session,
                      "delivery": "pending"}
            batch.append(record)
            self.records.append(record)
        self.records = self.records[-500:]
        if batch:
            self.batches[req] = batch

    def response(self, req, status):
        for record in self.batches.pop(req, []):
            record["delivery"] = "accepted" if 200 <= status < 300 else "rejected"
            record["http_status"] = status

    def failed(self, req):
        for record in self.batches.pop(req, []):
            record["delivery"] = "network_error"

    def member_response(self, res):
        try:
            body = res.json()
            member = body.get("me", body)
            if isinstance(member, dict) and member.get("aizen_member_id") is not None:
                self.expected_member = str(member["aizen_member_id"])
        except Exception:
            pass

    def receipt(self, name, status, path, after, *, start_after=None, player_seconds=None):
        records = [r for r in self.records if r["name"] == name and r["status"] == status
                   and r["path"] == path and r["timestamp"] >= after]
        if not records:
            return {"delivery": "not_observed", "event": name, "status": status}
        record = records[-1]
        safe = {k: v for k, v in record.items() if not k.startswith("_")}
        safe["account_matches"] = (record["_member"] == self.expected_member) if self.expected_member else None
        safe["verified"] = (record["delivery"] == "accepted" and record["account_present"]
                            and safe["account_matches"] is True and record["session_consistent"])
        if start_after is not None:
            start_status = "play" if name == "video_status" else "start"
            start = max((r for r in self.records
                         if r["name"] == name and r["status"] == start_status and r["path"] == path
                         and start_after <= r["timestamp"] <= record["timestamp"]),
                        key=lambda r: r["timestamp"], default=None)
            safe["start_event"] = {"delivery": "not_observed"}
            if start is not None:
                safe["start_event"] = {
                    "timestamp": start["timestamp"],
                    "position_seconds": start["position_seconds"],
                    "delivery": start["delivery"],
                    "http_status": start.get("http_status"),
                    "account_matches": start["_member"] == self.expected_member if self.expected_member else None,
                    "same_session": start["_session"] == record["_session"]
                    if start["_session"] and record["_session"] else None,
                    "same_device": start["_device"] == record["_device"]
                    if start["_device"] and record["_device"] else None,
                }
        if player_seconds is not None:
            safe["player_position_seconds"] = player_seconds
            if record["position_seconds"] is not None:
                safe["position_difference_seconds"] = record["position_seconds"] - player_seconds
        return safe

    def wait(self, page, name, status, after, timeout=45, *, start_after=None, player_seconds=None):
        path = urlsplit(page.url).path
        deadline = time.monotonic() + timeout
        self.report.emit("tracking_waiting", event=name, status=status)
        while True:
            receipt = self.receipt(name, status, path, after,
                                   start_after=start_after, player_seconds=player_seconds)
            if receipt.get("delivery") in ("accepted", "rejected", "network_error"):
                break
            if time.monotonic() >= deadline or page.is_closed():
                break
            # Leave the original document alive for async member lookup and batching.
            page.wait_for_timeout(200)
        self.report.emit("tracking_terminal", **receipt)
        return receipt


def require_delivery(receipt):
    if not receipt.get("verified"):
        raise EventDeliveryError("播放已結束，但結束事件、帳號或工作階段尚未通過送達驗證；不宣告已入帳，請查看日誌。")


def canonical_course(url: str) -> str:
    if not isinstance(url, str):
        raise TesterError("課程網址必須是文字。")
    u = urlsplit(url.strip())
    if (u.scheme != "https" or u.netloc not in ("www.ai-zens.com", "ai-zens.com")
            or not re.fullmatch(r"/learn/(?:lesson5|hls-lesson|plan-videos5)/[A-Za-z0-9_-]+/?", u.path)):
        raise TesterError("請填寫 ai-zens.com 的課程網址（lesson5、hls-lesson 或 plan-videos5）。")
    return urlunsplit(("https", "www.ai-zens.com", u.path.rstrip("/"), "", ""))


def load_config(path: Path) -> dict:
    config = {**DEFAULTS, **json.loads(path.read_text(encoding="utf-8-sig"))}
    courses = config["courses"]
    if config["activity_mode"] not in ("courses", "timer"):
        raise TesterError("執行模式必須是 courses 或 timer。")
    if not isinstance(courses, list) or len(courses) > 100 or (config["activity_mode"] == "courses" and not courses):
        raise TesterError("課程清單須包含 1 至 100 個網址。")
    if config["activity_mode"] == "courses":
        config["courses"] = [canonical_course(url) for url in courses]
    minutes = config["timer_minutes"]
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= 10080:
        raise TesterError("計時器目標須為 1 至 10080 個整數分鐘（最多168小時）。")
    for key, low, high in (("max_course_minutes", 1, 1440),
                           ("stall_timeout_seconds", 10, 600),
                           ("poll_seconds", 5, 86400)):
        value = config[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
            raise TesterError(f"{key} 必須介於 {low} 與 {high}。")
    for key in ("mute_audio", "stats_enabled", "logging_enabled", "course_stop_enabled"):
        if not isinstance(config[key], bool):
            raise TesterError(f"{key} 必須是 true 或 false。")
    limit = config["course_stop_minutes"]
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10080:
        raise TesterError("指定播放時間須為 1 至 10080 個整數分鐘。")
    if config["playback_mode"] not in ("once", "loop", "random"):
        raise TesterError("播放模式必須是 once、loop 或 random。")
    config.pop("observe_seconds", None)
    return config


def safe_url(url: str) -> str:
    u = urlsplit(url)
    return urlunsplit((u.scheme, u.netloc, u.path, "", ""))


def safe_events(body) -> list[dict]:
    """Keep playback evidence, never cookies, member/device/session IDs or tokens."""
    rows = body if isinstance(body, list) else [body]
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("event_name")
        if name not in ("video_status", "timer_status", "lesson_complete", "page_view"):
            continue
        params = row.get("event_params") or {}
        if not isinstance(params, dict):
            params = {}
        result.append({"event_name": name, "event_timestamp": row.get("event_timestamp"),
                       "event_params": {k: params[k] for k in (
                           "status", "current_time", "watched", "duration_seconds") if k in params}})
    return result


class Report:
    """Optional action log. Final .log is published when the action ends."""
    def __init__(self, root: Path, action="run", enabled=True):
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
        self.path = root / "logs" / f"{stamp}-{action}.log"
        self.pending = self.path.with_suffix(".log.pending")
        self.stream = None
        self.enabled = enabled
        self.summary = {"started_at": datetime.now().astimezone().isoformat(),
                        "action": action, "status": "running", "courses": [],
                        "courses_finished": 0, "stats_samples": []}

    def emit(self, kind: str, **data):
        row = {"time": datetime.now().astimezone().isoformat(), "kind": kind, **data}
        line = json.dumps(row, ensure_ascii=False, allow_nan=False)
        if self.enabled:
            if self.stream is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.stream = self.pending.open("a", encoding="utf-8")
            # The email is displayed in the UI but is unnecessary in diagnostic logs.
            disk_row = {**row}
            if "email" in disk_row:
                disk_row["email"] = "[omitted]"
            self.stream.write(json.dumps(disk_row, ensure_ascii=False, allow_nan=False) + "\n")
            self.stream.flush()
        print(line, flush=True)

    def finish(self, status: str):
        self.summary.update(status=status, finished_at=datetime.now().astimezone().isoformat())
        self.emit("summary", **self.summary)
        if self.stream:
            self.stream.close()
            self.pending.replace(self.path)
        print(json.dumps({"kind": "finished", "status": status,
                          "log_file": str(self.path) if self.stream else None}, ensure_ascii=False), flush=True)


def playlist(courses, mode, rng=None):
    rng = rng or random.Random()
    last = None
    while True:
        batch = list(courses)
        if not batch:
            return
        if mode == "random":
            rng.shuffle(batch)
            if len(set(batch)) > 1 and batch[0] == last:
                other = next(i for i, value in enumerate(batch) if value != last)
                batch[0], batch[other] = batch[other], batch[0]
        for url in batch:
            yield url
            last = url
        if mode == "once":
            return


class RuntimeControls:
    def __init__(self, config, path=None):
        self.path = path
        self.values = {k: config[k] for k in ("stats_enabled", "poll_seconds", "logging_enabled")}
        self.values["query_id"] = 0

    def read(self):
        if self.path and self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    return self.values.copy()
                for key in ("stats_enabled", "logging_enabled"):
                    if isinstance(raw.get(key), bool):
                        self.values[key] = raw[key]
                seconds = raw.get("poll_seconds")
                if (not isinstance(seconds, bool) and isinstance(seconds, (float, int))
                        and math.isfinite(seconds) and 5 <= seconds <= 86400):
                    self.values["poll_seconds"] = seconds
                query = raw.get("query_id")
                if isinstance(query, int) and not isinstance(query, bool) and query >= 0:
                    self.values["query_id"] = query
            except (OSError, ValueError, TypeError):
                pass  # Atomic updates normally prevent this; retain last valid values.
        return self.values.copy()


class PlaybackQueries:
    def __init__(self, context, report, controls, clock=time.monotonic, source_page=None,
                 session_idle_ms=20*60*1000):
        self.context, self.report, self.controls, self.clock = context, report, controls, clock
        self.source = source_page
        self.page = None
        self.last_enabled = False
        self.last_interval = None
        self.next_at = math.inf
        self.query_id = 0
        self.session_keeper = (SiteSessionKeeper(context, self.source, report, clock=clock,
                                                 idle_ms=session_idle_ms)
                               if self.source and TrackingDelivery.applies(self.source) else None)

    def tick(self):
        values = self.controls.read()
        self.report.enabled = values["logging_enabled"]
        if self.session_keeper:
            self.session_keeper.tick()
        now = self.clock()
        enabled, seconds = values["stats_enabled"], values["poll_seconds"]
        if enabled != self.last_enabled or seconds != self.last_interval:
            self.next_at = now + seconds if enabled else math.inf
            self.last_enabled, self.last_interval = enabled, seconds
        immediate = values["query_id"] != self.query_id
        if not immediate and (not enabled or now < self.next_at):
            return
        self.query_id = values["query_id"]
        self.report.emit("stats_query_started", immediate=immediate)
        try:
            if self.source:
                data = read_stats_in_place(self.source, timeout=15000)
            else:
                if self.page is None or self.page.is_closed():
                    self.page = self.context.new_page()
                data = read_stats(self.page, timeout=15000)
            sample = {"time": datetime.now().astimezone().isoformat(), "data": data}
            self.report.summary["stats_samples"].append(sample)
            self.report.summary["stats_samples"] = self.report.summary["stats_samples"][-200:]
            self.report.emit("stats", data=data, immediate=immediate)
        except AuthenticationRequired:
            self.report.emit("auth", state="unauthenticated", email=None, message="登入已失效，請重新登入。")
            raise
        except TesterError as exc:
            self.report.emit("stats_error", message=str(exc))
        finally:
            self.next_at = self.clock() + seconds if enabled else math.inf


class SiteSessionKeeper:
    """Keep a continuous real session active using the site's own page-view code."""
    READ = """() => ({session:localStorage.getItem('_az_sess_id'),
        age:Date.now()-Number(localStorage.getItem('_az_prev_ts')||0)})"""

    def __init__(self, context, source, report, clock=time.monotonic, base=SITE, idle_ms=20*60*1000):
        self.context, self.source, self.report = context, source, report
        self.clock, self.base, self.idle_ms = clock, base, idle_ms
        self.next_check = 0
        self.expected_session = None

    def tick(self):
        now = self.clock()
        if now < self.next_check:
            return
        self.next_check = now + 30
        before = self.source.evaluate(self.READ)
        if self.expected_session is None:
            self.expected_session = before["session"]
        if self.expected_session and before["session"] != self.expected_session:
            raise EventDeliveryError("網站學習工作階段已更換，停止以免首尾事件無法配對。")
        if before["age"] < self.idle_ms:
            return
        self.report.emit("session_maintenance", message="正在透過網站正常頁面活動維持目前工作階段。")
        keepalive = self.context.new_page()
        try:
            keepalive.goto(self.base + "/product/home", wait_until="domcontentloaded", timeout=30000)
            if urlsplit(keepalive.url).path.startswith("/login"):
                raise AuthenticationRequired("登入已失效，請重新登入。")
            keepalive.wait_for_function("""() => Date.now()-Number(localStorage.getItem('_az_prev_ts')||0)<60000""", timeout=20000)
            after = self.source.evaluate(self.READ)
            if self.expected_session and after["session"] != self.expected_session:
                raise EventDeliveryError("網站工作階段未能持續，停止以免記錄配對錯誤。")
            self.expected_session = after["session"]
            self.report.emit("session_maintained", same_session=True)
            # Let the site's actual page-view batch finish before closing the helper.
            keepalive.wait_for_timeout(11000)
        finally:
            keepalive.close()


@contextlib.contextmanager
def profile_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    handle = (root / ".profile.lock").open("a+b")
    handle.seek(0)
    handle.write(b"0")
    handle.flush()
    handle.seek(0)
    locked = False
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as exc:
            raise TesterError("已有登入或播放程序使用此專案，請先停止該程序。") from exc
        yield
    finally:
        if locked:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def launch(playwright, root: Path, *, headed=False, mute=True):
    from playwright.sync_api import Error
    for channel in ("chrome", "msedge"):
        try:
            return playwright.chromium.launch_persistent_context(
                str(root / ".session"), channel=channel, headless=not headed,
                viewport={"width": 1440, "height": 900}, locale="zh-TW",
                args=["--mute-audio"] if mute else [],
            )
        except Error as exc:
            message = str(exc).lower()
            if not any(text in message for text in ("executable doesn't exist", "is not found", "not found at")):
                raise
    raise TesterError("未找到 Chrome 或 Microsoft Edge，請先安裝其中一個瀏覽器後重試。")


def attach_observers(context, report: Report):
    delivery = TrackingDelivery(report)
    def tracked(req):
        u = urlsplit(req.url)
        return u.hostname == "aire.ai-zens.com" and u.path == "/e/i" and req.method == "POST"

    def request(req):
        if tracked(req):
            delivery.request(req)
            try:
                report.emit("tracking_request", events=safe_events(req.post_data_json))
            except (ValueError, TypeError):
                report.emit("tracking_request", parse_error=True)

    def response(res):
        u = urlsplit(res.url)
        if u.hostname == "core.ai-zens.com" and u.path in ("/member/bootstrap", "/v1/me"):
            delivery.member_response(res)
        if tracked(res.request):
            delivery.response(res.request, res.status)
            report.emit("tracking_response", status=res.status, ok=res.ok)

    def failed(req):
        if tracked(req):
            delivery.failed(req)
            report.emit("tracking_failed", reason="network_error")

    context.on("request", request)
    context.on("response", response)
    context.on("requestfailed", failed)
    return delivery


def check_stop(stop: Path):
    if isinstance(stop, CourseStop):
        stop.check()
        return
    if stop.exists():
        raise Stopped("使用者停止")


def pump(page, seconds: float, stop: Path):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        check_stop(stop)
        page.wait_for_timeout(min(500, max(1, (deadline - time.monotonic()) * 1000)))


def stats_fields(data):
    if not isinstance(data, dict) or not all(k in data for k in ("aggVideoTime", "aggVideoCount")):
        raise TesterError("個人數據格式已改變，請檢查網站更新。")
    return {k: data[k] for k in STAT_KEYS if k in data}


def read_stats_in_place(page, *, timeout):
    """Read with the site's existing client, without navigating or opening a tab."""
    try:
        result = page.evaluate("""async timeout => {
            if (document.querySelector('[data-testid="login-submit-button"]')) return { status: 401 };
            const entry = [...document.scripts].find(script => {
                if (script.type !== 'module' || !script.src) return false;
                const url = new URL(script.src);
                return url.origin === location.origin && /^\\/assets\\/index-[\\w-]+\\.js$/.test(url.pathname);
            });
            if (!entry) return {};
            let timer;
            try {
                const query = (async () => {
                    // This is the site's own authenticated GET client in the current entry bundle.
                    const { d: client } = await import(entry.src);
                    if (typeof client?.get !== 'function') return {};
                    try {
                        return { data: await client.get('https://aire.ai-zens.com/api/my-data') };
                    } catch (error) {
                        const status = /^\\[(\\d{3})\\]/.exec(String(error?.message || ''));
                        return { status: status ? Number(status[1]) : undefined };
                    }
                })();
                return await Promise.race([query, new Promise(resolve => {
                    timer = setTimeout(() => resolve({}), timeout);
                })]);
            } finally {
                clearTimeout(timer);
            }
        }""", timeout)
    except Exception as exc:
        raise TesterError("播放中無法查詢數據，請稍後重試。") from exc
    if result.get("status") in (401, 403):
        raise AuthenticationRequired("登入已失效，請重新登入。")
    if "data" not in result:
        raise TesterError("播放中無法查詢數據，可在播放停止後立即查詢。")
    return stats_fields(result["data"])


def read_stats(page, *, base=SITE, timeout=30000):
    try:
        with page.expect_response(lambda r: urlsplit(r.url).path == "/api/my-data"
                                  and urlsplit(r.url).hostname in ("aire.ai-zens.com", "127.0.0.1", "localhost"), timeout=timeout) as pending:
            page.goto(base + "/account/my-data", wait_until="domcontentloaded", timeout=timeout)
        response = pending.value
        if response.status in (401, 403):
            raise AuthenticationRequired("登入已失效，請重新登入。")
        if not response.ok:
            raise TesterError(f"個人數據讀取失敗（HTTP {response.status}），請先重新登入。")
        return stats_fields(response.json())
    except TesterError:
        raise
    except Exception as exc:
        if not page.is_closed() and urlsplit(page.url).path.startswith("/login"):
            raise AuthenticationRequired("尚未登入，請先登入帳號。") from exc
        raise TesterError("無法讀取個人數據。請先完成登入，或檢查網路與網站狀態。") from exc


def read_identity(page, *, base=SITE, timeout=8000):
    """Race the real member response against the SPA's inline login screen."""
    responses = []
    def capture(response):
        url = urlsplit(response.url)
        if url.path == "/member/data" and url.hostname in ("core.ai-zens.com", "127.0.0.1", "localhost"):
            responses.append(response)
    page.on("response", capture)
    deadline = time.monotonic() + timeout / 1000
    try:
        # Commit avoids waiting on unrelated assets before detecting the login form.
        page.goto(base + "/account/profile", wait_until="commit", timeout=timeout)
        while not page.is_closed():
            if (urlsplit(page.url).path.startswith("/login")
                    or page.get_by_test_id("login-submit-button").is_visible()):
                return {"state": "unauthenticated", "email": None, "message": "尚未登入，請按「登入帳號」。"}
            if responses:
                response = responses.pop(0)
                if response.status in (401, 403):
                    return {"state": "unauthenticated", "email": None, "message": "尚未登入或登入已失效。"}
                if not response.ok:
                    return {"state": "unknown", "email": None, "message": "暫時無法確認登入狀態。"}
                body = response.json()
                email = body.get("email") if isinstance(body, dict) else None
                if isinstance(email, str) and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
                    return {"state": "authenticated", "email": email, "message": "已登入"}
                return {"state": "unknown", "email": None, "message": "帳號回應未提供有效 email，請重新登入。"}
            if time.monotonic() >= deadline:
                break
            page.wait_for_timeout(100)
    except Exception:
        pass
    finally:
        page.remove_listener("response", capture)
    return {"state": "unknown", "email": None, "message": "無法確認登入狀態，可按「登入帳號」或稍後重新確認。"}


def require_identity(page, report):
    identity = read_identity(page)
    report.emit("auth", **identity)
    if identity["state"] != "authenticated":
        if identity["state"] == "unauthenticated":
            raise AuthenticationRequired(identity["message"])
        raise TesterError(identity["message"])
    return identity


MEDIA_STATE = """v => ({current_time: Number.isFinite(v.currentTime) ? v.currentTime : 0,
    duration: Number.isFinite(v.duration) ? v.duration : null,
    paused: v.paused, ended: v.ended, ready_state: v.readyState,
    playback_rate: v.playbackRate, error_code: v.error ? v.error.code : null})"""


def media_state(page):
    for frame in page.frames:
        try:
            video = frame.locator("video").first
            if video.count():
                return video, video.evaluate(MEDIA_STATE, timeout=3000)
        except Exception:
            continue
    return None, None


def pause_media(page):
    for frame in page.frames:
        try:
            frame.locator("video").evaluate_all("videos => videos.forEach(v => v.pause())")
        except Exception:
            pass


def timer_sessions(total_minutes):
    """Only choose durations exposed by the site's hour/minute selectors."""
    choices = sorted({hour * 60 + minute for hour in range(7)
                      for minute in (*range(11), *range(15, 60, 5))
                      if hour * 60 + minute > 0}, reverse=True)
    remaining = total_minutes
    while remaining > 0:
        chunk = next(value for value in choices if value <= remaining)
        yield chunk
        remaining -= chunk


def timer_state(page, seconds):
    return page.evaluate("""seconds => {
        const h = document.querySelector('[data-testid="timer-hour-digit"]');
        const m = document.querySelector('[data-testid="timer-minute-digit"]');
        const b = document.querySelector('[data-testid="timer-play-pause"]');
        if (!h || !m || !b) return null;
        let remaining = Number(h.value)*3600 + Number(m.value)*60;
        const circle = document.querySelector('circle[stroke-dasharray]');
        if (circle) {
            const length = parseFloat(circle.getAttribute('stroke-dasharray'));
            const offset = parseFloat(circle.getAttribute('stroke-dashoffset'));
            if (length > 0 && Number.isFinite(offset))
                remaining = Math.round(seconds * Math.max(0, Math.min(1, 1-offset/length)));
        }
        return {running: h.disabled && m.disabled, remaining_seconds: remaining,
            ended: !h.disabled && !m.disabled && b.disabled && Number(h.value)===0 && Number(m.value)===0};
    }""", seconds)


def stop_timer(page):
    try:
        if page.get_by_test_id("timer-hour-digit").is_disabled(timeout=2000):
            page.get_by_test_id("timer-play-pause").click(timeout=3000)
    except Exception:
        pass


def run_timer(page, config, report, stop, on_tick=None, *, base=SITE, startup_timeout=45, delivery=None):
    target = config["timer_minutes"] * 60
    result = {"status": "loading", "target_seconds": target, "completed_seconds": 0,
              "elapsed_seconds": 0, "sessions_completed": 0}
    report.summary["timer"] = result
    report.emit("timer_loading", target_seconds=target)
    started = None
    event_after = None
    seconds = 0
    try:
        page.goto(base + "/learn/timer", wait_until="domcontentloaded", timeout=45000)
        hours = page.get_by_test_id("timer-hour-digit")
        minutes = page.get_by_test_id("timer-minute-digit")
        button = page.get_by_test_id("timer-play-pause")
        hours.wait_for(timeout=30000)
        for chunk in timer_sessions(config["timer_minutes"]):
            check_stop(stop)
            event_after = int(time.time() * 1000)
            seconds = chunk * 60
            hours.select_option(str(chunk // 60))
            minutes.select_option(str(chunk % 60))
            button.click(timeout=int(startup_timeout * 1000))
            deadline = time.monotonic() + startup_timeout
            while True:
                check_stop(stop)
                state = timer_state(page, seconds)
                if state and state["running"]:
                    break
                if time.monotonic() >= deadline:
                    raise TesterError("計時器未開始，請確認方案權限、音樂載入及連線狀態。")
                pump(page, .5, stop)
            session_start = time.monotonic()
            started = started or session_start
            result["status"] = "running"
            report.emit("timer_session_started", session_seconds=seconds, target_seconds=target)
            next_log = 0
            last_remaining = seconds + 1
            advanced = session_start
            while True:
                check_stop(stop)
                if urlsplit(page.url).path.startswith("/login"):
                    raise AuthenticationRequired("登入已失效，請重新登入。")
                state = timer_state(page, seconds)
                if not state:
                    raise TesterError("計時器頁面已離開或介面已改版。")
                now = time.monotonic()
                active_seconds = min(seconds, max(0, seconds - state["remaining_seconds"]))
                result["elapsed_seconds"] = result["completed_seconds"] + active_seconds
                if state["remaining_seconds"] < last_remaining:
                    advanced, last_remaining = now, state["remaining_seconds"]
                if state["ended"]:
                    if delivery and delivery.applies(page):
                        receipt = delivery.wait(page, "timer_status", "ended", event_after,
                                                start_after=event_after, player_seconds=seconds)
                        result["last_receipt"] = receipt
                        require_delivery(receipt)
                    result["completed_seconds"] += seconds
                    result["elapsed_seconds"] = result["completed_seconds"]
                    result["sessions_completed"] += 1
                    report.emit("timer_session_ended", **result)
                    break
                if not state["running"]:
                    raise TesterError("網站計時器已暫停，可能為串流限制或載入錯誤；未記為完成。")
                if now - advanced > config["stall_timeout_seconds"]:
                    raise TesterError("網站倒數長時間未前進，已停止計時器。")
                if now - session_start > seconds + config["stall_timeout_seconds"]:
                    raise TesterError("計時器超過目標時間仍未結束。")
                if now >= next_log:
                    report.emit("timer_progress", elapsed_seconds=result["elapsed_seconds"],
                                target_seconds=target, session_remaining=state["remaining_seconds"],
                                sessions_completed=result["sessions_completed"])
                    next_log = now + 1
                if on_tick:
                    on_tick()
                pump(page, .5, stop)
        result["status"] = "ended"
        report.emit("timer_ended", **result)
        return result
    except Stopped:
        result["status"] = "stopped"
        raise
    except Exception:
        result["status"] = "error"
        raise
    finally:
        if started:
            result["wall_seconds"] = round(time.monotonic() - started, 3)
        try:
            state = timer_state(page, seconds)
        except Exception:
            state = None
        pause_after = int(time.time() * 1000)
        stop_timer(page)
        if state and state["running"] and delivery and delivery.applies(page):
            elapsed = min(seconds, max(0, seconds - state["remaining_seconds"]))
            result["stop_receipt"] = delivery.wait(page, "timer_status", "pause", pause_after,
                                                   start_after=event_after, player_seconds=elapsed)


def start_media(page, stop: Path, *, timeout=45):
    deadline = time.monotonic() + timeout
    attempted = False
    while time.monotonic() < deadline:
        check_stop(stop)
        video, state = media_state(page)
        if state and not state["paused"] and state["current_time"] > 0:
            return
        # Click the site's overlay once; never repeatedly toggle a buffering player.
        if not attempted:
            for frame in page.frames:
                button = frame.get_by_role("button", name=re.compile(r"^(播放影片|Play video|播放|Play)$", re.I)).first
                try:
                    if button.count() and button.is_visible() and button.is_enabled():
                        button.click(timeout=3000)
                        attempted = True
                        break
                except Exception:
                    continue
        if state and state["error_code"]:
            raise TesterError(f"播放器錯誤：媒體錯誤代碼 {state['error_code']}。")
        pump(page, 0.5, stop)
    raise TesterError("45 秒內未開始實際播放；可能尚未登入、課程未解鎖或播放器載入失敗。")


def play_course(page, url, config, report, stop, *, startup_timeout=45, on_tick=None, delivery=None):
    result = {"url": safe_url(url), "status": "loading", "current_time": 0}
    report.summary["courses"].append(result)
    report.summary["courses"] = report.summary["courses"][-200:]
    report.emit("course_loading", url=safe_url(url))
    try:
        event_after = int(time.time() * 1000)
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        start_media(page, stop, timeout=startup_timeout)
        started = time.monotonic()
        advanced = started
        last_position = -1
        next_log = 0
        while True:
            check_stop(stop)
            if urlsplit(page.url).path.startswith("/login"):
                raise AuthenticationRequired("登入已失效，請重新登入。")
            _, state = media_state(page)
            now = time.monotonic()
            if state:
                result["current_time"] = state["current_time"]
                if state["error_code"]:
                    raise TesterError(f"播放中發生媒體錯誤 {state['error_code']}。")
                if state["current_time"] > last_position + 0.05:
                    advanced = now
                    last_position = state["current_time"]
                if abs(state["playback_rate"] - 1) > 0.001:
                    raise TesterError("播放器速度不是 1 倍速，測試停止。")
                if now >= next_log or state["ended"]:
                    report.emit("playback", url=safe_url(url), **state)
                    next_log = now + 5
                if state["ended"]:
                    if delivery and delivery.applies(page):
                        receipt = delivery.wait(page, "video_status", "ended", event_after,
                                                start_after=event_after, player_seconds=state["current_time"])
                        result["last_receipt"] = receipt
                        require_delivery(receipt)
                    result["status"] = "ended"
                    report.summary["courses_finished"] += 1
                    report.emit("course_ended", url=safe_url(url), count=report.summary["courses_finished"])
                    return result
            if on_tick:
                on_tick()
            check_stop(stop)
            if now - advanced > config["stall_timeout_seconds"]:
                raise TesterError("影片長時間沒有前進，已停止，未記為播放完成。")
            if now - started > config["max_course_minutes"] * 60:
                raise TesterError("超過單堂播放時間上限，已停止，未記為播放完成。")
            pump(page, 0.5, stop)
    except Stopped:
        result["status"] = "stopped"
        raise
    except Exception:
        result["status"] = "error"
        raise
    finally:
        _, state = media_state(page)
        running = state and not state["paused"] and not state["ended"]
        pause_after = int(time.time() * 1000)
        pause_media(page)
        if running and delivery and delivery.applies(page):
            result["stop_receipt"] = delivery.wait(page, "video_status", "pause", pause_after,
                                                   start_after=event_after, player_seconds=state["current_time"])


def run(root: Path, config: dict, stop: Path, control=None):
    from playwright.sync_api import sync_playwright
    controls = RuntimeControls(config, control)
    report = Report(root, enabled=controls.read()["logging_enabled"])
    report.summary["credit_status"] = "not_verified"
    status = "error"
    try:
        with profile_lock(root), sync_playwright() as p:
            context = launch(p, root, mute=config["mute_audio"])
            page = context.pages[0] if context.pages else context.new_page()
            delivery = attach_observers(context, report)
            try:
                check_stop(stop)
                require_identity(page, report)
                is_timer = config.get("activity_mode", "courses") == "timer"
                # The site expires idle sessions at 30 minutes. Leave margin without
                # opening an extra page in a course lasting less than 25 minutes.
                idle_minutes = 20 if is_timer else 25
                queries = PlaybackQueries(context, report, controls, source_page=page,
                                          session_idle_ms=idle_minutes * 60 * 1000)
                if is_timer:
                    run_timer(page, config, report, stop, on_tick=queries.tick, delivery=delivery)
                else:
                    if config.get("course_stop_enabled", False):
                        stop = CourseStop(stop, config["course_stop_minutes"])
                        report.emit("time_limit_started", minutes=config["course_stop_minutes"])
                    for url in playlist(config["courses"], config["playback_mode"]):
                        check_stop(stop)
                        play_course(page, url, config, report, stop, on_tick=queries.tick, delivery=delivery)
                # Only flush the website's own buffer; no post-playback stats queries.
                report.emit("finishing")
                pump(page, 11, stop)
                status = "completed"
            finally:
                # Pause first, then navigate normally so the site's pagehide handlers run.
                pause_media(page)
                if not page.is_closed():
                    try:
                        page.goto("about:blank", timeout=10000)
                        page.wait_for_timeout(1500)
                    except Exception:
                        pass
                context.close()
    except TimeLimitReached:
        status = "completed"
        report.summary["stop_reason"] = "time_limit"
        report.emit("time_limit_reached", message="已達指定播放時間，已停止播放並整理紀錄。")
    except (Stopped, KeyboardInterrupt):
        status = "stopped"
        report.emit("stopped", message="已停止播放。")
    except AuthenticationRequired as exc:
        report.emit("auth", state="unauthenticated", email=None, message=str(exc))
        report.emit("error", message=str(exc))
    except TesterError as exc:
        report.emit("error", message=str(exc))
    except Exception as exc:
        # Browser exceptions may contain signed media URLs. Do not persist their text.
        report.emit("error", message=f"執行失敗（{type(exc).__name__}）。請確認 Chrome 已安裝、登入狀態及網路。")
    finally:
        report.enabled = controls.read()["logging_enabled"]
        report.finish(status)
    return 0 if status == "completed" else 2 if status == "stopped" else 1


def account_action(root: Path, action: str, stop: Path, logging_enabled=True):
    from playwright.sync_api import sync_playwright
    report = Report(root, action=action, enabled=logging_enabled)
    status = "error"
    try:
        with profile_lock(root), sync_playwright() as p:
            context = launch(p, root, headed=action == "login")
            try:
                page = context.pages[0] if context.pages else context.new_page()
                if action == "logout":
                    check_stop(stop)
                    logout_page(page, report)
                    status = "completed"
                elif action == "login":
                    page.goto(SITE + "/account/profile", wait_until="domcontentloaded")
                    report.emit("login", message="請在專用 Chrome 視窗手動登入；完成後會自動保存並關閉。")
                    deadline = time.monotonic() + 900
                    while time.monotonic() < deadline:
                        check_stop(stop)
                        if not context.pages:
                            raise TesterError("登入視窗已關閉。")
                        page = context.pages[0]
                        if (page.locator('[data-testid="my-data-page"]').count()
                                or page.locator('a[href*="/account/my-favorite"]').count()):
                            require_identity(page, report)
                            status = "completed"
                            break
                        page.wait_for_timeout(500)
                    else:
                        raise TesterError("登入等待超時（15 分鐘）。")
                else:
                    identity = read_identity(page)
                    report.emit("auth", **identity)
                    if action == "auth":
                        status = "completed" if identity["state"] != "unknown" else "error"
                    else:
                        if identity["state"] != "authenticated":
                            raise TesterError(identity["message"])
                        check_stop(stop)
                        data = read_stats(page)
                        report.summary["stats_samples"].append({"time": datetime.now().astimezone().isoformat(), "data": data})
                        report.emit("stats", data=data, immediate=True)
                        status = "completed"
            finally:
                context.close()
    except (Stopped, KeyboardInterrupt):
        status = "stopped"
    except AuthenticationRequired as exc:
        report.emit("auth", state="unauthenticated", email=None, message=str(exc))
        report.emit("error", message=str(exc))
    except TesterError as exc:
        report.emit("error", message=str(exc))
    except Exception as exc:
        report.emit("error", message=f"讀取失敗（{type(exc).__name__}）。")
    finally:
        report.finish(status)
    return 0 if status == "completed" else 2 if status == "stopped" else 1


def login(root, stop, logging_enabled=True):
    return account_action(root, "login", stop, logging_enabled)


def stats_only(root, logging_enabled=True, stop=None):
    return account_action(root, "stats", stop or root / ".control" / "cli.stop", logging_enabled)


def logout_page(page, report, *, base=SITE):
    identity = read_identity(page, base=base)
    if identity["state"] == "unauthenticated":
        report.emit("auth", **identity)
        return
    if identity["state"] != "authenticated":
        raise TesterError("無法確認目前帳號，請稍後重試登出。")
    page.get_by_test_id("topbar-user-menu-trigger").click(timeout=10000)
    server_ok = False
    try:
        with page.expect_response(lambda r: urlsplit(r.url).path == "/v1/auth/logout"
                                  and r.request.method == "POST", timeout=15000) as pending:
            page.get_by_test_id("topbar-menu-logout").click(timeout=10000)
        server_ok = pending.value.ok
    except Exception:
        pass
    # The site's logout handler revokes this session and clears its local tokens.
    page.get_by_test_id("topbar-user-menu-trigger").wait_for(state="detached", timeout=15000)
    report.emit("auth", state="unauthenticated", email=None, message="已登出")
    report.emit("logout_done", server_confirmed=server_ok,
                message="已登出此專案帳號。" if server_ok else "已清除網站本機登入狀態；伺服器撤銷回應未確認。")
