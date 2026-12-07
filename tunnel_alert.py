#!/usr/bin/env python3
"""tunnel-alert: watches tunnels and services on a Linux server and reports outages to Telegram.

Standard library only (Python 3.8+). https://github.com/mehdi484/tunnel-alert-bot (MIT)
"""

import argparse
import configparser
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor

VERSION = "1.0.0"
REPO = "mehdi484/tunnel-alert-bot"
DEFAULT_CONFIG = "/etc/tunnel-alert/config.ini"
DEFAULT_STATE = "/var/lib/tunnel-alert/state.json"
APP_DIR = "/opt/tunnel-alert"
SERVICE = "tunnel-alert"
LATE_AFTER = 120  # seconds; older queued alerts get a "delivered late" note

TEXT = {
    "fa": {
        "down": "🔴 {check} قطع شد\n🖥 {server}\n📝 {detail}\n🕒 {time}",
        "up": "🟢 {check} دوباره وصل شد\n🖥 {server}\n⏱ مدت قطعی: {duration}\n🕒 {time}",
        "still_down": "⏳ {check} هنوز قطع است ({duration})\n🖥 {server}\n📝 {detail}",
        "started": "▶️ مانیتور روی {server} روشن شد.",
        "test": "✅ پیام آزمایشی از {server}. ربات درست کار می‌کند.",
        "status_head": "📊 وضعیت {server}\n🕒 {time}",
        "down_for": "قطع از {duration} پیش",
        "muted": "🔕 هشدارها تا {minutes} دقیقه خاموش شد.",
        "unmuted": "🔔 هشدارها دوباره روشن شد.",
        "muted_note": "🔕 هشدارها تا {time} خاموش است.",
        "checking": "🔄 در حال بررسی…",
        "late": "⌛ این پیام {delay} دیرتر رسید، چون تلگرام از سرور در دسترس نبود.",
        "your_id": "شناسهٔ این چت: {chat_id}",
        "help": ("دستورها:\n/status وضعیت فعلی\n/check همین الان دوباره بررسی کن\n"
                 "/mute 60 خاموش کردن هشدارها برای ۶۰ دقیقه\n/unmute روشن کردن هشدارها\n/id شناسهٔ این چت"),
        "units": ("ثانیه", "دقیقه", "ساعت", "روز"),
        "and": " و ",
        "waiting": "هنوز بررسی نشده",
    },
    "en": {
        "down": "🔴 {check} is DOWN\n🖥 {server}\n📝 {detail}\n🕒 {time}",
        "up": "🟢 {check} is back UP\n🖥 {server}\n⏱ Downtime: {duration}\n🕒 {time}",
        "still_down": "⏳ {check} is still down ({duration})\n🖥 {server}\n📝 {detail}",
        "started": "▶️ Monitor started on {server}.",
        "test": "✅ Test message from {server}. The bot works.",
        "status_head": "📊 Status of {server}\n🕒 {time}",
        "down_for": "down for {duration}",
        "muted": "🔕 Alerts muted for {minutes} minutes.",
        "unmuted": "🔔 Alerts are on again.",
        "muted_note": "🔕 Alerts are muted until {time}.",
        "checking": "🔄 Checking…",
        "late": "⌛ Delivered {delay} late: Telegram was unreachable from the server.",
        "your_id": "This chat's id: {chat_id}",
        "help": ("Commands:\n/status current status\n/check run all checks now\n"
                 "/mute 60 mute alerts for 60 minutes\n/unmute turn alerts back on\n/id this chat's id"),
        "units": ("s", "min", "h", "d"),
        "and": " ",
        "waiting": "not checked yet",
    },
}


def log(msg):
    print(msg, flush=True)


