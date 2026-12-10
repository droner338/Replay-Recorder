"""
Baut den Replay-Recorder in zwei Varianten:
  - standard: nur Aufnahme      -> dist\\installer\\Replay-Recorder-Setup-<Version>.exe
  - plus:     mit Clip-Editor   -> dist\\installer\\Replay-Recorder-Plus-Setup-<Version>.exe
              (Schneiden + Hochladen auf YouTube)
Die Programmdateien liegen in dist\\<variante>\\Replay-Recorder\\.

Aufruf:
    .venv\\Scripts\\python.exe build.py            (beide Varianten)
    .venv\\Scripts\\python.exe build.py plus       (nur eine)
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


VARIANTS = ("standard", "plus")


def build(variant, version, version_file):
    print(f"\n== {NAME} {version} ({variant}) ==")
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--windowed",
        "--name", NAME,
        "--icon", os.path.join(HERE, "recorder.ico"),
        "--version-file", version_file,
        "--collect-data", "soundcard",          # cffi-Header der Audio-Bibliothek
        "--hidden-import", "pystray._win32",    # Tray-Backend wird dynamisch geladen
        "--distpath", os.path.join(DIST, variant),
        "--workpath", os.path.join(BUILD, "pyinstaller", variant),
        "--specpath", os.path.join(BUILD, variant),
    ]
    if variant == "plus":  # Clip-Editor mitliefern
        args += ["--hidden-import", "clip_editor",
                 "--add-data", f"{os.path.join(HERE, 'editor_ui')}{os.pathsep}editor_ui"]
    else:  # Standard: Editor ausdrücklich weglassen
        args += ["--exclude-module", "clip_editor"]
    subprocess.run(args + [os.path.join(HERE, "replay_recorder.py")], check=True, cwd=HERE)

    subprocess.run([find_iscc(), f"/DAppVersion={version}", f"/DVariant={variant}",
                    os.path.join(HERE, "installer", "ReplayRecorder.iss")], check=True)


def main():
    variants = [v for v in sys.argv[1:] if v in VARIANTS] or list(VARIANTS)
    version = app_version()
    os.makedirs(BUILD, exist_ok=True)
    version_file = write_version_file(version)
    for variant in variants:
        build(variant, version, version_file)
    print("\nFertig:")
    for f in glob.glob(os.path.join(DIST, "installer", f"*-{version}.exe")):
        print(f"  {f}  ({os.path.getsize(f) / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
