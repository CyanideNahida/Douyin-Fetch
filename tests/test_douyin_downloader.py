import io
import json
import queue
import sqlite3
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
from types import SimpleNamespace
import tempfile
import threading
import unittest
import zipfile
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import quote, urlencode

import desktop_app as desktop
import dy_downloader as dy
import webui as web
from history_db import HistoryDB
from scripts.package import package


ID = "1234567890123456789"
OTHER = "2234567890123456790"
CLASH = "3234567890123456789"
IMAGE = "https://p3.douyinpic.com/image"
VIDEO = "https://v3.douyinvod.com/video"


def detail(album=True):
    video = {"play_addr": {"url_list": [VIDEO]}, "cover": {"url_list": [IMAGE]},
             "duration": 8000}
    data = {"author": {"nickname": "小明"}, "desc": "日落", "video": video}
    if album:
        data["images"] = [{"url_list": [IMAGE + "1"]}, {"url_list": [IMAGE + "2"]},
                          {"url_list": [IMAGE + "3"], "video": video}]
    return data


def download(url, path, **kwargs):
    Path(path).write_bytes(b"data")
    return 4, "image/jpeg"


def convert(src, dst, *args, **kwargs):
    Path(dst).write_bytes(b"converted")


class OfflineTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "output"
        self.downloader = dy.Downloader(None, self.out, {"audio": True}, log=Mock())
        self.http = self.mock(dy, "http_download", side_effect=download)
        self.mock(dy, "to_gif", side_effect=convert)
        self.mock(dy, "to_mp3", side_effect=convert)

    def mock(self, obj, attr, **kwargs):
        p = patch.object(obj, attr, **kwargs)
        self.addCleanup(p.stop)
        return p.start()