def fmt_duration(seconds, lang="en"):
    """Two largest units, e.g. '2 h 5 min'."""
    u = TEXT[lang]["units"]
    s = max(0, int(seconds))
    parts = []
    for size, name in ((86400, u[3]), (3600, u[2]), (60, u[1]), (1, u[0])):
        if s >= size or (size == 1 and not parts):
            parts.append("%d %s" % (s // size, name))
            s %= size
        if len(parts) == 2:
            break
    return TEXT[lang]["and"].join(parts)


def fmt_time(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def status_matches(code, spec):
    """spec like '200-399' or '200,204,301'."""
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            if int(lo) <= code <= int(hi):
                return True
        elif code == int(part):
            return True
    return False


# --------------------------------------------------------------------------- checks

def _run(cmd, timeout):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                       universal_newlines=True)
    return p.returncode, p.stdout.strip()


def check_ping(o):
    host = o["host"]
    count = int(o.get("count", 3))
    timeout = int(o.get("timeout", 2))
    min_ok = int(o.get("min_ok", 1))
    _, out = _run(["ping", "-n", "-q", "-c", str(count), "-W", str(timeout), host],
                  timeout=count * (timeout + 1) + 5)
    m = re.search(r"(\d+) (?:packets )?received", out)
    got = int(m.group(1)) if m else 0
    avg = re.search(r"= [\d.]+/([\d.]+)/", out)
    detail = "%s: %d/%d replies" % (host, got, count)
    if got and avg:
        detail += ", %.0f ms" % float(avg.group(1))
    elif not m and out:
        detail = "%s: %s" % (host, out.splitlines()[-1][:150])
    return got >= min_ok, detail


def check_tcp(o):
    host, port = o["host"], int(o["port"])
    started = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=float(o.get("timeout", 5))):
            pass
    except OSError as e:
        return False, "%s:%d %s" % (host, port, e.strerror or e)
    return True, "%s:%d open, %.0f ms" % (host, port, (time.monotonic() - started) * 1000)


def check_http(o):
    url = o["url"]
    expect = o.get("expect_status", "200-399")
    contains = o.get("contains", "")
    ctx = ssl._create_unverified_context() if str(o.get("insecure", "")).lower() in ("1", "true", "yes") else None
    req = urllib.request.Request(url, headers={"User-Agent": "tunnel-alert/" + VERSION})
    started = time.monotonic()
    body = ""
    try:
        with urllib.request.urlopen(req, timeout=float(o.get("timeout", 10)), context=ctx) as r:
            code = r.status
            if contains:
                body = r.read(262144).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception as e:  # URLError, timeouts, TLS errors
        reason = getattr(e, "reason", e)
        return False, "%s: %s" % (url, reason)
    ms = (time.monotonic() - started) * 1000
    if not status_matches(code, expect):
        return False, "%s: HTTP %d" % (url, code)
    if contains and contains not in body:
        return False, "%s: HTTP %d, text not found" % (url, code)
    return True, "%s: HTTP %d, %.0f ms" % (url, code, ms)


def check_wireguard(o):
    iface = o.get("interface", "wg0")
    peer = o.get("peer", "").strip()
    max_age = int(o.get("max_age", 180))
    rc, out = _run(["wg", "show", iface, "latest-handshakes"], 10)
    if rc != 0:
        return False, out or "wg show %s failed" % iface
    newest, found = 0, False
    for line in out.splitlines():
        parts = line.split()
        if len(parts) != 2 or (peer and parts[0] != peer):
            continue
        found = True
        newest = max(newest, int(parts[1]))
    if peer and not found:
        return False, "%s: peer %s… not found" % (iface, peer[:8])
    if not newest:
        return False, "%s: no handshake yet" % iface
    age = int(time.time() - newest)
    return age <= max_age, "%s: last handshake %ds ago" % (iface, age)


def check_service(o):
    unit = o["unit"]
    _, out = _run(["systemctl", "is-active", unit], 10)
    state = out.splitlines()[-1] if out else "unknown"
    return state == "active", "%s: %s" % (unit, state)


def check_interface(o):
    name = o["name"]
    path = "/sys/class/net/%s/operstate" % name
    if not os.path.exists(path):
        return False, "%s: interface missing" % name
    with open(path) as f:
        state = f.read().strip()
    # Point-to-point links (ppp, tun, wg) report "unknown" while up.
    return state in ("up", "unknown"), "%s: %s" % (name, state)


def check_command(o):
    rc, out = _run(["/bin/sh", "-c", o["command"]], float(o.get("timeout", 30)))
    last = out.splitlines()[-1][:200] if out else ""
    return rc == 0, last or "exit code %d" % rc


CHECKS = {
    "ping": (check_ping, ["host"]),
    "tcp": (check_tcp, ["host", "port"]),
    "http": (check_http, ["url"]),
    "wireguard": (check_wireguard, []),
    "service": (check_service, ["unit"]),
    "interface": (check_interface, ["name"]),
    "command": (check_command, ["command"]),
}
GROUPS = ("any", "all")


def run_check(kind, opts):
    try:
        ok, detail = CHECKS[kind][0](opts)
        return bool(ok), detail
    except subprocess.TimeoutExpired:
        return False, "timed out"
    except FileNotFoundError as e:
        return False, "program not found: %s" % (e.filename or e)
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


# --------------------------------------------------------------------------- config

class ConfigError(Exception):
    pass


class Check:
    def __init__(self, name, kind, opts, label, silent, fail_threshold, recover_threshold, members=()):
        self.name, self.kind, self.opts = name, kind, opts
        self.label, self.silent = label, silent
        self.fail_threshold, self.recover_threshold = fail_threshold, recover_threshold
        self.members = list(members)


class Settings:
    def __init__(self, path):
        cp = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(";",))
        try:
            if not cp.read(path, encoding="utf-8"):
                raise ConfigError("cannot read %s" % path)
        except configparser.Error as e:
            raise ConfigError(str(e))
        errors = []
        tg = cp["telegram"] if cp.has_section("telegram") else {}
        gen = cp["general"] if cp.has_section("general") else {}

        def num(sec, key, default, cast=int, lo=None):
            raw = sec.get(key, "") if sec else ""
            try:
                val = cast(raw) if str(raw).strip() != "" else default
            except ValueError:
                errors.append("%s: '%s' is not a number" % (key, raw))
                return default
            if lo is not None and val < lo:
                errors.append("%s must be at least %s" % (key, lo))
                return default
            return val

        def flag(sec, key, default):
            raw = str(sec.get(key, "") if sec else "").strip().lower()
            return default if raw == "" else raw in ("1", "true", "yes", "on")

        self.token = tg.get("token", "").strip()
        self.chat_ids = [c.strip() for c in tg.get("chat_id", "").split(",") if c.strip()]
        self.api_base = (tg.get("api_base", "") or "https://api.telegram.org").strip().rstrip("/")
        self.proxy = tg.get("proxy", "").strip()
        self.commands = flag(tg, "commands", True)
        self.server_name = (gen.get("server_name", "") or socket.gethostname()).strip()
        self.language = (gen.get("language", "") or "fa").strip().lower()
        if self.language not in TEXT:
            errors.append("language must be fa or en")
            self.language = "en"
        self.interval = num(gen, "interval", 30, int, 5)
        self.fail_threshold = num(gen, "fail_threshold", 3, int, 1)
        self.recover_threshold = num(gen, "recover_threshold", 2, int, 1)
        self.remind_every = num(gen, "remind_every", 0, int, 0)
        self.startup_message = flag(gen, "startup_message", True)
        self.state_file = (gen.get("state_file", "") or DEFAULT_STATE).strip()

        if not self.token:
            errors.append("[telegram] token is empty")
        if not self.chat_ids:
            errors.append("[telegram] chat_id is empty")

        self.checks = []
        names = set()
        for sec in cp.sections():
            if not sec.startswith("check:"):
                continue
            name = sec[len("check:"):].strip()
            o = cp[sec]
            kind = o.get("type", "").strip().lower()
            if not name or name in names:
                errors.append("[%s]: empty or duplicate check name" % sec)
                continue
            names.add(name)
            if kind not in CHECKS and kind not in GROUPS:
                errors.append("[%s]: unknown type '%s' (use %s)" % (sec, kind, ", ".join(list(CHECKS) + list(GROUPS))))
                continue
            opts = {k: v.strip() for k, v in o.items()}
            members = []
            if kind in GROUPS:
                members = [m.strip() for m in opts.get("checks", "").split(",") if m.strip()]
                if not members:
                    errors.append("[%s]: 'checks' lists no checks" % sec)
            else:
                for key in CHECKS[kind][1]:
                    if not opts.get(key):
                        errors.append("[%s]: '%s' is required for type %s" % (sec, key, kind))
            self.checks.append(Check(
                name, kind, opts, opts.get("label") or name, flag(o, "silent", False),
                num(o, "fail_threshold", self.fail_threshold, int, 1),
                num(o, "recover_threshold", self.recover_threshold, int, 1), members))
        plain = {c.name for c in self.checks if c.kind not in GROUPS}
        for c in self.checks:
            for m in c.members:
                if m not in plain:
                    errors.append("[check:%s]: '%s' is not a non-group check" % (c.name, m))
        if not self.checks:
            errors.append("no [check:...] sections")
        if errors:
            raise ConfigError("\n".join(errors))


