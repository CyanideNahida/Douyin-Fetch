"""Build the standalone release using an explicit list of public files."""
import ast
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "dy_downloader.py", "webui.py", "history_db.py",
    "webui/index.html", "webui/app.js", "webui/style.css",
    "README.md", "LICENSE", "requirements.txt",
    "desktop_app.py", "抖音下载器.bat",
)


def release_version():
    # Read the literal without importing the server or starting runtime services.
    tree = ast.parse((ROOT / "webui.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "VERSION" for t in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError("Missing VERSION in webui.py")


def package(output_dir=ROOT / "dist"):
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / f"douyin-downloader-v{release_version()}.zip"
    with ZipFile(target, "w", compression=ZIP_DEFLATED) as archive:
        for name in FILES:
            source = ROOT / name
            if source.resolve() != source or not source.is_file():
                raise ValueError(f"Missing or linked release file: {name}")
            archive.write(source, name)
    return target


if __name__ == "__main__":
    print(package())
