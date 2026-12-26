#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Douyin-Fetch —— 给链接直出：视频 / 音频 / 图片 / 动图 GIF / 高清封面

图形界面（推荐）:
    python webui.py                 # 打开 http://127.0.0.1:8848

命令行:
    python dy_downloader.py <链接> [更多链接...]      # 直接下
    python dy_downloader.py                          # 交互模式，粘链接回车，q 退出
    python dy_downloader.py <链接> --audio --width 480 --fps 15

常用选项:
    -o, --out DIR      输出根目录（默认 ./douyin_dl）
    --cover            同时保存作品封面
    --cover-only       只保存作品封面
    --audio            视频作品额外抽一条 mp3
    --no-gif           动图只留 mp4，不转 gif
    --width N          gif 宽度，默认 400
    --fps N            gif 帧率，默认 12
    --keep-mp4         转 gif 后保留 mp4（默认）
    --drop-mp4         转 gif 后删掉 mp4
    --cookies FILE     Netscape cookies.txt（下登录可见内容时用）
    --show             弹出浏览器窗口（卡在验证时可用来手动过一下）

依赖: playwright（优先复用系统 Chrome）、ffmpeg（转 GIF / MP3）
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

HEADERS = {
    "User-Agent": UA,
    "Referer": "https://www.douyin.com/",
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# 链接里常见的 id 位置
ID_RE = re.compile(r"/(?:video|note|slides|share/video|share/note)/(\d{15,21})")
BARE_ID_RE = re.compile(r"(?<!\d)(\d{19})(?!\d)")
URL_RE = re.compile(r"https?://[^\s<>\"'，。！？、；：）】」》]+")
SHORT_RE = re.compile(r"https?://v\.douyin\.com/[A-Za-z0-9_\-]+")

TRAILING = ".,;:!?'\"`，。；：！？、）】」》>"
IMG_EXT = {
    "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png",
    "image/webp": ".webp", "image/heic": ".heic", "image/gif": ".gif",
}


class Cancelled(Exception):
    """用户主动取消。"""


def log(msg=""):
    print(msg, flush=True)


def human(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def safe_name(text, limit=36):
    """文件名消毒：只留中文/字母/数字，去掉 emoji、话题标签和非法字符。"""
    text = re.sub(r"#\S+", "", text or "")                       # 话题标签太占地方
    text = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9 \-_.]", "", text)   # 顺手清掉 emoji
    text = re.sub(r"\s+", " ", text).strip(" .")
    return text[:limit].strip() or "douyin"


# --------------------------------------------------------------------------
# 链接解析
# --------------------------------------------------------------------------

def clean_url(url):
    url = (url or "").strip().strip("<>\"'")
    return url.rstrip(TRAILING)


def extract_urls(text):
    """从分享文案 / 多行文本里抠出所有 http(s) 链接。"""
    if not text:
        return []
    out, seen = [], set()
    for raw in URL_RE.findall(text.replace("\u3000", " ")):
        u = clean_url(raw)
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _id_from_url(url):
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return None
    qs = urllib.parse.parse_qs(parsed.query)
    for key in ("modal_id", "aweme_id", "item_id", "vid"):
        val = (qs.get(key) or [""])[0]
        if val.isdigit() and 15 <= len(val) <= 21:
            return val
    m = ID_RE.search(parsed.path)
    if m:
        return m.group(1)
    m = BARE_ID_RE.search(parsed.path)
    return m.group(1) if m else None


def resolve_short_url(url, timeout=12, tries=2):
    """v.douyin.com 短链跟随 302，拿到带 id 的完整地址。"""
    if not SHORT_RE.match(url or ""):
        return url
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Referer": "https://www.douyin.com/",
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                final = r.geturl()
            if final and final != url:
                return clean_url(final)
        except Exception:
            if attempt + 1 < tries:
                time.sleep(0.6)
    return url


def extract_aweme_id(text):
    """不联网的尽力解析（短链只能交给 Fetcher 在浏览器里解）。"""
    for u in extract_urls(text) or []:
        aid = _id_from_url(u)
        if aid:
            return aid
    m = BARE_ID_RE.search(text or "")
    return m.group(1) if m else None


def split_items(text):
    """把一大段粘贴内容拆成待处理条目：一行里的分享文案算一条。"""
    items = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        urls = extract_urls(line)
        if urls:
            items.extend(urls)
        elif re.fullmatch(r"\d{15,21}", line):
            items.append(line)
        elif re.search(r"[A-Za-z0-9]", line):
            items.append(line)          # 可能是别的形态的链接，留给解析层报错
    # 去重但保持顺序
    out, seen = [], set()
    for it in items:
        if it not in seen:
            seen.add(it)
            out.append(it)
    return out


# --------------------------------------------------------------------------
# 浏览器抓详情
# --------------------------------------------------------------------------

def _launch_args():
    return [
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
        "--mute-audio",
    ]


class Fetcher:
    """常驻一个浏览器上下文，反复抓作品详情。"""

    def __init__(self, playwright, headless=True, cookie_file=None, log=log):
        self.playwright = playwright
        self.headless = headless
        self.preview_only = False
        self.should_cancel = None
        self.log = log
        self.browser = None
        self.ctx = None
        self.start(cookie_file)

    def start(self, cookie_file=None):
        try:
            self.browser = self.playwright.chromium.launch(
                channel="chrome", headless=self.headless, args=_launch_args())
        except Exception as exc:
            self.log(f"[浏览器] 系统 Chrome 启动失败，改用 Playwright 自带内核（{type(exc).__name__}）")
            try:
                self.browser = self.playwright.chromium.launch(
                    headless=self.headless, args=_launch_args())
            except Exception as exc2:
                raise RuntimeError(
                    "启动浏览器失败，缺少 Playwright 内核？先运行: "
                    "python -m playwright install chromium"
                    f"（{exc2}）") from exc2

        self.ctx = self.browser.new_context(
            locale="zh-CN",
            viewport={"width": 1400, "height": 900},
            user_agent=UA,
        )
        self.ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
        )
        if cookie_file:
            try:
                n = self._load_cookies(cookie_file)
                self.log(f"[cookie] 已注入 {n} 条")
            except Exception as exc:
                self.log(f"[cookie] 读取失败，忽略: {exc}")

    def _load_cookies(self, path):
        cookies = []
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("#") or not line.strip():
                    continue
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 7:
                    continue
                domain, _flag, cpath, secure, expiry, name, value = parts[:7]
                cookies.append({
                    "name": name, "value": value, "domain": domain, "path": cpath,
                    "secure": secure.upper() == "TRUE",
                    "expires": float(expiry) if expiry.isdigit() else -1,
                })
        if cookies:
            self.ctx.add_cookies(cookies)
        return len(cookies)

    def close(self):
        try:
            self.browser.close()
        except Exception:
            pass
        self.browser = None
        self.ctx = None

    # ---------------- 解析 id ----------------

    def resolve_aweme_id(self, text):
        """分享文案 / 短链 / 长链 / 纯 id 都能吃，必要时开浏览器解短链。"""
        text = (text or "").strip()
        for raw in extract_urls(text) or []:
            u = clean_url(raw)
            if SHORT_RE.match(u):
                aid = _id_from_url(resolve_short_url(u))
                if aid:
                    return aid
                self.log("[短链] 直接解析失败，用浏览器打开确认跳转…")
                aid = self._id_from_browser(u)
                if aid:
                    return aid
                continue
            aid = _id_from_url(u)
            if aid:
                return aid
        m = BARE_ID_RE.search(text)
        if m:
            return m.group(1)
        return None

    def _new_page(self):
        page = self.ctx.new_page()
        if self.preview_only:
            def filter_media(route):
                if route.request.resource_type in ("image", "media"):
                    route.abort()
                else:
                    route.continue_()
            page.route("**/*", filter_media)
        return page

    def _id_from_browser(self, url):
        page = self._new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(1200)
            final = page.url
        finally:
            try:
                page.close()
            except Exception:
                pass
        return _id_from_url(final or "")

    # ---------------- 作品详情 ----------------

    def get_detail(self, aweme_id, tries=2):
        """打开作品页，截它自己发的 aweme/detail 响应。"""
        target = f"https://www.douyin.com/video/{aweme_id}"
        last_err = None
        diag = ""

        for attempt in range(1, tries + 1):
            self._check_cancel()
            page = self._new_page()
            box = {}

            def on_response(resp):
                if "aweme/v1/web/aweme/detail/" not in resp.url or "detail" in box:
                    return
                try:
                    data = json.loads(resp.text())
                except Exception:
                    return
                detail = data.get("aweme_detail")
                if detail:
                    box["detail"] = detail

            page.on("response", on_response)
            try:
                self.log(f"[抓取] 打开作品页 {aweme_id}（第 {attempt} 次）…")
                page.goto(target, wait_until="domcontentloaded", timeout=45000)
                self._wait_detail(page, box, 16)
                if "detail" not in box:
                    self.log("[抓取] 还没等到作品数据，刷新一次…")
                    page.reload(wait_until="domcontentloaded", timeout=45000)
                    self._wait_detail(page, box, 10)
            except Cancelled:
                raise
            except Exception as exc:
                last_err = exc
            finally:
                if "detail" not in box:
                    diag = self._diagnose(page)
                try:
                    page.close()
                except Exception:
                    pass

            self._check_cancel()
            if "detail" in box:
                return box["detail"]

        hint = " 可能作品已删/私密，或触发风控"
        if self.headless:
            hint += "；试试勾选「显示浏览器窗口」后手动过验证"
        else:
            hint += "；可在弹出的浏览器窗口里手动过验证后重试"
        extra = f" 页面提示：{diag}" if diag else ""
        raise RuntimeError(
            f"没拿到作品数据（id={aweme_id}）。{hint}。"
            + (f" 最后错误: {last_err}" if last_err else "")
            + extra
        )

    def _check_cancel(self):
        if self.should_cancel and self.should_cancel():
            raise Cancelled("已取消")

    def _wait_detail(self, page, box, seconds):
        deadline = time.time() + seconds
        while time.time() < deadline and "detail" not in box:
            self._check_cancel()
            page.wait_for_timeout(250)

    @staticmethod
    def _diagnose(page):
        try:
            text = (page.inner_text("body") or "").replace("\n", " ")
        except Exception:
            return ""
        for kw in ("验证", "安全验证", "滑块", "登录后查看", "作品不存在", "已删除", "私密"):
            if kw in text:
                return kw
        return text[:60].strip()