# --------------------------------------------------------------------------- telegram

class TelegramError(Exception):
    def __init__(self, msg, permanent=False, retry_after=0, conflict=False):
        Exception.__init__(self, msg)
        self.permanent, self.retry_after, self.conflict = permanent, retry_after, conflict


class Telegram:
    def __init__(self, token, api_base="https://api.telegram.org", proxy=""):
        self.token, self.api_base = token, api_base.rstrip("/")
        handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
        self.opener = urllib.request.build_opener(*handlers)

    def call(self, method, params=None, timeout=20):
        url = "%s/bot%s/%s" % (self.api_base, self.token, method)
        data = urllib.parse.urlencode(params or {}).encode()
        try:
            with self.opener.open(url, data=data, timeout=timeout) as r:
                j = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                j = json.loads(e.read().decode("utf-8"))
            except Exception:
                raise TelegramError("HTTP %d" % e.code, permanent=e.code in (400, 401, 403, 404))
            desc = j.get("description", "HTTP %d" % e.code)
            retry = int((j.get("parameters") or {}).get("retry_after", 0))
            raise TelegramError(desc, permanent=e.code in (400, 401, 403, 404),
                                retry_after=retry, conflict=e.code == 409)
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise TelegramError("Telegram unreachable: %s" % getattr(e, "reason", e))
        if not j.get("ok"):
            raise TelegramError(j.get("description", "error"))
        return j["result"]

    def send(self, chat_id, text):
        return self.call("sendMessage", {"chat_id": chat_id, "text": text,
                                         "disable_web_page_preview": "true"})