class Files(OfflineTest):
    def test_preview_browser_skips_media(self):
        fetcher = dy.Fetcher.__new__(dy.Fetcher)
        fetcher.ctx = Mock()
        fetcher.preview_only = True
        page = fetcher._new_page()
        handler = page.route.call_args.args[1]
        for kind in ("image", "media", "xhr", "document"):
            route = Mock()
            route.request.resource_type = kind
            handler(route)
            if kind in ("image", "media"):
                route.abort.assert_called_once()
            else:
                route.continue_.assert_called_once()

    def test_names(self):
        for a, b in [("同名", "同名"), ("", ""), ("长" * 36 + "甲", "长" * 36 + "乙")]:
            name = dy.build_work_stem("小/明", a, ID)
            self.assertEqual(name, f"小明_{dy.safe_name(a)}_456789")
            self.assertNotEqual(name, dy.build_work_stem("小/明", b, OTHER))
        self.assertEqual(dy.build_work_stem("a" * 22, "", ID), "a" * 20 + "_douyin_456789")

    def test_unique_path(self):
        path = self.root / "abc.mp4"
        self.assertEqual(dy.unique_path(path), path)
        path.touch()
        self.assertEqual(dy.unique_path(path).name, "abc_2.mp4")
        dy.unique_path(path).touch()
        self.assertEqual(dy.unique_path(path).name, "abc_3.mp4")

    def test_preview_is_pure(self):
        with patch.object(Path, "mkdir", side_effect=AssertionError), \
                patch("builtins.open", side_effect=AssertionError), \
                patch("io.open", side_effect=AssertionError):
            album = json.loads(json.dumps(dy.extract_preview(detail(), ID)))
            video = dy.extract_preview(detail(False), OTHER)
        self.http.assert_not_called()
        self.assertEqual(album["media"][2]["kind"], "live")
        self.assertEqual(album["media"][2]["filename"], "小明_日落_456789_03.gif")
        self.assertEqual(video["media"][0]["urls"], [VIDEO])
        self.assertEqual(video["cover_url"], IMAGE)
        self.assertEqual(video["duration_ms"], 8000)

    def test_original_cover_priority_and_album_fallback(self):
        data = detail()
        data["video"]["origin_cover"] = {"url_list": [IMAGE + "/original"]}
        data["cover"] = {"url_list": [IMAGE + "/detail"]}
        data["images"][0]["thumbnail"] = [IMAGE + "/thumb"]
        preview = dy.extract_preview(data, ID)
        self.assertEqual(preview["cover_url"], IMAGE + "/original")
        self.assertEqual(preview["cover_filename"], "小明_日落_456789_cover.jpg")
        self.assertEqual(preview["media"][0]["cover_url"], IMAGE + "/thumb")
        del data["video"]["origin_cover"]
        self.assertEqual(dy.extract_preview(data, ID)["cover_url"], IMAGE)
        del data["video"]["cover"]
        self.assertEqual(dy.extract_preview(data, ID)["cover_url"], IMAGE + "/detail")
        del data["cover"]
        self.assertEqual(dy.extract_preview(data, ID)["cover_url"], IMAGE + "1")

    def test_thumbnail_and_explicit_cover_use_different_sources(self):
        data = detail(False)
        data["video"]["origin_cover"] = {"url_list": [IMAGE + "/original"]}
        self.downloader.save(data, ID)
        self.downloader.save(data, ID, cover_only=True)
        self.assertEqual([c.args[0] for c in self.http.call_args_list],
                         [IMAGE, VIDEO, IMAGE + "/original"])

    def test_cover_with_video_and_selected_album(self):
        args = dy.build_parser().parse_args(["--cover"])
        downloader = dy.Downloader(None, self.out, args, log=Mock())
        for aid, album in ((ID, False), (OTHER, True)):
            res = downloader.save(detail(album), aid, [2] if album else None)
            stem = res["work_stem"]
            self.assertEqual(res["cover"], stem + "_cover.jpg")
            self.assertFalse((Path(res["folder"]) / "_cover.jpg").exists())
            self.assertEqual({f["name"] for f in res["files"]},
                             {res["cover"], stem + ("_02.jpg" if album else ".mp4")})

    def test_cover_only_and_repeat(self):
        args = dy.build_parser().parse_args(["--cover-only"])
        first = dy.Downloader(None, self.out, args).save(detail(), ID)
        second = self.downloader.save(detail(), ID, selected_indices=[], cover_only=True)
        self.assertEqual(first["cover"], "小明_日落_456789_cover.jpg")
        self.assertEqual(second["cover"], "小明_日落_456789_cover_2.jpg")
        self.assertEqual([c.args[0] for c in self.http.call_args_list], [IMAGE, IMAGE])
        for res in (first, second):
            self.assertEqual(res["count"], 1)
            self.assertEqual([(f["name"], f["kind"]) for f in res["files"]],
                             [(res["cover"], "image")])
        self.assertEqual({p.name for p in Path(first["folder"]).iterdir()},
                         {first["cover"], second["cover"], "_meta.json"})

    def test_missing_cover(self):
        with self.assertRaisesRegex(ValueError, "封面"):
            self.downloader.save({}, ID, cover_only=True)
        self.http.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_webp_cover_conversion(self):
        def webp(url, path, **kwargs):
            Path(path).write_bytes(b"RIFF1234WEBP")
            return 12, "application/octet-stream"
        self.http.side_effect = webp
        converter = self.mock(dy, "webp_to_jpg", side_effect=convert)
        result = self.downloader.save(detail(False), ID, cover_only=True)
        converter.assert_called_once()
        self.assertEqual((Path(result["folder"]) / result["cover"]).read_bytes(), b"converted")
        self.assertFalse(list(self.out.rglob("*.part")))

    def test_selected_and_repeated_album(self):
        result = self.downloader.save(detail(), ID, [2, 3])
        self.assertEqual([c.args[0] for c in self.http.call_args_list], [IMAGE + "2", VIDEO])
        self.assertEqual([f["name"] for f in result["files"]],
                         ["小明_日落_456789_02.jpg", "小明_日落_456789_03.gif",
                          "小明_日落_456789_03.mp4"])
        again = self.downloader.save(detail(), ID, [2])
        self.assertEqual([f["name"] for f in again["files"]], ["小明_日落_456789_02_2.jpg"])

    def test_full_id_fallback_and_repeat(self):
        stem = "小明_日落_456789"
        folder = self.out / stem
        folder.mkdir(parents=True)
        original = folder / (stem + ".mp4")
        original.write_bytes(b"original")
        result = self.downloader.save(detail(False), ID)
        self.assertEqual(original.read_bytes(), b"original")
        self.assertEqual({f["name"] for f in result["files"]}, {stem + "_2.mp4", stem + ".mp3"})
        clash = self.downloader.save(detail(False), CLASH)
        self.assertEqual(clash["work_stem"], "小明_日落_" + CLASH)
        self.assertEqual(Path(clash["folder"]).name, clash["work_stem"])
        (Path(clash["folder"]) / "_meta.json").write_text('{"aweme_id":"different"}')
        self.assertEqual(self.downloader.save(detail(False), CLASH)["work_stem"],
                         clash["work_stem"] + "_2")

    def test_package(self):
        path = package(self.root)
        self.assertEqual(path.name, f"douyin-downloader-v{web.VERSION}.zip")
        with zipfile.ZipFile(path) as archive:
            self.assertIsNone(archive.testzip())
            self.assertFalse({"history.db", "history.db-wal", "history.db-shm",
                              "settings.json"}.intersection(archive.namelist()))
            self.assertCountEqual(archive.namelist(), [
                "dy_downloader.py", "webui.py", "history_db.py", "webui/index.html", "webui/style.css",
                "webui/app.js", "LICENSE", "README.md", "requirements.txt",
                "desktop_app.py", "抖音下载器.bat"])