# --------------------------------------------------------------------------
# 下载
# --------------------------------------------------------------------------

def http_download(url, path, timeout=120, log=log, progress=None,
                  should_cancel=None, label=""):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r, open(path, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        ctype = r.headers.get("Content-Type", "")
        read = 0
        last_tick = 0
        while True:
            if should_cancel and should_cancel():
                raise Cancelled("已取消")
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            read += len(chunk)
            if progress and read - last_tick >= (1 << 20):
                last_tick = read
                progress(read, total, label)
        if progress:
            progress(read, total, label)
    size = os.path.getsize(path)
    if size < 1024:
        Path(path).unlink(missing_ok=True)
        raise RuntimeError(f"文件过小 ({size}B)，可能被拦: {url[:80]}")
    return size, ctype


def pick_url(url_list):
    return url_list[0] if url_list else None


def download_first(urls, path, log=log, progress=None, should_cancel=None, label=""):
    """按顺序试 url_list 里的多个 CDN，第一个成功即返回。"""
    last = None
    for idx, u in enumerate(urls, 1):
        try:
            if idx > 1:
                log(f"  换个 CDN 重试（{idx}/{len(urls)}）…")
            return http_download(u, path, log=log, progress=progress,
                                 should_cancel=should_cancel, label=label)
        except Cancelled:
            raise
        except Exception as exc:
            last = exc
            Path(path).unlink(missing_ok=True)
    raise RuntimeError(f"所有地址都失败: {last}")


def best_video_urls(video):
    """优先最高码率的 bit_rate，退回 play_addr。"""
    rates = video.get("bit_rate") or []
    if rates:
        for item in sorted(rates, key=lambda x: x.get("bit_rate", 0), reverse=True):
            urls = (item.get("play_addr") or {}).get("url_list") or []
            if urls:
                return urls
    return (video.get("play_addr") or {}).get("url_list") or []


def build_work_stem(author, title, aweme_id):
    return f"{safe_name(author, 20)}_{safe_name(title, 36)}_{str(aweme_id)[-6:]}"


def unique_path(path: Path) -> Path:
    candidate = path
    n = 2
    while candidate.exists() or candidate.is_symlink():
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        n += 1
    return candidate


def extract_preview(detail, aweme_id):
    author = (detail.get("author") or {}).get("nickname") or "douyin"
    desc = detail.get("desc") or ""
    title = safe_name(desc or f"作品{aweme_id}")
    stem = build_work_stem(author, title, aweme_id)
    video = detail.get("video") or {}
    images = detail.get("images") or []
    cover = None
    for obj in (video.get("origin_cover"), video.get("cover"), detail.get("cover")):
        if isinstance(obj, dict) and obj.get("url_list"):
            cover = pick_url(obj["url_list"])
            break

    media = []
    for idx, image in enumerate(images, 1):
        urls = image.get("url_list") or []
        play = best_video_urls(image.get("video") or {})
        thumbs = image.get("thumb_url_list") or image.get("thumbnail") or []
        if isinstance(thumbs, dict):
            thumbs = thumbs.get("url_list") or []
        thumb = pick_url(thumbs if isinstance(thumbs, list) else []) or pick_url(urls)
        if idx == 1 and not cover:
            cover = pick_url(urls) or thumb
        media.append(dict(index=idx, kind="live" if play else "image",
                          urls=urls, video_urls=play, cover_url=thumb,
                          filename=f"{stem}_{idx:02d}.{'gif' if play else 'jpg'}"))
    if not images:
        media.append(dict(index=1, kind="video", urls=best_video_urls(video),
                          cover_url=cover, filename=f"{stem}.mp4"))
    return dict(aweme_id=str(aweme_id), author=author, desc=desc, title=title,
                work_stem=stem, cover_filename=f"{stem}_cover.jpg",
                type="album" if images else "video", cover_url=cover,
                duration_ms=video.get("duration") or detail.get("duration"),
                statistics=detail.get("statistics") or {}, media=media)


def ffmpeg_exe():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    # 有些机器只在 Playwright 的目录里带了 ffmpeg
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    if local.is_dir():
        for p in local.glob("ffmpeg-*/ffmpeg.exe"):
            return str(p)
    raise RuntimeError("找不到 ffmpeg，转码功能不可用（转 GIF / 抽 MP3）")


def run_ffmpeg(args, should_cancel=None, log=log):
    exe = ffmpeg_exe()
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" and getattr(sys, "frozen", False) else 0
    proc = subprocess.Popen([exe, "-y", "-v", "error"] + args,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=flags)
    while proc.poll() is None:
        if should_cancel and should_cancel():
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
                proc.wait()
            raise Cancelled("已取消")
        time.sleep(0.2)
    if proc.returncode != 0:
        err = (proc.stderr.read() if proc.stderr else b"").decode("utf-8", "ignore")
        raise RuntimeError(f"ffmpeg 失败: {err.strip()[:300]}")
    return True


def to_gif(src, dst, width, fps, should_cancel=None):
    vf = (f"fps={fps},scale={width}:-1:flags=lanczos,split[a][b];"
          f"[a]palettegen=max_colors=200:stats_mode=diff[p];"
          f"[b][p]paletteuse=dither=bayer:bayer_scale=3:diff_mode=rectangle")
    run_ffmpeg(["-i", src, "-vf", vf, dst], should_cancel=should_cancel)


def to_mp3(src, dst, should_cancel=None):
    run_ffmpeg(["-i", src, "-vn", "-c:a", "libmp3lame", "-q:a", "2", dst],
               should_cancel=should_cancel)


def image_is_webp(path):
    """看魔数，别信扩展名——抖音图床经常返回 image/webp。"""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    except OSError:
        return False


def webp_to_jpg(src, dst, should_cancel=None):
    """转成普通 JPG，谁都能打开。"""
    run_ffmpeg(["-i", str(src), "-frames:v", "1", "-c:v", "mjpeg",
                "-q:v", "2", "-map_metadata", "-1", str(dst)],
               should_cancel=should_cancel)


def normalize_options(opts=None):
    """把 dict / Namespace / None 统一成带默认值的 Namespace。"""
    defaults = dict(skip_existing=False, audio=False, gif=True, width=400, fps=12, keep_mp4=True,
                    cover=False, cover_only=False, show=False, cookies=None, out="douyin_dl")
    if opts is None:
        data = {}
    elif isinstance(opts, dict):
        data = dict(opts)
    else:
        data = {k: v for k, v in vars(opts).items()}

    name = SimpleNamespace(**defaults)
    for key, val in data.items():
        if val is not None:
            setattr(name, key, val)

    if "no_gif" in data:                      # argparse 别名
        name.gif = not bool(data["no_gif"])
    if getattr(name, "drop_mp4", None) is True:
        name.keep_mp4 = False
    name.width = max(80, min(int(name.width or 400), 1600))
    name.fps = max(5, min(int(name.fps or 12), 30))
    return name


class Downloader:
    def __init__(self, fetcher, out_root, args, log=log,
                 on_progress=None, should_cancel=None):
        self.fetcher = fetcher
        self.out_root = Path(out_root)
        self.args = normalize_options(args)
        self.log = log
        self.on_progress = on_progress
        self.should_cancel = should_cancel

    def handle(self, text):
        aweme_id = self.fetcher.resolve_aweme_id(text)
        if not aweme_id:
            raise RuntimeError(f"链接里找不到作品 id: {text[:120]}")
        self.log(f"[解析] 作品 {aweme_id}")
        detail = self.fetcher.get_detail(aweme_id)
        return self.save(detail, aweme_id)

    # ---------------- 保存 ----------------

    def save(self, detail, aweme_id, selected_indices=None, cover_only=False):
        preview = extract_preview(detail, aweme_id)
        cover_only = cover_only or self.args.cover_only
        if cover_only and not preview["cover_url"]:
            raise ValueError("该作品没有可用的封面地址")
        selected = None if cover_only or selected_indices is None else set(selected_indices)
        if preview["type"] == "album" and selected is not None and not any(
                m["index"] in selected for m in preview["media"]):
            raise ValueError("未选择有效的图片")
        folder = self._avoid_collision(self.out_root / preview["work_stem"], aweme_id)
        folder.mkdir(parents=True, exist_ok=True)
        existing = set(folder.iterdir())
        public = cover_only or self.args.cover
        cover = None
        if public or selected is None or preview["type"] == "video":
            try:
                url = preview["cover_url"]
                if not public:
                    thumbnail = (detail.get("video") or {}).get("cover")
                    if isinstance(thumbnail, dict):
                        url = pick_url(thumbnail.get("url_list")) or url
                cover = self._save_cover(url, folder, public)
            except Cancelled:
                raise
            except Exception as exc:
                if cover_only:
                    raise RuntimeError(f"保存封面失败: {exc}") from exc
                self.log(f"跳过封面: {exc}")
        elif (folder / "_cover.jpg").is_file():
            cover = "_cover.jpg"

        saved = int(public and bool(cover))
        if not cover_only:
            if preview["type"] == "album":
                saved += self._save_album(preview["media"], folder, selected)
            else:
                saved += self._save_video(detail, folder, folder.name)

        if saved:
            self._write_meta(folder, detail, aweme_id)

        del preview["media"], preview["cover_url"]
        return dict(preview, cover_only=cover_only, work_stem=folder.name, folder=str(folder), count=saved,
                    cover=cover, cover_filename=cover if public else f"{folder.name}_cover.jpg",
                    files=self._collect_files(folder, existing))

    def _avoid_collision(self, folder, aweme_id):
        full = folder.with_name(f"{folder.name.rsplit('_', 1)[0]}_{aweme_id}")
        for candidate in (folder, full):
            if candidate.is_symlink():
                continue
            if not candidate.exists():
                return candidate
            meta = candidate / "_meta.json"
            if not meta.exists() and candidate.is_dir():
                return candidate
            try:
                prev = json.loads(meta.read_text(encoding="utf-8")).get("aweme_id")
                if str(prev) == str(aweme_id):
                    return candidate
            except (OSError, ValueError, AttributeError):
                pass
        return unique_path(full)

    def _collect_files(self, folder, existing=()):
        files = []
        for p in sorted(folder.iterdir()):
            if p in existing or not p.is_file() or p.name.startswith(".") or p.suffix == ".part":
                continue
            if p.name in ("_meta.json", "_cover.jpg"):
                continue
            ext = p.suffix.lower()
            if ext == ".mp4":
                kind = "video"
            elif ext == ".gif":
                kind = "gif"
            elif ext == ".mp3":
                kind = "audio"
            else:
                kind = "image"
            files.append({"name": p.name, "size": p.stat().st_size,
                          "kind": kind, "ext": ext})
        return files

    def _progress(self, label):
        if not self.on_progress:
            return None

        def cb(done, total, _label):
            self.on_progress(done, total, label or _label)
        return cb

    def _save_cover(self, url, folder, public):
        dst = unique_path(folder / f"{folder.name}_cover.jpg") if public else folder / "_cover.jpg"
        if not public and dst.is_file():
            return dst.name
        if not url:
            if public:
                raise ValueError("该作品没有可用的封面地址")
            return None
        tmp = unique_path(folder / "_cover.part")
        try:
            _, mime = http_download(url, tmp, timeout=30, log=lambda *_: None,
                                    should_cancel=self.should_cancel)
            mime = mime.partition(";")[0].strip().lower()
            if image_is_webp(tmp) or (mime.startswith("image/") and mime not in ("image/jpeg", "image/jpg")):
                try:
                    webp_to_jpg(tmp, dst, should_cancel=self.should_cancel)
                except Cancelled:
                    raise
                except Exception:
                    if public:
                        raise
                    tmp.replace(dst)  # 内部缩略图允许浏览器直接解码原格式
            else:
                tmp.replace(dst)
            return dst.name
        except Exception:
            dst.unlink(missing_ok=True)
            raise
        finally:
            tmp.unlink(missing_ok=True)

    # ---------------- 图文 / 动图 ----------------
    def _save_album(self, images, folder, selected):
        self.log(f"[图文] {len(images)} 张 -> {folder.name}")
        saved = 0
        for im in images:
            idx = im["index"]
            if selected is not None and idx not in selected:
                continue
            if self.should_cancel and self.should_cancel():
                raise Cancelled("已取消")
            stem = f"{folder.name}_{idx:02d}"
            play_urls = im["video_urls"]

            if play_urls:                       # 动图 / live photo
                mp4 = unique_path(folder / f"{stem}.mp4")
                try:
                    size, _ = download_first(play_urls, mp4, log=self.log,
                                             progress=self._progress(f"{stem}.mp4"),
                                             should_cancel=self.should_cancel)
                    line = f"  {stem} 动图 mp4  {human(size)}"
                    if self.args.gif:
                        gif = unique_path(folder / f"{stem}.gif")
                        try:
                            to_gif(str(mp4), str(gif), self.args.width,
                                   self.args.fps, should_cancel=self.should_cancel)
                            line += f"  -> gif {human(gif.stat().st_size)}"
                            if not self.args.keep_mp4:
                                mp4.unlink(missing_ok=True)
                        except Cancelled:
                            raise
                        except Exception as exc:
                            line += f"  (转 gif 失败: {exc})"
                    self.log(line)
                    saved += 1
                except Cancelled:
                    raise
                except Exception as exc:
                    self.log(f"  {stem} 动图失败: {exc}")
                continue

            urls = im["urls"]
            if not urls:
                self.log(f"  {stem} 无图片地址，跳过")
                continue
            try:
                tmp = unique_path(folder / f"{stem}.part")
                _, ctype = download_first(urls, tmp, log=self.log,
                                             progress=self._progress(f"{stem}"),
                                             should_cancel=self.should_cancel)
                ext = IMG_EXT.get(ctype.split(";")[0].strip(), "")
                note = ""
                if ext == ".webp" or image_is_webp(tmp):
                    final = unique_path(folder / f"{stem}.jpg")
                    try:
                        webp_to_jpg(tmp, final, should_cancel=self.should_cancel)
                        tmp.unlink(missing_ok=True)
                        ext, note = ".jpg", "  (webp→jpg)"
                    except Cancelled:
                        raise
                    except Exception as exc:
                        ext = ".webp"
                        final = unique_path(folder / f"{stem}{ext}")
                        tmp.replace(final)
                        note = f"  (转 jpg 失败: {exc})"
                else:
                    if not ext:
                        ext = ".jpg"
                    final = unique_path(folder / f"{stem}{ext}")
                    tmp.replace(final)
                self.log(f"  {stem} 图片 {ext}  {human(final.stat().st_size)}{note}")
                saved += 1
            except Cancelled:
                raise
            except Exception as exc:
                self.log(f"  {stem} 图片失败: {exc}")

        return saved

    # ---------------- 视频 ----------------
    def _save_video(self, detail, folder, title):
        video = detail.get("video") or {}
        urls = best_video_urls(video)
        if not urls:
            raise RuntimeError("没有可用视频地址")

        mp4 = unique_path(folder / f"{title}.mp4")
        size, _ = download_first(urls, mp4, log=self.log,
                                 progress=self._progress(f"{title}.mp4"),
                                 should_cancel=self.should_cancel)
        self.log(f"[视频] {human(size)} -> {mp4.name}")

        if self.args.audio:
            mp3 = unique_path(folder / f"{title}.mp3")
            try:
                self.log("[音频] 抽取 mp3…")
                to_mp3(str(mp4), str(mp3), should_cancel=self.should_cancel)
                self.log(f"[音频] -> {mp3.name}  {human(mp3.stat().st_size)}")
            except Cancelled:
                raise
            except Exception as exc:
                self.log(f"[音频] 抽取失败: {exc}")

        return 1

    def _write_meta(self, folder, detail, aweme_id):
        """顺手存一份源数据，方便以后取原图/别的清晰度。"""
        try:
            with open(folder / "_meta.json", "w", encoding="utf-8") as f:
                json.dump({
                    "aweme_id": aweme_id,
                    "desc": detail.get("desc"),
                    "author": (detail.get("author") or {}).get("nickname"),
                    "create_time": detail.get("create_time"),
                    "statistics": detail.get("statistics"),
                    "detail": detail,
                }, f, ensure_ascii=False, indent=1)
        except Exception:
            pass


def download_all(items, out_root, opts, fetcher, log=log,
                 on_result=None, on_progress=None, should_cancel=None):
    """串行处理一批条目，收集结果与错误。"""
    results, errors = [], []
    for item in items:
        if should_cancel and should_cancel():
            raise Cancelled("已取消")
        downloader = Downloader(fetcher, out_root, opts, log=log,
                                on_progress=on_progress,
                                should_cancel=should_cancel)
        try:
            res = downloader.handle(item)
            results.append(res)
            if on_result:
                on_result(res)
        except Cancelled:
            raise
        except Exception as exc:
            errors.append({"source": item, "error": str(exc)})
            log(f"失败: {exc}")
    return results, errors


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(
        description="Douyin-Fetch：给链接直出，视频 / 音频 / 图片 / 动图 GIF / 高清封面",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("urls", nargs="*", help="作品链接（可多个）")
    p.add_argument("-o", "--out", default="douyin_dl", help="输出根目录")
    p.add_argument("--cover", action="store_true", help="同时保存作品封面 JPG")
    p.add_argument("--cover-only", action="store_true", help="只保存作品封面 JPG")
    p.add_argument("--audio", action="store_true", help="视频额外抽 mp3")
    p.add_argument("--no-gif", dest="gif", action="store_false", help="动图不转 gif")
    p.add_argument("--width", type=int, default=400, help="gif 宽度（默认 400）")
    p.add_argument("--fps", type=int, default=12, help="gif 帧率（默认 12）")
    p.add_argument("--keep-mp4", dest="keep_mp4", action="store_true",
                   help="转 gif 后保留 mp4（默认行为）")
    p.add_argument("--drop-mp4", dest="keep_mp4", action="store_false", help="转 gif 后删掉 mp4")
    p.set_defaults(keep_mp4=True)
    p.add_argument("--cookies", help="Netscape cookies.txt")
    p.add_argument("--show", action="store_true", help="显示浏览器窗口")
    return p


def main():
    args = build_parser().parse_args()
    urls = list(args.urls)

    if not urls:
        log("== Douyin-Fetch == 粘贴链接回车，空行/q 退出\n")
        while True:
            try:
                line = input("链接> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not line or line.lower() in ("q", "quit", "exit"):
                break
            urls.append(line)

    if not urls:
        log("没有链接，结束。")
        return 1

    items = split_items("\n".join(urls)) or urls

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log("缺少 playwright：python -m pip install playwright")
        return 2

    ok = fail = 0
    with sync_playwright() as p:
        fetcher = Fetcher(p, headless=not args.show, cookie_file=args.cookies)
        fetcher.preview_only = args.cover_only
        try:
            for item in items:
                try:
                    downloader = Downloader(fetcher, args.out, args)
                    res = downloader.handle(item)
                    log(f"完成 {res['count']} 个文件 -> {res['folder']}")
                    ok += 1
                except Exception as exc:
                    log(f"失败: {exc}")
                    fail += 1
        finally:
            fetcher.close()

    log(f"\n== 结束：成功 {ok}，失败 {fail} ==")
    return 0 if fail == 0 else 3


if __name__ == "__main__":
    sys.exit(main())