class Outbox:
    """Queues messages and keeps retrying while Telegram is unreachable."""

    def __init__(self, tg, lang, maxlen=500):
        self.tg, self.lang = tg, lang
        self.q = deque(maxlen=maxlen)
        self.cv = threading.Condition()

    def put(self, chat_id, text):
        with self.cv:
            self.q.append((chat_id, text, time.time()))
            self.cv.notify()

    def run(self):
        backoff = 5
        while True:
            with self.cv:
                while not self.q:
                    self.cv.wait()
                item = self.q[0]
            chat_id, text, queued = item
            delay = time.time() - queued
            if delay > LATE_AFTER:
                text += "\n\n" + TEXT[self.lang]["late"].format(delay=fmt_duration(delay, self.lang))
            try:
                self.tg.send(chat_id, text)
                done, backoff = True, 5
            except TelegramError as e:
                log("send to %s failed: %s" % (chat_id, e))
                done = e.permanent
                if not done:
                    time.sleep(e.retry_after or backoff)
                    backoff = min(backoff * 2, 120)
            if done:
                with self.cv:
                    if self.q and self.q[0] is item:
                        self.q.popleft()


# --------------------------------------------------------------------------- monitor

class CheckState:
    def __init__(self):
        self.status = None  # None (unknown), "up" or "down"
        self.ok = None
        self.detail = ""
        self.fails = self.oks = 0
        self.first_fail = self.first_ok = 0.0
        self.down_since = None
        self.last_reminder = 0.0


