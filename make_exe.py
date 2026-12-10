"""
Erzeugt .venv\\Scripts\\Replay-Recorder.exe: eine Kopie von pythonw.exe mit
eigenem Namen, eigener Beschreibung und eigenem Symbol. So zeigt Windows
(Task-Manager, Mikrofon-Anzeige, Benachrichtigungen, Autostart) überall
"Replay-Recorder" statt "Python" an.

Neu ausführen, falls Python aktualisiert wurde:
    .venv\\Scripts\\python.exe make_exe.py
"""

import os
import shutil
import sys
import tempfile

from PyInstaller.utils.win32 import versioninfo as vi
from PyInstaller.utils.win32.icon import CopyIcons

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, ".venv", "Scripts")
EXE = os.path.join(SCRIPTS, "Replay-Recorder.exe")
ICON = os.path.join(HERE, "recorder.ico")
NAME = "Replay-Recorder"


def base_python_dir():
    # pyvenv.cfg -> home = Ordner der echten Python-Installation
    with open(os.path.join(HERE, ".venv", "pyvenv.cfg"), encoding="utf-8") as f:
        for line in f:
            key, _, value = line.partition("=")
            if key.strip() == "home":
                return value.strip()
    return os.path.dirname(sys._base_executable)


def main():
    home = base_python_dir()
    shutil.copyfile(os.path.join(home, "pythonw.exe"), EXE)
    # DLLs daneben legen, damit die Kopie unabhängig vom PATH startet
    for dll in os.listdir(home):
        if dll.lower().endswith(".dll"):
            shutil.copyfile(os.path.join(home, dll), os.path.join(SCRIPTS, dll))

    from PyInstaller import config
    config.CONF.setdefault("workpath", tempfile.mkdtemp(prefix="replay_exe_"))
    CopyIcons(EXE, ICON)

    v = (1, 0, 0, 0)
    info = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=v, prodvers=v),
        kids=[
            vi.StringFileInfo([vi.StringTable("040704B0", [
                vi.StringStruct("FileDescription", NAME),
                vi.StringStruct("ProductName", NAME),
                vi.StringStruct("InternalName", NAME),
                vi.StringStruct("OriginalFilename", f"{NAME}.exe"),
                vi.StringStruct("FileVersion", "1.0.0"),
                vi.StringStruct("ProductVersion", "1.0.0"),
            ])]),
            vi.VarFileInfo([vi.VarStruct("Translation", [0x0407, 1200])]),
        ],
    )
    vi.write_version_info_to_executable(EXE, info)
    print(f"Erstellt: {EXE}")


if __name__ == "__main__":
    main()
