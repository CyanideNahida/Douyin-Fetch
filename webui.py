#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抖音下载器 WebUI —— 本地网页界面，零额外依赖（只用 Python 标准库）。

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
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "webui"
DEFAULT_OUT = ROOT / "douyin_dl"
VERSION = "2.0"

sys.path.insert(0, str(ROOT))
import dy_downloader as dy  # noqa: E402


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
        self.thread = threading.Thread(target=self._loop, name="dy-worker", daemon=True)
        self.thread.start()

    def _loop(self):
        while not self.stopped:
            try:
                job = WORK_QUEUE.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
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
        out_dir.mkdir(parents=True, exist_ok=True)
        job.out_root = str(out_dir)
        job.folder = str(out_dir)

        log(f"[任务] {total} 条链接，输出目录: {out_dir}")
        cookies = opts.cookies or None
        if cookies and not Path(cookies).exists():
            log(f"[cookie] 文件不存在，忽略: {cookies}")
            cookies = None

        try:
            fetcher = self.get_fetcher(opts.show, cookies)
        except Exception as exc:
            job.status = "error"
            job.finished = now()
            job.errors.append({"source": "-", "error": str(exc)})
            log(f"启动浏览器失败: {exc}", "error")
            BUS.emit(job.id, "status", {"status": "error"})
            return

        for idx, item in enumerate(job.items):
            if job.cancel_event.is_set():
                break
            BUS.emit(job.id, "item", {"index": idx, "state": "running"})
            job.item_states[idx] = "running"
            log(f"--- 第 {idx + 1}/{total} 条 ---")
            downloader = dy.Downloader(
                fetcher, out_dir, opts, log=log,
                on_progress=lambda done, tot, label, i=idx: self._progress(
                    job, i, done, tot, label),
                should_cancel=job.cancel_event.is_set,
            )
            try:
                res = downloader.handle(item)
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
                    try:
                        fetcher = self.get_fetcher(opts.show, cookies)
                    except Exception:
                        job.status = "error"
                        break
                continue

            try:
                res["rel_dir"] = os.path.relpath(res["folder"], job.out_root).replace("\\", "/")
            except Exception:
                res["rel_dir"] = ""
            job.results.append(res)
            job.folder = res["folder"]
            job.item_states[idx] = "ok"
            BUS.emit(job.id, "result", {"index": idx, "result": res})
            BUS.emit(job.id, "item", {"index": idx, "state": "ok"})
            log(f"完成：{res['count']} 个文件")

        if job.cancel_event.is_set():
            job.status = "cancelled"
        elif job.errors and not job.results:
            job.status = "error"
        else:
            job.status = "done"
        job.finished = now()
        log(f"[任务] {job.status}，成功 {len(job.results)} 条，失败 {len(job.errors)} 条")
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


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "DouyinDownloader/" + VERSION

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
        try:
            if path == "/api/jobs":
                return self._create_job(body)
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
    def _create_job(self, body):
        text = str(body.get("text") or "")
        items = dy.split_items(text)
        if not items:
            return self._error("没识别到链接或作品 id")
        opts = body.get("options") or {}
        out = str(opts.get("out") or opts.get("out_dir") or "").strip()
        opts["out"] = out or str(DEFAULT_OUT)
        opts.pop("out_dir", None)
        cookie = str(opts.get("cookies") or "").strip()
        opts["cookies"] = cookie or None

        job = Job(items, opts)
        STORE.add(job)
        WORK_QUEUE.put(job)
        BUS.emit(job.id, "job_created", {"job_summary": job.summary()})
        return self._json({"ok": True, "job": job.summary()})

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
            target = str(DEFAULT_OUT)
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
            name = urllib.parse.quote(path.name)
            self.send_header("Content-Disposition",
                             f"attachment; filename*=UTF-8''{name}")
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
            while True:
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
    ap = argparse.ArgumentParser(description="抖音下载器 WebUI")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8848)
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = ap.parse_args()

    WEB_DIR.mkdir(parents=True, exist_ok=True)
    DEFAULT_OUT.mkdir(parents=True, exist_ok=True)

    port = pick_port(args.host, args.port)
    server = ThreadingHTTPServer((args.host, port), Handler)
    server.daemon_threads = True

    RUNNER.start()
    url = f"http://{args.host}:{port}"
    print("=" * 52)
    print("  抖音下载器 WebUI 已启动")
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