class Monitor:
    def __init__(self, settings, outbox=None):
        self.s = settings
        self.outbox = outbox
        self.lock = threading.Lock()
        self.states = {c.name: CheckState() for c in settings.checks}
        self.muted_until = 0.0
        self.wake = threading.Event()
        self.status_requests = []
        self.load_state()

    def t(self, key, **kw):
        return TEXT[self.s.language][key].format(server=self.s.server_name, **kw)

    # -- persistence
    def load_state(self):
        try:
            with open(self.s.state_file) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        self.muted_until = float(data.get("muted_until", 0))
        for name, d in (data.get("checks") or {}).items():
            st = self.states.get(name)
            if st and d.get("status") == "down" and d.get("down_since") is not None:
                st.status, st.down_since = "down", float(d["down_since"])
                st.last_reminder = time.time()

    def save_state(self):
        data = {"muted_until": self.muted_until,
                "checks": {n: {"status": st.status, "down_since": st.down_since}
                           for n, st in self.states.items()}}
        try:
            d = os.path.dirname(self.s.state_file)
            if d:
                os.makedirs(d, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=d or ".")
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            os.replace(tmp, self.s.state_file)
        except OSError as e:
            log("cannot save state: %s" % e)

    # -- checking
    def run_checks(self):
        plain = [c for c in self.s.checks if c.kind not in GROUPS]
        with ThreadPoolExecutor(max_workers=min(16, max(1, len(plain)))) as ex:
            futures = {c.name: ex.submit(run_check, c.kind, c.opts) for c in plain}
            results = {n: f.result() for n, f in futures.items()}
        for c in self.s.checks:
            if c.kind in GROUPS:
                oks = [results[m][0] for m in c.members]
                ok = any(oks) if c.kind == "any" else all(oks)
                results[c.name] = (ok, " | ".join(
                    "%s %s" % ("✓" if results[m][0] else "✗", results[m][1]) for m in c.members))
        return results

    def evaluate(self, results, now):
        """Updates states from one round of results; returns the alert texts to send."""
        out = []
        muted = now < self.muted_until
        with self.lock:
            for c in self.s.checks:
                ok, detail = results[c.name]
                st = self.states[c.name]
                st.ok, st.detail = ok, detail
                if ok:
                    st.oks += 1
                    st.fails = 0
                    if st.oks == 1:
                        st.first_ok = now
                else:
                    st.fails += 1
                    st.oks = 0
                    if st.fails == 1:
                        st.first_fail = now
                msg = None
                if st.status != "down" and not ok and st.fails >= c.fail_threshold:
                    st.status, st.down_since, st.last_reminder = "down", st.first_fail, now
                    msg = self.t("down", check=c.label, detail=detail, time=fmt_time(st.first_fail))
                elif st.status == "down" and ok and st.oks >= c.recover_threshold:
                    duration = fmt_duration(st.first_ok - (st.down_since or st.first_ok), self.s.language)
                    st.status, st.down_since = "up", None
                    msg = self.t("up", check=c.label, duration=duration, time=fmt_time(st.first_ok))
                elif st.status is None and ok and st.oks >= c.recover_threshold:
                    st.status = "up"
                elif (st.status == "down" and self.s.remind_every
                      and now - st.last_reminder >= self.s.remind_every):
                    st.last_reminder = now
                    msg = self.t("still_down", check=c.label, detail=detail,
                                 duration=fmt_duration(now - st.down_since, self.s.language))
                if msg and not c.silent and not muted:
                    out.append(msg)
        return out

    def status_text(self, now=None):
        now = now or time.time()
        lines = [self.t("status_head", time=fmt_time(now)), ""]
        with self.lock:
            for c in self.s.checks:
                st = self.states[c.name]
                if st.ok is None:
                    lines.append("⚪ %s: %s" % (c.label, TEXT[self.s.language]["waiting"]))
                    continue
                icon = "🔴" if st.status == "down" else ("🟢" if st.ok else "🟡")
                line = "%s %s: %s" % (icon, c.label, st.detail)
                if st.status == "down" and st.down_since:
                    line += " (%s)" % self.t("down_for", duration=fmt_duration(now - st.down_since, self.s.language))
                lines.append(line)
        if now < self.muted_until:
            lines += ["", self.t("muted_note", time=fmt_time(self.muted_until))]
        return "\n".join(lines)

    def broadcast(self, text):
        for chat in self.s.chat_ids:
            self.outbox.put(chat, text)

    # -- telegram commands
    def handle_message(self, msg, now=None):
        """Returns a reply text (or None) for one incoming Telegram message."""
        now = now or time.time()
        text = (msg.get("text") or "").strip()
        chat = str((msg.get("chat") or {}).get("id", ""))
        if not text.startswith("/") or not chat:
            return None
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        if chat not in self.s.chat_ids:
            return self.t("your_id", chat_id=chat) if cmd in ("/start", "/id") else None
        if cmd in ("/start", "/help"):
            return self.t("help")
        if cmd == "/id":
            return self.t("your_id", chat_id=chat)
        if cmd == "/status":
            return self.status_text(now)
        if cmd == "/check":
            with self.lock:
                self.status_requests.append(chat)
            self.wake.set()
            return self.t("checking")
        if cmd == "/mute":
            try:
                minutes = min(max(int(arg.strip() or 60), 1), 10080)
            except ValueError:
                minutes = 60
            self.muted_until = now + minutes * 60
            self.save_state()
            return self.t("muted", minutes=minutes)
        if cmd == "/unmute":
            self.muted_until = 0
            self.save_state()
            return self.t("unmuted")
        return None

    def poll_commands(self, tg):
        offset = None
        try:  # skip commands sent while the service was stopped
            old = tg.call("getUpdates", {"offset": -1, "timeout": 0})
            if old:
                offset = old[-1]["update_id"] + 1
        except TelegramError:
            pass
        backoff = 5
        while True:
            params = {"timeout": 50, "allowed_updates": '["message"]'}
            if offset is not None:
                params["offset"] = offset
            try:
                updates = tg.call("getUpdates", params, timeout=65)
                backoff = 5
            except TelegramError as e:
                if e.conflict:
                    log("bot commands disabled for 5 min: another program reads this bot's updates (%s)" % e)
                    time.sleep(300)
                else:
                    time.sleep(e.retry_after or backoff)
                    backoff = min(backoff * 2, 120)
                continue
            for u in updates:
                offset = u["update_id"] + 1
                msg = u.get("message") or {}
                reply = self.handle_message(msg)
                if reply:
                    self.outbox.put(str(msg["chat"]["id"]), reply)

    def run_forever(self, tg):
        threading.Thread(target=self.outbox.run, daemon=True, name="outbox").start()
        if self.s.commands:
            threading.Thread(target=self.poll_commands, args=(tg,), daemon=True, name="commands").start()
        log("tunnel-alert %s: %d checks every %ds" % (VERSION, len(self.s.checks), self.s.interval))
        first = True
        while True:
            started = time.time()
            results = self.run_checks()
            for msg in self.evaluate(results, time.time()):
                log(msg.replace("\n", " | "))
                self.broadcast(msg)
            if first and self.s.startup_message:
                self.broadcast(self.t("started") + "\n\n" + self.status_text())
            first = False
            with self.lock:
                requests, self.status_requests = self.status_requests, []
            if requests:
                text = self.status_text()
                for chat in set(requests):
                    self.outbox.put(chat, text)
            self.save_state()
            self.wake.wait(max(1.0, self.s.interval - (time.time() - started)))
            self.wake.clear()


