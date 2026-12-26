#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Douyin-Fetch 本地服务 —— 零额外后端依赖（只用 Python 标准库）。

启动:
    python webui.py                # 打开 http://127.0.0.1:8848
    python webui.py --port 9000
    python webui.py --no-browser
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import queue
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import dy_downloader as dy
from history_db import HistoryDB

VERSION = "1.1.0"


def app_paths():
    if getattr(sys, "frozen", False):
        root = Path(sys.executable).resolve().parent
        resources = Path(sys._MEIPASS)
    else:
        root = resources = Path(__file__).resolve().parent
    return root, resources / "webui", root / "douyin_dl"


ROOT, WEB_DIR, DEFAULT_OUT = app_paths()
HISTORY_DB = HistoryDB(ROOT / "history.db")  # Connections open on demand.


SETTINGS_LOCK = threading.Lock()


def validate_settings(values):
    if not isinstance(values, dict):
        raise ValueError
    for key, value in values.items():
        if key in ("audio", "cover", "gif", "keep_mp4", "show", "skip_existing"):
            valid = type(value) is bool
        elif key in ("width", "fps"):
            low, high = (80, 1600) if key == "width" else (5, 30)
            valid = type(value) is int and low <= value <= high
        elif key in ("out", "cookies"):
            valid = isinstance(value, str) and len(value) <= 32767 and "\0" not in value
        else:
            valid = False
        if not valid:
            raise ValueError
    return values


def settings(update=None):
    path = ROOT / "settings.json"
    with SETTINGS_LOCK:
        try:
            values = validate_settings(json.loads(path.read_text(encoding="utf-8")))
        except (FileNotFoundError, ValueError):
            values = {}
        if update is not None:
            values.update(validate_settings(update))
            tmp = tempfile.NamedTemporaryFile(dir=ROOT, prefix=".settings-", suffix=".tmp",
                                               mode="w", encoding="utf-8", delete=False)
            try:
                with tmp:
                    json.dump(values, tmp, ensure_ascii=False, indent=2)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        return values


def now():
    return time.time()


def fmt_ts(ts):
    try:
        return time.strftime("%H:%M:%S", time.localtime(ts))
    except Exception:
        return ""


# --------------------------------------------------------------------------
# 事件总线（SSE）
# --------------------------------------------------------------------------

class EventBus:
    def __init__(self, limit=6000):
        self.events = deque(maxlen=limit)
        self.seq = 0
        self.cv = threading.Condition()
        self.lock = threading.Lock()

    def emit(self, job_id, kind, payload=None):
        payload = payload or {}
        with self.cv:
            self.seq += 1
            event = {"seq": self.seq, "t": now(), "job": job_id, "type": kind}
            event.update(payload)
            self.events.append(event)
            self.cv.notify_all()
            return event

    def slice_from(self, since_seq):
        with self.cv:
            items = list(self.events)
        return [e for e in items if e["seq"] > since_seq]

    def wait(self, since_seq, timeout=15.0):
        """等到有新事件或超时，返回 since 之后的事件。"""
        with self.cv:
            if self.events and self.events[-1]["seq"] > since_seq:
                return [e for e in self.events if e["seq"] > since_seq]
            self.cv.wait(timeout)
            return [e for e in self.events if e["seq"] > since_seq]


BUS = EventBus()


# --------------------------------------------------------------------------
# 任务
# --------------------------------------------------------------------------

