"""
Baut den Replay-Recorder komplett:
  1. dist\\Replay-Recorder\\Replay-Recorder.exe  (eigenständig, PyInstaller)
  2. dist\\installer\\Replay-Recorder-Setup-<Version>.exe  (Inno Setup)

Aufruf:
    .venv\\Scripts\\python.exe build.py
Voraussetzung: Inno Setup 6 (winget install JRSoftware.InnoSetup)
"""

import glob
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(HERE, "build")
DIST = os.path.join(HERE, "dist")
NAME = "Replay-Recorder"


def app_version():
    with open(os.path.join(HERE, "replay_recorder.py"), encoding="utf-8") as f:
        return re.search(r'^APP_VERSION = "([\d.]+)"', f.read(), re.M).group(1)


def write_version_file(version):
    from PyInstaller.utils.win32 import versioninfo as vi
    nums = tuple(int(x) for x in (version.split(".") + ["0"] * 4)[:4])
    info = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=nums, prodvers=nums),
        kids=[
            vi.StringFileInfo([vi.StringTable("040704B0", [
                vi.StringStruct("FileDescription", NAME),
                vi.StringStruct("ProductName", NAME),
                vi.StringStruct("InternalName", NAME),
                vi.StringStruct("OriginalFilename", f"{NAME}.exe"),
                vi.StringStruct("FileVersion", version),
                vi.StringStruct("ProductVersion", version),
            ])]),
            vi.VarFileInfo([vi.VarStruct("Translation", [0x0407, 1200])]),
        ],
    )
    path = os.path.join(BUILD, "version_info.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(str(info))
    return path


def find_iscc():
    candidates = [shutil.which("iscc")]
    for base in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles(x86)", ""),
                 os.environ.get("ProgramFiles", "")):
        candidates += glob.glob(os.path.join(base, "*", "Inno Setup*", "ISCC.exe"))
        candidates += glob.glob(os.path.join(base, "Inno Setup*", "ISCC.exe"))
    for c in candidates:
        if c and os.path.exists(c):
            return c
    sys.exit("Inno Setup (ISCC.exe) nicht gefunden: winget install JRSoftware.InnoSetup")


def main():
    version = app_version()
    print(f"== {NAME} {version} ==")
    os.makedirs(BUILD, exist_ok=True)

    import PyInstaller.__main__
    PyInstaller.__main__.run([
        "--noconfirm", "--clean", "--windowed",
        "--name", NAME,
        "--icon", os.path.join(HERE, "recorder.ico"),
        "--version-file", write_version_file(version),
        "--collect-data", "soundcard",          # cffi-Header der Audio-Bibliothek
        "--hidden-import", "pystray._win32",    # Tray-Backend wird dynamisch geladen
        "--distpath", DIST,
        "--workpath", os.path.join(BUILD, "pyinstaller"),
        "--specpath", BUILD,
        os.path.join(HERE, "replay_recorder.py"),
    ])

    subprocess.run([find_iscc(), f"/DAppVersion={version}",
                    os.path.join(HERE, "installer", "ReplayRecorder.iss")], check=True)
    print("\nFertig:")
    for f in glob.glob(os.path.join(DIST, "installer", "*.exe")):
        print(f"  {f}  ({os.path.getsize(f) / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