# --------------------------------------------------------------------------- CLI

def load(path):
    try:
        return Settings(path)
    except ConfigError as e:
        sys.exit("Config error in %s:\n%s" % (path, e))


def telegram_for(s):
    return Telegram(s.token, s.api_base, s.proxy)


def cmd_run(a):
    s = load(a.config)
    tg = telegram_for(s)
    Monitor(s, Outbox(tg, s.language)).run_forever(tg)


def cmd_check(a):
    s = load(a.config)
    s.state_file = os.devnull
    m = Monitor(s)
    results = m.run_checks()
    width = max(len(c.label) for c in s.checks)
    bad = 0
    for c in s.checks:
        ok, detail = results[c.name]
        bad += not ok
        print("%s  %-*s  %s" % ("OK  " if ok else "FAIL", width, c.label, detail))
    return 1 if bad else 0


def cmd_test(a):
    s = load(a.config)
    tg = telegram_for(s)
    try:
        me = tg.call("getMe")
    except TelegramError as e:
        print("Telegram error: %s" % e)
        return 1
    rc = 0
    for chat in s.chat_ids:
        try:
            tg.send(chat, TEXT[s.language]["test"].format(server=s.server_name))
            print("sent to %s via @%s" % (chat, me.get("username")))
        except TelegramError as e:
            print("chat %s: %s" % (chat, e))
            rc = 1
    return rc