class Job:
    def __init__(self, items, options, kind="download"):
        self.id = uuid.uuid4().hex[:12]
        self.items = items
        self.options = options
        self.kind = kind
        self.status = "queued"
        self.created = now()
        self.started = None
        self.finished = None
        self.details = {}
        self.indices = None
        self.results = []
        self.errors = []
        self.item_states = ["queued"] * len(items)
        self.item_errors = {}
        self.progress = None
        self.logs = []
        self.out_root = None
        self.folder = None
        self.cancel_event = threading.Event()

    # ---------- 序列化 ----------
    def summary(self):
        return {
            "id": self.id,
            "kind": self.kind,
            "items": self.items,
            "status": self.status,
            "created": self.created,
            "started": self.started,
            "finished": self.finished,
            "out_root": self.out_root,
            "folder": self.folder,
            "count": len(self.results),
            "errors": len(self.errors),
            "options": self.options,
        }

    def full(self):
        data = self.summary()
        data["results"] = self.results
        data["error_items"] = self.errors
        data["item_states"] = self.item_states
        data["item_errors"] = {str(k): v for k, v in self.item_errors.items()}
        data["progress"] = self.progress
        data["logs"] = self.logs
        return data


class JobStore:
    def __init__(self):
        self.jobs = {}
        self.order = []
        self.lock = threading.Lock()

    def add(self, job):
        with self.lock:
            self.jobs[job.id] = job
            self.order.append(job.id)
        return job

    def get(self, job_id):
        with self.lock:
            return self.jobs.get(job_id)

    def list(self):
        with self.lock:
            return [self.jobs[i] for i in self.order if i in self.jobs]

    def remove(self, job_id):
        with self.lock:
            self.jobs.pop(job_id, None)
            if job_id in self.order:
                self.order.remove(job_id)


STORE = JobStore()
WORK_QUEUE: "queue.Queue[Job]" = queue.Queue()


# --------------------------------------------------------------------------
# 执行器
# --------------------------------------------------------------------------

