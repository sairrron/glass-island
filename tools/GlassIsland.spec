# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller configuration for the Windows Widgets application."""
from pathlib import Path
import os
from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules, copy_metadata

root = Path(SPECPATH).parent
metadata = []
for package in ("PySide6-Essentials", "shiboken6", "winrt-runtime", "winrt-Windows.Foundation",
                "winrt-Windows.Foundation.Collections", "winrt-Windows.Media.Control",
                "winrt-Windows.Storage.Streams"):
    metadata.extend(copy_metadata(package))

app = Analysis([str(root / "main.py")], pathex=[str(root)],
               binaries=collect_dynamic_libs("winrt"), datas=metadata,
               hiddenimports=collect_submodules("winrt"),
               excludes=["PySide6.QtNetwork", "PySide6.QtQuick", "PySide6.QtOpenGL",
                         "PySide6.QtQml", "PySide6.QtPdf", "PySide6.QtVirtualKeyboard"])

# Raster QWidget painting uses the native Windows platform and style.
# The generic Qt hooks also find optional input, OpenGL and PDF plugins.
def required(name):
    name = name.replace("\\", "/").lower()
    if not name.startswith("pyside6/"):
        return True
    if "/plugins/" in name:
        plugin = name.split("/plugins/", 1)[1]
        return (plugin in ("platforms/qwindows.dll", "styles/qmodernwindowsstyle.dll")
                or plugin.startswith("imageformats/") and not plugin.endswith("qpdf.dll")
                or plugin == "iconengines/qsvgicon.dll")
    return not name.split("/")[-1].startswith(
        ("opengl32sw.", "qt6qml", "qt6quick", "qt6virtualkeyboard", "qt6pdf", "qt6opengl", "qt6network")
    )


app.binaries = [item for item in app.binaries if required(item[0])]
pyz = PYZ(app.pure)
exe = EXE(pyz, app.scripts, [], exclude_binaries=True, name="GlassIsland",
          icon=os.environ["GLASS_BUILD_ICON"], console=False, upx=False)
coll = COLLECT(exe, app.binaries, app.datas, name="GlassIsland", upx=False)