def cmd_chat_id(a):
    s = None
    try:
        s = Settings(a.config)
    except ConfigError:
        pass
    token = a.token or (s.token if s else "")
    if not token:
        sys.exit("give --token or set it in the config")
    tg = Telegram(token, s.api_base if s else "https://api.telegram.org", s.proxy if s else "")
    try:
        updates = tg.call("getUpdates", {"timeout": 0})
    except TelegramError as e:
        sys.exit("Telegram error: %s%s" % (e, " (stop the service first: systemctl stop tunnel-alert)"
                                           if e.conflict else ""))
    seen = {}
    for u in updates:
        chat = (u.get("message") or u.get("channel_post") or {}).get("chat")
        if chat:
            seen[chat["id"]] = chat.get("title") or " ".join(
                x for x in (chat.get("first_name"), chat.get("last_name")) if x) or chat.get("username", "")
    if not seen:
        print("No messages yet. Send /start to the bot in Telegram, then run this again.")
    for cid, name in seen.items():
        print("%s\t%s" % (cid, name))


def cmd_validate(a):
    s = load(a.config)
    print("OK: %d checks, alerts to %s" % (len(s.checks), ", ".join(s.chat_ids)))


def _installer(*args):
    path = os.path.join(APP_DIR, "install.sh")
    if not os.path.exists(path):
        sys.exit("%s is missing; run the installer again" % path)
    os.execvp("bash", ["bash", path] + list(args))


def cmd_edit(a):
    editor = os.environ.get("EDITOR") or ("nano" if subprocess.call(["sh", "-c", "command -v nano"],
                                                                    stdout=subprocess.DEVNULL) == 0 else "vi")
    subprocess.call([editor, a.config])
    try:
        Settings(a.config)
    except ConfigError as e:
        print("Config error, service not restarted:\n%s" % e)
        return 1
    subprocess.call(["systemctl", "restart", SERVICE])
    print("Saved and restarted.")


def cmd_update(a):
    url = "https://raw.githubusercontent.com/%s/main/install.sh" % REPO
    fd, tmp = tempfile.mkstemp(suffix=".sh")
    os.close(fd)
    if subprocess.call(["curl", "-fsSL", "-o", tmp, url]) != 0:
        sys.exit("download failed: %s" % url)
    os.execvp("bash", ["bash", tmp, "--update"])


def main(argv=None):
    p = argparse.ArgumentParser(prog="tunnel-alert", description="Telegram alerts for tunnel and service outages.")
    p.add_argument("-c", "--config", default=DEFAULT_CONFIG)
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("run", help="run the monitor (what the service does)")
    sub.add_parser("check", help="run every check once and print the result")
    sub.add_parser("test", help="send a test message to Telegram")
    cid = sub.add_parser("chat-id", help="list chats that messaged the bot")
    cid.add_argument("--token", default="")
    sub.add_parser("validate", help="check the config file")
    sub.add_parser("edit", help="edit the config, then restart the service")
    sub.add_parser("logs", help="follow the service log")
    sub.add_parser("restart", help="restart the service")
    sub.add_parser("reconfigure", help="run the setup wizard again")
    sub.add_parser("update", help="install the latest version (keeps the config)")
    sub.add_parser("uninstall", help="remove tunnel-alert")
    sub.add_parser("version")
    a = p.parse_args(argv)
    simple = {
        "run": cmd_run, "check": cmd_check, "test": cmd_test, "chat-id": cmd_chat_id,
        "validate": cmd_validate, "edit": cmd_edit, "update": cmd_update,
    }
    if a.cmd in simple:
        return simple[a.cmd](a) or 0
    if a.cmd == "logs":
        os.execvp("journalctl", ["journalctl", "-u", SERVICE, "-n", "50", "-f"])
    if a.cmd == "restart":
        return subprocess.call(["systemctl", "restart", SERVICE])
    if a.cmd == "reconfigure":
        _installer("--reconfigure")
    if a.cmd == "uninstall":
        _installer("--uninstall")
    if a.cmd == "version":
        print(VERSION)
        return 0
    p.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
