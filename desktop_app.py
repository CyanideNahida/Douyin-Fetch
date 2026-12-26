"""Native Windows host for the local Douyin downloader."""
import argparse
import json
import os
import sys
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import webui


class DesktopBridge:
    def __init__(self):
        self._window = None

    def _pick(self, current_path, folder):
        import webview

        dialogs = getattr(webview, "FileDialog", None)
        if folder:
            mode = dialogs.FOLDER if dialogs else webview.FOLDER_DIALOG
        else:
            mode = dialogs.OPEN if dialogs else webview.OPEN_DIALOG
        directory = webui.ROOT / current_path if current_path else webui.DEFAULT_OUT
        if not directory.is_dir():
            directory = directory.parent
        options = {} if folder else {"file_types": ("Cookies (*.txt)",)}
        paths = self._window.create_file_dialog(
            mode, directory=str(directory if directory.is_dir() else webui.ROOT), **options)
        return str(paths[0]) if paths else ""

    def pick_output_dir(self, current_path=""):
        return self._pick(current_path, True)

    def pick_cookies_file(self, current_path=""):
        return self._pick(current_path, False)


@contextmanager
def running_app():
    server, url = webui.start_embedded_server()
    try:
        webui.RUNNER.start()
        yield url
    finally:
        server.shutdown()
        server.server_close()
        webui.RUNNER.shutdown()


def smoke_test():
    import webview
    from playwright.sync_api import sync_playwright

    if sys.platform == "win32":
        from webview.platforms import edgechromium
        if edgechromium.renderer != "edgechromium":
            raise RuntimeError("WebView2 bindings unavailable")
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with running_app() as url:
        with client.open(url + "/", timeout=10) as response:
            html = response.status
            if html != 200 or response.headers.get_content_type() != "text/html" or b"<html" not in response.read():
                raise RuntimeError("Invalid desktop HTML")
        with client.open(url + "/api/env", timeout=10) as response:
            status = response.status
            env = json.load(response)["env"]
        if status != 200 or env["version"] != webui.VERSION:
            raise RuntimeError("Unexpected environment response")
        if hasattr(sys, "_MEIPASS") and webui.DEFAULT_OUT.resolve().is_relative_to(Path(sys._MEIPASS).resolve()):
            raise RuntimeError("Output path inside bundled resources")
        # Exercise the packaged Node driver without launching Chrome or accessing the network.
        with sync_playwright() as pw:
            if pw.chromium.name != "chromium":
                raise RuntimeError("Playwright driver unavailable")
    return dict(ok=True, version=env["version"], html=html, env=status,
                playwright=True, webview=callable(webview.create_window),
                frozen=bool(getattr(sys, "frozen", False)), output=str(webui.DEFAULT_OUT))


def report(data):
    line = json.dumps(data, separators=(",", ":")) + "\n"
    if sys.stdout is not None:
        sys.stdout.write(line)
    elif os.name == "nt":
        # The windowed bootloader sets sys.stdout to None even for a redirected pipe.
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetStdHandle.restype = wintypes.HANDLE
        handle = kernel.GetStdHandle(-11)
        written = wintypes.DWORD()
        if not kernel.WriteFile(wintypes.HANDLE(handle), line.encode("ascii"), len(line),
                                ctypes.byref(written), None):
            raise ctypes.WinError(ctypes.get_last_error())


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke-test", action="store_true")
    if parser.parse_args(argv).smoke_test:
        try:
            result = smoke_test()
        except Exception as exc:
            report(dict(ok=False, error=repr(exc)))
            return 1
        report(result)
        return 0

    import webview
    webview.settings["ALLOW_DOWNLOADS"] = True
    with running_app() as url:
        bridge = DesktopBridge()
        bridge._window = webview.create_window(
            f"Douyin-Fetch v{webui.VERSION}", url, js_api=bridge, width=1120, height=780,
            min_size=(860, 620), background_color="#070c16")
        webview.start(gui="edgechromium")
    return 0


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    sys.exit(main())
