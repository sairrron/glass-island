"""Run with the project's Windows x64 Python and PyInstaller installed."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent


def build():
    with tempfile.TemporaryDirectory(prefix="island-") as tmp:
        icon = str(Path(tmp) / "GlassIsland.ico")
        subprocess.run([sys.executable, "branding.py", icon], cwd=ROOT, check=True)
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--log-level", "WARN",
            "--workpath", tmp, "--distpath", str(ROOT / "dist"),
            str(ROOT / "tools" / "GlassIsland.spec")
        ], cwd=ROOT, env={**os.environ, "GLASS_BUILD_ICON": icon}, check=True)
    dest = ROOT / "dist" / "GlassIsland"
    shutil.copytree(ROOT / "licenses", dest / "licenses")
    if (ROOT / "README.md").is_file():
        shutil.copy2(ROOT / "README.md", dest)
    if (ROOT / "docs").is_dir():
        shutil.copytree(ROOT / "docs", dest / "docs")


if __name__ == "__main__":
    build()