class Runner:
    def __init__(self):
        self.pw = None
        self.fetcher = None
        self.fetcher_key = None
        self.thread = None
        self.stopped = False

    # ---------- 浏览器 ----------
    def get_fetcher(self, headless, cookies):
        key = (bool(headless), str(cookies) if cookies else None)
        if self.fetcher and self.fetcher_key != key:
            self.close_fetcher()
        if not self.fetcher:
            if self.pw is None:
                try:
                    from playwright.sync_api import sync_playwright
                except ImportError as exc:
                    raise RuntimeError(
                        "缺少 playwright，先运行: python -m pip install playwright"
                    ) from exc
                self.pw = sync_playwright().start()
            self.fetcher = dy.Fetcher(self.pw, headless=headless,
                                      cookie_file=cookies, log=self.sink(None))
            self.fetcher_key = key
        return self.fetcher

    def close_fetcher(self):
        if self.fetcher:
            try:
                self.fetcher.close()
            except Exception:
                pass
        self.fetcher = None
        self.fetcher_key = None

    def shutdown(self):
        self.stopped = True
        for job in STORE.list():
            if job.status in ("running", "queued"):
                job.cancel_event.set()
        if self.thread:
            self.thread.join()
        else:
            self._release_browser()

    def _release_browser(self):
        self.close_fetcher()
        if self.pw:
            try:
                self.pw.stop()
            except Exception:
                pass
            self.pw = None

    # ---------- 日志 ----------
    def sink(self, job):
        def emit(text, level="info"):
            text = str(text)
            ts = now()
            if job is not None:
                job.logs.append({"text": text, "level": level, "t": ts})
                if len(job.logs) > 800:
                    del job.logs[:200]
                BUS.emit(job.id, "log", {"text": text, "level": level, "t": ts})
            print(text, flush=True)

        return emit

    def _progress(self, job, idx, done, total, label):
        job.progress = {"index": idx, "done": done, "total": total, "label": label}
        BUS.emit(job.id, "progress",
                 {"index": idx, "done": done, "total": total, "label": label})

    # ---------- 主循环 ----------
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stopped = False
        self.thread = threading.Thread(target=self._loop, name="dy-worker", daemon=True)
        self.thread.start()

    def _loop(self):
        # Playwright sync objects must be closed on the thread that created them.
        try:
            self._process_queue()
        finally:
            self._release_browser()

    def _process_queue(self):
        while not self.stopped:
            try:
                job = WORK_QUEUE.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if not self.stopped:
                    self.execute(job)
            except Exception as exc:
                job.status = "error"
                job.finished = now()
                BUS.emit(job.id, "log", {"text": f"任务异常: {exc}", "level": "error",
                                         "t": now()})
                BUS.emit(job.id, "status", {"status": "error"})
                traceback.print_exc()
            finally:
                WORK_QUEUE.task_done()
                del job

    def execute(self, job):
        job.status = "running"
        job.started = now()
        log = self.sink(job)
        total = len(job.items)
        BUS.emit(job.id, "status", {"status": "running"})

        opts = dy.normalize_options(job.options)
        out_dir = Path(opts.out)
        if not out_dir.is_absolute():
            out_dir = ROOT / out_dir
        out_dir = out_dir.resolve()
        if job.kind == "parse":
            log(f"[解析预览] {total} 条链接")
        else:
            out_dir.mkdir(parents=True, exist_ok=True)
            job.out_root = job.folder = str(out_dir)
            log(f"[任务] {total} 条链接，输出目录: {out_dir}")
        cached = job.details if job.kind == "download" and job.details else None
        if cached:
            job.details = {}  # 仅在下载执行期间保留源数据
        cookies = opts.cookies or None
        if cookies and not Path(cookies).exists():
            log(f"[cookie] 文件不存在，忽略: {cookies}")
            cookies = None

        fetcher = None

        def browser():
            nonlocal fetcher
            if fetcher is None:
                fetcher = self.get_fetcher(not opts.show, cookies)
                fetcher.preview_only = job.kind == "parse" or opts.cover_only
                fetcher.should_cancel = job.cancel_event.is_set
            return fetcher

        def previous(aid):
            try:
                return HISTORY_DB.lookup_aweme_ids([aid]).get(aid)
            except (sqlite3.Error, OSError) as exc:
                log(f"历史记录不可用: {exc}", "error")
                return None

        for idx, item in enumerate(job.items):
            if job.cancel_event.is_set():
                break
            BUS.emit(job.id, "item", {"index": idx, "state": "running"})
            job.item_states[idx] = "running"
            log(f"--- 第 {idx + 1}/{total} 条 ---")
            try:
                check = job.kind == "download" and not cached and opts.skip_existing
                aid = dy.extract_aweme_id(item) if check else None
                if not cached and not aid:
                    aid = browser().resolve_aweme_id(item)
                    if not aid:
                        raise ValueError("链接里找不到作品 id")
                    aid = str(aid)
                existing = previous(aid) if check else None
                if existing and existing["exists_on_disk"]:
                    res = dict(existing, skipped=True, count=0)
                elif job.kind == "parse":
                    detail = browser().get_detail(aid)
                    res = dy.extract_preview(detail, aid)
                    res["downloaded_before"] = previous(aid)
                    job.details[aid] = detail
                else:
                    downloader = dy.Downloader(
                        fetcher, out_dir, opts, log=log,
                        on_progress=lambda done, tot, label, i=idx: self._progress(
                            job, i, done, tot, label),
                        should_cancel=job.cancel_event.is_set,
                    )
                    if cached:
                        res = downloader.save(cached[item], item, job.indices)
                    else:
                        res = downloader.save(browser().get_detail(aid), aid)
                    if not res["count"]:
                        raise RuntimeError("未保存任何文件")
            except dy.Cancelled:
                job.item_states[idx] = "cancelled"
                BUS.emit(job.id, "item", {"index": idx, "state": "cancelled"})
                break
            except Exception as exc:
                msg = str(exc)
                job.errors.append({"source": item, "error": msg})
                job.item_states[idx] = "fail"
                job.item_errors[idx] = msg
                log(f"失败: {msg}", "error")
                BUS.emit(job.id, "item", {"index": idx, "state": "fail", "error": msg})
                # 浏览器挂了的话，下一条重新拉起
                if "Target page, context or browser has been closed" in msg or \
                   "Browser has been closed" in msg:
                    self.close_fetcher()
                    fetcher = None
                continue

            skipped = res.get("skipped", False)
            if skipped:
                log(f"已跳过已下载作品 {aid} · {res['folder']}")
            elif job.kind == "download":
                job.folder = res["folder"]
                res["rel_dir"] = Path(job.folder).relative_to(job.out_root).as_posix()
                try:
                    HISTORY_DB.record(res)
                    BUS.emit(job.id, "history_updated")
                except (sqlite3.Error, OSError) as exc:
                    log(f"文件已保存，写入历史记录失败: {exc}", "error")
                log(f"完成：{res['count']} 个文件")
            else:
                log("预览就绪")
            job.results.append(res)
            job.item_states[idx] = "skipped" if skipped else "ok"
            BUS.emit(job.id, "result", {"index": idx, "result": res})
            BUS.emit(job.id, "item", {"index": idx, "state": job.item_states[idx]})

        if job.cancel_event.is_set():
            job.status = "cancelled"
        elif job.errors and not job.results:
            job.status = "error"
        else:
            job.status = "done"
        job.finished = now()
        skipped_count = job.item_states.count("skipped")
        log(f"[任务] {job.status}，成功 {len(job.results) - skipped_count} 条，"
            f"跳过 {skipped_count} 条，失败 {len(job.errors)} 条")
        BUS.emit(job.id, "status", {"status": job.status})
        BUS.emit(job.id, "job_done", {"status": job.status})


