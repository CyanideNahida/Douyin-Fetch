"""Build the Windows x64 desktop distribution in an isolated staging directory."""
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from package import ROOT, release_version

NAME = "DouyinDownloader"


def build():
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise SystemExit("Use 64-bit Python on Windows")
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    target = dist / f"{NAME}-v{release_version()}-win64.zip"
    with TemporaryDirectory(dir=dist) as temp:
        stage = Path(temp)
        cmd = [
            sys.executable, "-m", "PyInstaller", "--onedir", "--windowed",
            "--noconfirm", "--clean", "--name", NAME, "--noupx",
            "--distpath", temp, "--workpath", str(stage / "work"), "--specpath", temp,
            "--add-data", f"{ROOT / 'webui'};webui",
            "--hidden-import", "history_db",
            "--collect-all", "playwright", "--copy-metadata", "playwright",
            "--collect-data", "webview", "--hidden-import", "webview.platforms.winforms",
            "--hidden-import", "webview.platforms.edgechromium",
            "--exclude-module", "webview.platforms.qt", "--exclude-module", "webview.platforms.gtk",
            "--exclude-module", "webview.platforms.cef", "--exclude-module", "webview.platforms.cocoa",
            str(ROOT / "desktop_app.py"),
        ]
        subprocess.run(cmd, cwd=ROOT, check=True)
        app = stage / NAME
        for name in ("README.md", "LICENSE"):
            shutil.copy2(ROOT / name, app)
        # Only archive fresh build products. Never package or delete local downloads.
        with ZipFile(stage / target.name, "w", ZIP_DEFLATED, compresslevel=5) as archive:
            for path in sorted(app.rglob("*")):
                if path.name.lower() in {"history.db", "history.db-wal", "history.db-shm", "settings.json"}:
                    raise ValueError(f"Private data in build: {path.name}")
                if path.is_file():
                    archive.write(path, path.relative_to(stage))
        shutil.copytree(app, dist / NAME, dirs_exist_ok=True)
        (stage / target.name).replace(target)
    print(target)


if __name__ == "__main__":
    build()