class Desktop(unittest.TestCase):
    def test_frozen_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp).resolve()
            bundle = app / "_internal"
            with patch.object(sys, "executable", str(app / "DouyinDownloader.exe")), \
                    patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "_MEIPASS", str(bundle), create=True):
                self.assertEqual(web.app_paths(), (app, bundle / "webui", app / "douyin_dl"))

    def test_embedded_server(self):
        with patch.object(web.webbrowser, "open") as browser:
            server, url = web.start_embedded_server()
            try:
                self.assertEqual(url, f"http://127.0.0.1:{server.server_port}")
                self.assertTrue(server.thread.daemon)
                conn = HTTPConnection(*server.server_address, timeout=5)
                conn.request("GET", "/static/app.js")
                self.assertIn(b"pick_output_dir", conn.getresponse().read())
                conn.close()
                browser.assert_not_called()
            finally:
                server.shutdown()
                server.server_close()
            self.assertFalse(server.thread.is_alive())

    def test_smoke(self):
        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(desktop.main(["--smoke-test"]), 0)
        data = json.loads(stdout.getvalue())
        self.assertTrue(data["ok"] and data["webview"] and data["playwright"])
        self.assertEqual(data["version"], web.VERSION)
        self.assertEqual((data["html"], data["env"]), (200, 200))
        self.assertFalse(web.RUNNER.thread.is_alive())

    def test_picker_dialogs(self):
        bridge = desktop.DesktopBridge()
        bridge._window = Mock()
        dialog = bridge._window.create_file_dialog
        selected = web.ROOT / "cookies.txt"
        dialog.side_effect = [(str(web.ROOT),), (str(selected),), None]
        modern = SimpleNamespace(FileDialog=SimpleNamespace(FOLDER=20, OPEN=10))
        with patch.dict(sys.modules, {"webview": modern}):
            self.assertEqual(bridge.pick_output_dir(str(web.ROOT)), str(web.ROOT))
            dialog.assert_called_with(20, directory=str(web.ROOT))
            self.assertEqual(bridge.pick_cookies_file(str(selected)), str(selected))
            dialog.assert_called_with(10, directory=str(web.ROOT), file_types=("Cookies (*.txt)",))
        with patch.dict(sys.modules, {"webview": SimpleNamespace(FOLDER_DIALOG=5)}):
            self.assertEqual(bridge.pick_output_dir(), "")
            self.assertEqual(dialog.call_args.args[0], 5)

    def test_no_ffmpeg_console(self):
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "platform", "win32"), \
                patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
                patch.object(dy, "ffmpeg_exe", return_value="ffmpeg"), patch.object(subprocess, "Popen") as popen:
            popen.return_value.poll.return_value = 0
            popen.return_value.returncode = 0
            dy.run_ffmpeg(["-version"])
            self.assertEqual(popen.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

    def test_window_lifecycle(self):
        view = Mock(settings={})
        with patch.dict(sys.modules, {"webview": view}), patch.object(web.webbrowser, "open") as browser:
            self.assertEqual(desktop.main([]), 0)
            browser.assert_not_called()
        title, url = view.create_window.call_args.args
        self.assertEqual(title, f"抖音下载器 v{web.VERSION}")
        self.assertTrue(url.startswith("http://127.0.0.1:"))
        opts = view.create_window.call_args.kwargs
        self.assertEqual((opts["width"], opts["height"], opts["min_size"]), (1120, 780, (860, 620)))
        self.assertIsInstance(opts["js_api"], desktop.DesktopBridge)
        self.assertTrue(view.settings["ALLOW_DOWNLOADS"])
        view.start.assert_called_once_with(gui="edgechromium")
        self.assertFalse(web.RUNNER.thread.is_alive())

    def test_cancel_during_detail_wait(self):
        fetcher = dy.Fetcher.__new__(dy.Fetcher)
        fetcher.should_cancel = lambda: True
        page = Mock()
        with self.assertRaises(dy.Cancelled):
            fetcher._wait_detail(page, {}, 1)
        page.wait_for_timeout.assert_not_called()

    def test_worker_owns_browser_shutdown(self):
        runner = web.Runner()
        closed = []
        runner.pw = Mock()
        runner.pw.stop.side_effect = lambda: closed.append(threading.current_thread())
        runner.start()
        runner.shutdown()
        self.assertEqual(closed, [runner.thread])
        self.assertFalse(runner.thread.is_alive())


class HistoryStore(OfflineTest):
    def setUp(self):
        super().setUp()
        self.db = HistoryDB(self.root / "history.db")
        self.result = self.downloader.save(detail(False), ID)

    def test_wal_indexes_and_restart(self):
        self.assertFalse(self.db.path.exists())
        rid = self.db.record(self.result)
        reopened = HistoryDB(self.db.path)
        row = reopened.get(rid)
        self.assertEqual(row["files"], self.result["files"])
        self.assertEqual(row["file_count"], 2)
        self.assertTrue(Path(row["cover_path"]).is_file())
        conn = sqlite3.connect(self.db.path)
        try:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(len(conn.execute("PRAGMA index_list(downloads)").fetchall()), 2)
        finally:
            conn.close()

    def test_latest_search_and_disk_status(self):
        self.db.record(self.result)
        other = self.root / "empty"
        other.mkdir()
        rid = self.db.record(dict(self.result, folder=str(other), author="O'Brien",
                                  title="100% 测试", work_stem="Unique_Name"))
        row = self.db.lookup_aweme_ids([ID, OTHER])[ID]
        self.assertEqual(row["id"], rid)
        self.assertFalse(row["exists_on_disk"])
        for term in ("O'Brien", "%", "unique_", ID[-7:]):
            self.assertEqual(self.db.list_recent(1, term)[0]["id"], rid)
        self.assertEqual(self.db.list_recent(query="' OR 1=1 --"), [])
        (other / "renamed.jpg").touch()
        self.assertTrue(self.db.get(rid)["exists_on_disk"])
        other.rename(self.root / "moved")
        self.assertFalse(self.db.get(rid)["exists_on_disk"])
        self.assertTrue(self.db.delete(rid))
        self.assertFalse(self.db.delete(rid))
        self.assertTrue(self.db.lookup_aweme_ids([ID])[ID]["exists_on_disk"])

    def test_concurrent_records(self):
        with ThreadPoolExecutor(max_workers=5) as pool:
            ids = list(pool.map(self.db.record, [self.result] * 12))
        self.assertEqual(len(set(ids)), 12)
        self.assertEqual(self.db.count(), 12)
        self.assertEqual(self.db.clear(), 12)
        self.assertEqual(self.db.list_recent(), [])
        self.assertTrue(Path(self.result["folder"]).is_dir())


class Endpoints(OfflineTest):
    def setUp(self):
        super().setUp()
        for attr, value in (("STORE", web.JobStore()), ("WORK_QUEUE", queue.Queue()),
                            ("BUS", web.EventBus())):
            self.mock(web, attr, new=value)
        self.mock(web, "HISTORY_DB", new=HistoryDB(self.root / "history.db"))
        self.runner = web.Runner()
        self.runner.sink = Mock(return_value=Mock())
        self.fetch = self.mock(self.runner, "get_fetcher")
        self.fetch.return_value.resolve_aweme_id.side_effect = str
        self.fetch.return_value.get_detail.side_effect = lambda aid: detail(aid == ID)
        self.upstream = self.mock(web.MEDIA_OPENER, "open")
        server = web.ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        self.address = server.server_address
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def request(self, path, body=None, status=200, headers=None, method=None):
        conn = HTTPConnection(*self.address, timeout=4)
        try:
            conn.request(method or ("POST" if body is not None else "GET"), path,
                         json.dumps(body) if body is not None else None, headers or {})
            response = conn.getresponse()
            raw = response.read()
            self.assertEqual(response.status, status, raw)
            if response.headers.get_content_type() == "application/json":
                return json.loads(raw)
            return response.headers, raw
        finally:
            conn.close()

    def run_job(self, path="/api/parse", body=None):
        if body is None:
            body = {"text": ID, "options": {"out": str(self.out)}}
        job_id = self.request(path, body)["job"]["id"]
        job = web.WORK_QUEUE.get_nowait()
        self.assertEqual(job.id, job_id)
        self.runner.execute(job)
        data = self.request("/api/jobs/" + job_id)["job"]
        self.assertEqual(data["status"], "done", data)
        return data

    def test_settings_persist_across_servers(self):
        self.assertEqual(web.VERSION, "1.1.0")
        self.mock(web, "ROOT", new=self.root)
        path = self.root / "settings.json"
        self.assertEqual(self.request("/api/settings")["settings"], {})
        self.assertFalse(path.exists())
        values = {"gif": False, "width": 480, "out": "作品", "cover": True}
        self.request("/api/settings", values)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), values)
        server, _ = web.start_embedded_server()
        try:
            self.address = server.server_address
            self.assertEqual(self.request("/api/settings")["settings"], values)
            self.request("/api/settings", {"fps": 24})
            self.assertEqual(self.request("/api/settings")["settings"], dict(values, fps=24))
        finally:
            server.shutdown()
            server.server_close()

    def test_settings_atomic_failure(self):
        self.mock(web, "ROOT", new=self.root)
        self.request("/api/settings", {"audio": True})
        self.request("/api/settings", {"audio": "yes"}, 400)
        self.request("/api/settings", {"text": "private"}, 400)
        with patch.object(web.os, "replace", side_effect=PermissionError):
            self.request("/api/settings", {"audio": False}, 500)
        self.assertEqual(self.request("/api/settings")["settings"], {"audio": True})
        self.assertEqual([p.name for p in self.root.iterdir()], ["settings.json"])

    def test_history_endpoints_preserve_files(self):
        self.run_job("/api/jobs", {"text": ID + "\n" + OTHER, "options": {"out": str(self.out)}})
        recent = self.request("/api/history?limit=1")
        self.assertEqual(recent["total"], 2)
        self.assertEqual(len(recent["items"]), 1)
        self.assertEqual(recent["items"][0]["aweme_id"], OTHER)
        self.request("/api/history?limit=bad", status=400)
        items = self.request("/api/history?q=" + ID)["items"]
        self.assertEqual(len(items), 1)
        row = items[0]
        self.assertEqual(row["file_count"], 4)
        self.assertEqual(row["type"], "album")
        self.assertTrue(any(e["type"] == "history_updated" for e in web.BUS.events))
        self.fetch.reset_mock()
        for payload in ({"aweme_ids": [ID, OTHER, CLASH]},
                        {"text": "https://www.douyin.com/note/" + ID + "\n" + OTHER}):
            self.assertEqual(set(self.request("/api/history/check", payload)["matches"]), {ID, OTHER})
        self.fetch.assert_not_called()
        path = "/api/history/" + str(row["id"])
        with patch.object(web, "open_path") as opened:
            self.request(path + "/open", {})
            opened.assert_called_once_with(row["folder"])
            remaining = list(self.out.rglob("*"))
            self.request(path, method="DELETE")
            self.request(path, method="DELETE", status=404)
            self.request(path + "/open", {}, 404)
            self.assertEqual(self.request("/api/history")["total"], 1)
            self.request("/api/history/clear", {})
            self.assertEqual(self.request("/api/history")["total"], 0)
            self.assertCountEqual(list(self.out.rglob("*")), remaining)

    def test_skip_direct_and_allow_preview_override(self):
        opts = {"out": str(self.out), "skip_existing": True}
        body = {"text": ID, "options": opts}
        self.mock(web, "ROOT", new=self.root)
        self.request("/api/settings", opts)
        self.assertTrue(self.request("/api/settings")["settings"]["skip_existing"])
        self.run_job("/api/jobs", body)
        self.fetch.reset_mock()
        self.http.reset_mock()
        skipped = self.run_job("/api/jobs", body)
        self.assertTrue(skipped["results"][0]["skipped"])
        self.assertEqual(skipped["item_states"], ["skipped"])
        self.fetch.assert_not_called()
        self.http.assert_not_called()
        self.assertEqual(web.HISTORY_DB.count(), 1)
        parsed = self.run_job(body=body)
        prior = parsed["results"][0]["downloaded_before"]
        self.assertTrue(prior["exists_on_disk"])
        self.fetch.reset_mock()
        self.run_job("/api/jobs/" + parsed["id"] + "/download", {"cover_only": True})
        self.fetch.assert_not_called()
        self.http.assert_called_once()
        self.assertEqual(web.HISTORY_DB.count(), 2)
        self.assertEqual(web.HISTORY_DB.list_recent()[0]["type"], "cover")

    def test_missing_folder_and_short_link(self):
        self.run_job("/api/jobs")
        body = {"text": "https://v.douyin.com/test/", "options": {"out": str(self.out), "skip_existing": True}}
        self.fetch.return_value.resolve_aweme_id.side_effect = lambda text: ID
        self.fetch.return_value.get_detail.reset_mock()
        self.assertTrue(self.run_job("/api/jobs", body)["results"][0]["skipped"])
        self.fetch.return_value.get_detail.assert_not_called()
        row = web.HISTORY_DB.list_recent()[0]
        Path(row["folder"]).rename(self.root / "elsewhere")
        self.request("/api/history/" + str(row["id"]) + "/open", {}, 404)
        self.run_job("/api/jobs", body)
        self.fetch.return_value.get_detail.assert_called_once_with(ID)
        self.assertEqual(web.HISTORY_DB.count(), 2)

    def test_history_failure_does_not_lose_download(self):
        with patch.object(web.HISTORY_DB, "record", side_effect=sqlite3.OperationalError):
            saved = self.run_job("/api/jobs")
        self.assertTrue(Path(saved["results"][0]["folder"]).is_dir())
        self.assertEqual(web.HISTORY_DB.count(), 0)

    def test_parse_cached_save_and_attachment(self):
        parsed = self.run_job()
        self.assertFalse(list(self.root.iterdir()))
        self.http.assert_not_called()
        self.assertIsNone(parsed["out_root"])
        self.assertEqual(parsed["results"][0]["type"], "album")
        self.assertNotIn("details", parsed)
        self.assertTrue(any(e["type"] == "result" for e in web.BUS.events))
        path = "/api/jobs/" + parsed["id"] + "/download"
        for indices in ([], [0], [4], [True], ["1"]):
            self.request(path, {"aweme_id": ID, "indices": indices}, 400)
        self.request(path, {"aweme_id": OTHER}, 404)
        job = self.run_job(path, {"aweme_id": ID, "indices": [2]})
        self.fetch.assert_called_once()
        self.fetch.return_value.get_detail.assert_called_once_with(ID)
        res = job["results"][0]
        name = "小明_日落_456789_02.jpg"
        self.assertEqual([f["name"] for f in res["files"]], [name])
        query = urlencode({"p": res["rel_dir"] + "/" + name, "download": 1})
        headers, data = self.request("/api/jobs/" + job["id"] + "/file?" + query)
        self.assertEqual(data, b"data")
        self.assertEqual(headers["Content-Disposition"], "attachment; filename*=UTF-8''" + quote(name))

    def test_cached_cover_only(self):
        parsed = self.run_job()
        result = self.run_job("/api/jobs/" + parsed["id"] + "/download",
                              {"aweme_id": ID, "cover_only": True})["results"][0]
        self.fetch.assert_called_once()
        self.fetch.return_value.get_detail.assert_called_once_with(ID)
        self.http.assert_called_once()
        self.assertEqual(self.http.call_args.args[0], IMAGE)
        self.assertEqual([f["name"] for f in result["files"]], ["小明_日落_456789_cover.jpg"])
        self.assertEqual({p.name for p in Path(result["folder"]).iterdir()},
                         {result["cover"], "_meta.json"})

    def test_cover_proxy_attachment(self):
        parsed = self.run_job()
        args = dict(job_id=parsed["id"], aweme_id=ID, role="cover", stream="image",
                    index=1, download=1)
        path = "/api/proxy?" + urlencode(args)
        self.request(path + "&url=http://localhost", status=400)
        self.request(path + "&download=1", status=400)
        self.upstream.assert_not_called()
        for mime, ext in (("image/jpeg", ".jpg"), ("image/webp", ".webp")):
            response = io.BytesIO(b"cover")
            response.status = 200
            response.headers = {"Content-Type": mime}
            self.upstream.return_value = response
            headers, raw = self.request(path)
            self.assertEqual(raw, b"cover")
            self.assertEqual(self.upstream.call_args.args[0].full_url, IMAGE)
            name = quote("小明_日落_456789_cover" + ext)
            self.assertEqual(headers["Content-Disposition"], "attachment; filename*=UTF-8''" + name)
        self.assertFalse(self.out.exists())

    def test_internal_cover_attachment(self):
        job = self.run_job("/api/jobs")
        result = job["results"][0]
        self.assertEqual(result["cover"], "_cover.jpg")
        self.assertNotIn("_cover.jpg", [f["name"] for f in result["files"]])
        query = urlencode({"p": result["rel_dir"] + "/_cover.jpg", "download": 1})
        headers, _ = self.request("/api/jobs/" + job["id"] + "/file?" + query)
        self.assertEqual(headers["Content-Disposition"],
                         "attachment; filename*=UTF-8''" + quote("小明_日落_456789_cover.jpg"))

    def test_proxy_scope_range_and_delete(self):
        job = self.run_job()
        args = dict(job_id=job["id"], aweme_id=ID, role="media", stream="video", index=3)

        def proxy(**overrides):
            return "/api/proxy?" + urlencode({**args, **overrides})

        self.request(proxy(url="http://localhost"), status=400)
        self.request(proxy(index=0), status=400)
        self.request(proxy(aweme_id=OTHER), status=404)
        self.request(proxy(role="other"), status=400)
        cached = web.STORE.get(job["id"]).details[ID]
        for url in ("file:///tmp", "http://127.0.0.1", "https://douyin.com.evil.test/",
                    "https://douyin.com@localhost", "http://169.254.169.254"):
            cached["images"][0]["url_list"] = [url]
            self.request(proxy(index=1, stream="image"), status=404)
            with self.assertRaises(web.urllib.error.URLError):
                web.MediaRedirect().redirect_request(None, None, 302, "", {}, url)
        self.upstream.assert_not_called()
        response = io.BytesIO(b"clip")
        response.status = 206
        response.headers = {"Content-Type": "video/mp4", "Content-Range": "bytes 0-3/12",
                            "Content-Length": "4", "Accept-Ranges": "bytes"}
        self.upstream.return_value = response
        headers, raw = self.request(proxy(), status=206, headers={"Range": "bytes=0-3"})
        self.assertEqual(raw, b"clip")
        self.assertEqual(headers["Content-Range"], "bytes 0-3/12")
        req = self.upstream.call_args.args[0]
        self.assertEqual(req.full_url, VIDEO)
        self.assertEqual(req.get_header("Range"), "bytes=0-3")
        self.assertEqual(req.get_header("Referer"), dy.HEADERS["Referer"])
        self.assertEqual(req.get_header("User-agent"), dy.UA)
        self.assertFalse(self.out.exists())
        self.request("/api/jobs/" + job["id"], method="DELETE")
        self.request(proxy(), status=404)

    def test_download_all_and_direct(self):
        body = {"text": ID + "\n" + OTHER, "options": {"out": str(self.out)}}
        parsed = self.run_job(body=body)
        saved = self.run_job("/api/jobs/" + parsed["id"] + "/download", {"options": {"gif": False}})
        self.assertEqual([r["count"] for r in saved["results"]], [3, 1])
        self.fetch.assert_called_once()
        self.assertFalse(list(self.out.rglob("*.gif")))
        direct = self.run_job("/api/jobs", body)
        self.assertEqual(len(direct["results"]), 2)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(len(list(self.out.rglob("*.gif"))), 1)


if __name__ == "__main__":
    unittest.main()