RUNNER = Runner()


# --------------------------------------------------------------------------
# 环境信息
# --------------------------------------------------------------------------

def find_browser():
    candidates = [
        os.environ.get("PROGRAMFILES", "") + r"\Google\Chrome\Application\chrome.exe",
        os.environ.get("PROGRAMFILES(X86)", "") + r"\Google\Chrome\Application\chrome.exe",
        (os.environ.get("LOCALAPPDATA", "") + r"\Google\Chrome\Application\chrome.exe"),
        os.environ.get("PROGRAMFILES", "") + r"\Microsoft\Edge\Application\msedge.exe",
        os.environ.get("PROGRAMFILES(X86)", "") + r"\Microsoft\Edge\Application\msedge.exe",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    for name in ("chrome", "msedge", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def env_info():
    info = {
        "version": VERSION,
        "python": sys.version.split()[0],
        "os": sys.platform,
        "playwright": False,
        "ffmpeg": shutil.which("ffmpeg"),
        "browser": find_browser(),
        "out_dir": str(DEFAULT_OUT),
        "web_dir": str(WEB_DIR),
    }
    try:
        import importlib.metadata as md
        info["playwright"] = True
        info["playwright_version"] = md.version("playwright")
    except Exception:
        try:
            import playwright  # noqa: F401
            info["playwright"] = True
        except Exception:
            pass
    return info


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

def json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def safe_under(base: Path, rel: str) -> Path:
    rel = urllib.parse.unquote(rel or "").replace("\\", "/").lstrip("/")
    p = (base / rel).resolve()
    base_r = base.resolve()
    if p != base_r and base_r not in p.parents:
        raise PermissionError("路径越界")
    return p


def open_path(path: str, select: bool = False):
    path = os.path.normpath(path)
    if os.name == "nt":
        if select:
            subprocess.Popen(["explorer", "/select,", path])
        else:
            os.startfile(path)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


# 只允许抖音及其媒体 CDN，重定向也逐跳检查。
MEDIA_DOMAINS = ("douyin.com", "douyinvod.com", "douyinpic.com", "douyinstatic.com",
                 "byteimg.com", "bytecdn.cn", "bytedance.com", "ibytedtos.com",
                 "zjcdn.com", "amemv.com", "snssdk.com", "ixigua.com")


def media_url_allowed(url):
    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    host = parts.netloc.lower()
    return (parts.scheme in ("http", "https")
            and re.fullmatch(r"[a-z0-9.-]+", host)
            and any(host == domain or host.endswith("." + domain) for domain in MEDIA_DOMAINS))


class MediaRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not media_url_allowed(newurl):
            raise urllib.error.URLError("不允许的媒体跳转")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


MEDIA_OPENER = urllib.request.build_opener(MediaRedirect())


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "DouyinFetch/" + VERSION

    # ---------- 工具 ----------
    def log_message(self, fmt, *args):
        pass

    def _send(self, status, body, ctype="application/json; charset=utf-8",
              extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, val in (extra or {}).items():
            self.send_header(key, val)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _json(self, obj, status=200):
        self._send(status, json_bytes(obj))

    def _error(self, msg, status=400):
        self._json({"ok": False, "error": msg}, status)

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    # ---------- 路由 ----------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path == "/" or path == "/index.html":
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):])
            if path == "/api/proxy":
                return self._proxy(urllib.parse.parse_qs(parsed.query, keep_blank_values=True))
            if path == "/api/settings":
                return self._json({"ok": True, "settings": settings()})
            if path == "/api/history":
                try:
                    limit = min(500, max(0, int(qs.get("limit", ["100"])[0])))
                except ValueError:
                    return self._error("数量无效")
                items = HISTORY_DB.list_recent(limit, qs.get("q", [""])[0])
                return self._json({"ok": True, "items": items, "total": HISTORY_DB.count()})
            if path == "/api/env":
                return self._json({"ok": True, "env": env_info()})
            if path == "/api/jobs":
                jobs = [j.summary() for j in STORE.list()]
                jobs.sort(key=lambda x: x["created"], reverse=True)
                return self._json({"ok": True, "jobs": jobs})
            m = re.match(r"^/api/jobs/([0-9a-f]+)$", path)
            if m:
                job = STORE.get(m.group(1))
                if not job:
                    return self._error("任务不存在", 404)
                return self._json({"ok": True, "job": job.full()})
            m = re.match(r"^/api/jobs/([0-9a-f]+)/events$", path)
            if m:
                return self._events(m.group(1), qs)
            m = re.match(r"^/api/jobs/([0-9a-f]+)/file$", path)
            if m:
                return self._file(m.group(1), qs)
            if path == "/api/events":
                return self._events(None, qs)
            if path == "/api/ping":
                return self._json({"ok": True, "t": now(), "seq": BUS.seq})
            return self._error("没这个页面", 404)
        except BrokenPipeError:
            return
        except Exception as exc:
            traceback.print_exc()
            try:
                self._error(f"服务器错误: {exc}", 500)
            except Exception:
                pass

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._body()
        if not isinstance(body, dict):
            return self._error("请求内容无效")
        try:
            if path == "/api/settings" or path.startswith("/api/history/"):
                origin = self.headers.get("Origin")
                if origin and origin != "http://" + self.headers.get("Host", ""):
                    return self._error("请求来源无效", 403)
            if path == "/api/history/check":
                ids = body.get("aweme_ids", [])
                text = body.get("text", "")
                if not isinstance(ids, list) or not isinstance(text, str):
                    return self._error("作品参数无效")
                keys = {str(x) for x in ids if str(x).isdigit()}
                for item in dy.split_items(text):
                    aid = dy.extract_aweme_id(item)
                    if aid:
                        keys.add(aid)
                keys.update(dy.BARE_ID_RE.findall(text))
                return self._json({"ok": True, "matches": HISTORY_DB.lookup_aweme_ids(keys)})
            if path == "/api/history/clear":
                HISTORY_DB.clear()
                BUS.emit(None, "history_updated")
                return self._json({"ok": True})
            m = re.fullmatch(r"/api/history/([0-9]{1,18})/open", path)
            if m:
                row = HISTORY_DB.get(int(m.group(1)))
                if not row or not Path(row["folder"]).is_dir():
                    return self._error("记录或目录不存在", 404)
                open_path(row["folder"])
                return self._json({"ok": True})
            if path == "/api/settings":
                try:
                    values = settings(body.get("settings", body))
                except ValueError:
                    return self._error("设置值无效")
                except OSError:
                    return self._error("无法写入设置，请确认程序目录可写", 500)
                return self._json({"ok": True, "settings": values})
            if path in ("/api/jobs", "/api/parse"):
                return self._create_job(body, "parse" if path == "/api/parse" else "download")
            m = re.fullmatch(r"/api/jobs/([0-9a-f]+)/download", path)
            if m:
                return self._download(m.group(1), body)
            m = re.match(r"^/api/jobs/([0-9a-f]+)/cancel$", path)
            if m:
                return self._cancel(m.group(1))
            if path == "/api/open":
                return self._open(body)
            if path == "/api/clear":
                return self._clear()
            if path == "/api/reveal":
                return self._reveal(body)
            return self._error("没这个接口", 404)
        except BrokenPipeError:
            return
        except Exception as exc:
            traceback.print_exc()
            try:
                self._error(f"服务器错误: {exc}", 500)
            except Exception:
                pass

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        match = re.fullmatch(r"/api/history/([0-9]{1,18})", parsed.path)
        if match:
            if not HISTORY_DB.delete(int(match.group(1))):
                return self._error("记录不存在", 404)
            BUS.emit(None, "history_updated")
            return self._json({"ok": True})
        m = re.match(r"^/api/jobs/([0-9a-f]+)$", parsed.path)
        if not m:
            return self._error("没这个接口", 404)
        job = STORE.get(m.group(1))
        if not job:
            return self._error("任务不存在", 404)
        if job.status in ("queued", "running", "cancelling"):
            return self._error("任务还在跑，先取消")
        STORE.remove(job.id)
        return self._json({"ok": True})

    # ---------- 静态文件 ----------
    def _static(self, rel):
        try:
            p = safe_under(WEB_DIR, rel)
        except PermissionError:
            return self._error("路径越界", 403)
        if not p.is_file():
            return self._error("文件不存在", 404)
        ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        if p.suffix.lower() in (".html", ".css", ".js", ".svg", ".json"):
            ctype += "; charset=utf-8"
        data = p.read_bytes()
        self._send(200, data, ctype)

    # ---------- 任务接口 ----------
    def _proxy(self, qs):
        required = {"job_id", "aweme_id", "role", "index", "stream"}
        if set(qs) - {"download"} != required or any(
                len(v) != 1 for v in qs.values()):
            return self._error("预览参数无效")
        args = {k: v[0] for k, v in qs.items()}
        download = "download" in args
        if download and (args["download"] != "1" or args["role"] != "cover"):
            return self._error("封面下载参数无效")
        job = STORE.get(args["job_id"])
        aid = args["aweme_id"]
        if not job or job.kind != "parse" or aid not in job.details:
            return self._error("预览不存在", 404)
        if not re.fullmatch(r"[1-9][0-9]{0,5}", args["index"]):
            return self._error("序号无效")
        preview = dy.extract_preview(job.details[aid], aid)
        media = preview["media"]
        index = int(args["index"])
        if index > len(media):
            return self._error("序号越界")
        item = media[index - 1]
        key = args["role"], args["stream"]
        if key == ("cover", "image"):
            urls = [preview["cover_url"] if download else item["cover_url"]]
        elif key == ("media", "video"):
            urls = item["urls"] if item["kind"] == "video" else item["video_urls"]
        elif key == ("media", "image") and item["kind"] != "video":
            urls = item["urls"]
        else:
            return self._error("媒体类型无效")

        headers = dy.HEADERS.copy()
        if "Range" in self.headers:
            headers["Range"] = self.headers["Range"]
        candidates = [url for url in urls if media_url_allowed(url)]
        if not candidates:
            return self._error("无可用媒体", 404)
        for url in candidates:
            try:
                response = MEDIA_OPENER.open(urllib.request.Request(url, headers=headers), timeout=20)
            except urllib.error.HTTPError as exc:
                exc.close()
                if exc.code == 416:
                    return self._send(416, b"", extra={"Content-Range": exc.headers.get("Content-Range", "bytes */*")})
                continue
            except OSError:
                continue
            with response:
                if response.status not in (200, 206):
                    continue
                mime = response.headers.get("Content-Type", "").split(";")[0].lower()
                if mime not in ("image/jpeg", "image/webp", "image/png", "image/gif",
                                "image/avif", "video/mp4", "video/webm"):
                    mime = "video/mp4" if args["stream"] == "video" else "application/octet-stream"
                self.send_response(response.status)
                self.send_header("Content-Type", mime)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                if download:
                    ext = dy.IMG_EXT.get(mime, ".avif" if mime == "image/avif" else ".jpg")
                    self._attachment(Path(preview["cover_filename"]).with_suffix(ext).name)
                for name in ("Content-Length", "Content-Range", "Accept-Ranges"):
                    if name in response.headers:
                        self.send_header(name, response.headers[name])
                self.send_header("Connection", "close")
                self.close_connection = True
                self.end_headers()
                try:
                    shutil.copyfileobj(response, self.wfile, 65536)
                except OSError:
                    pass  # 浏览器关闭预览或切换播放位置
                return
        return self._error("媒体请求失败，请重新解析", 502)

    def _download(self, job_id, body):
        source = STORE.get(job_id)
        if not source or source.kind != "parse":
            return self._error("解析任务不存在", 404)
        ids = [str(body["aweme_id"])] if "aweme_id" in body else list(source.details)
        if not ids or any(aid not in source.details for aid in ids):
            return self._error("未找到已解析作品", 404)
        cover_only = body.get("cover_only", False)
        if not isinstance(cover_only, bool):
            return self._error("cover_only 必须为布尔值")
        indices = None if cover_only else body.get("indices")
        if indices is not None:
            limit = min(len(source.details[aid].get("images") or []) or 1 for aid in ids)
            if not isinstance(indices, list) or not indices or any(
                    type(i) is not int or not 1 <= i <= limit for i in indices):
                return self._error("请选择有效的序号")
        options = body.get("options", {})
        if not isinstance(options, dict):
            return self._error("下载选项无效")
        if "out" in options and not options["out"]:
            options["out"] = str(DEFAULT_OUT)
        if "cover_only" in body:
            options["cover_only"] = cover_only
        job = Job(ids, {**source.options, **options})
        job.details = {aid: source.details[aid] for aid in ids}
        job.indices = indices
        return self._enqueue(job)

    def _create_job(self, body, kind="download"):
        text = str(body.get("text") or "")
        items = dy.split_items(text)
        if not items:
            return self._error("没识别到链接或作品 id")
        opts = body.get("options") or {}
        if not isinstance(opts, dict):
            return self._error("选项无效")
        out = str(opts.get("out") or opts.get("out_dir") or "").strip()
        opts["out"] = out or str(DEFAULT_OUT)
        opts.pop("out_dir", None)
        cookie = str(opts.get("cookies") or "").strip()
        opts["cookies"] = cookie or None

        return self._enqueue(Job(items, opts, kind))

    def _enqueue(self, job):
        STORE.add(job)
        summary = job.summary()
        BUS.emit(job.id, "job_created", {"job_summary": summary})
        WORK_QUEUE.put(job)
        return self._json({"ok": True, "job": summary})

    def _cancel(self, job_id):
        job = STORE.get(job_id)
        if not job:
            return self._error("任务不存在", 404)
        job.cancel_event.set()
        if job.status in ("queued", "running"):
            job.status = "cancelling"
            BUS.emit(job.id, "status", {"status": "cancelling"})
        return self._json({"ok": True})

    def _clear(self):
        for job in STORE.list():
            if job.status not in ("queued", "running", "cancelling"):
                STORE.remove(job.id)
        return self._json({"ok": True})

    def _open(self, body):
        job_id = body.get("job_id")
        if job_id:
            job = STORE.get(job_id)
            if not job:
                return self._error("任务不存在", 404)
            target = job.folder or job.out_root or str(DEFAULT_OUT)
        else:
            target = str(ROOT / (settings().get("out") or DEFAULT_OUT))
        Path(target).mkdir(parents=True, exist_ok=True)
        open_path(target)
        return self._json({"ok": True, "path": target})

    def _reveal(self, body):
        job = STORE.get(body.get("job_id") or "")
        if not job or not job.out_root:
            return self._error("任务不存在", 404)
        try:
            p = safe_under(Path(job.out_root), body.get("p") or "")
        except PermissionError:
            return self._error("路径越界", 403)
        if not p.exists():
            return self._error("文件不存在", 404)
        open_path(str(p), select=True)
        return self._json({"ok": True})

    # ---------- 媒体文件 ----------
    def _file(self, job_id, qs):
        job = STORE.get(job_id)
        if not job or not job.out_root:
            return self._error("任务不存在", 404)
        rel = (qs.get("p") or [""])[0]
        try:
            p = safe_under(Path(job.out_root), rel)
        except PermissionError:
            return self._error("路径越界", 403)
        if not p.is_file():
            return self._error("文件不存在", 404)
        self._serve_file(p, download=(qs.get("download") or ["0"])[0] == "1")

    def _attachment(self, filename):
        name = urllib.parse.quote(filename, safe="")
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{name}")

    def _serve_file(self, path: Path, download=False):
        size = path.stat().st_size
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        start, end = 0, size - 1
        status = 200
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = int(m.group(2))
                if m.group(1) and not m.group(2):
                    end = size - 1
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206

        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            self._attachment(f"{path.parent.name}_cover.jpg" if path.name == "_cover.jpg" else path.name)
        self.end_headers()

        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(1 << 16, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                remaining -= len(chunk)
        self.close_connection = True

    # ---------- SSE ----------
    def _events(self, job_id, qs):
        try:
            since = int((qs.get("since") or ["0"])[0])
        except ValueError:
            since = 0

        # 客户端重连时可能带 Last-Event-ID
        try:
            last = int(self.headers.get("Last-Event-ID") or 0)
            since = max(since, last)
        except ValueError:
            pass

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while not getattr(self.server, "closing", False):
                events = BUS.wait(since, timeout=15.0)
                if events:
                    for ev in events:
                        since = ev["seq"]
                        if job_id and ev["job"] != job_id:
                            continue
                        payload = json.dumps(ev, ensure_ascii=False)
                        self.wfile.write(
                            f"id: {ev['seq']}\ndata: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                else:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            self.close_connection = True


# --------------------------------------------------------------------------
# 启动
# --------------------------------------------------------------------------

class EmbeddedServer(ThreadingHTTPServer):
    closing = False

    def shutdown(self):
        self.closing = True
        with BUS.cv:
            BUS.cv.notify_all()
        super().shutdown()
        self.thread.join()


def start_embedded_server(host="127.0.0.1", port=0):
    if host != "127.0.0.1":
        raise ValueError("Desktop server requires IPv4 loopback")
    server = EmbeddedServer((host, port), Handler)
    server.thread = threading.Thread(target=server.serve_forever, args=(0.1,),
                                     name="dy-http", daemon=True)
    server.thread.start()
    return server, f"http://{host}:{server.server_port}"


def pick_port(host, start, tries=20):
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, port))
            except OSError:
                continue
            return port
    raise SystemExit(f"端口 {start}-{start + tries - 1} 都被占用了")


def main():
    ap = argparse.ArgumentParser(description="Douyin-Fetch 本地服务")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8848)
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = ap.parse_args()

    WEB_DIR.mkdir(parents=True, exist_ok=True)

    port = pick_port(args.host, args.port)
    server = ThreadingHTTPServer((args.host, port), Handler)
    server.daemon_threads = True

    RUNNER.start()
    url = f"http://{args.host}:{port}"
    print("=" * 52)
    print("  Douyin-Fetch 本地服务已启动")
    print(f"  地址: {url}")
    print("  关掉这个窗口 / Ctrl+C 即可停止")
    print("=" * 52, flush=True)

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，正在关闭…")
    finally:
        RUNNER.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
