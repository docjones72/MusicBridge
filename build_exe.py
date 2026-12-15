"""Build SpotifyBridgeCompanion.exe (run this on Windows).

Usage, from the folder that holds this file and SpotifyBridgeCompanion.py:
    python build_exe.py            one file:  dist\\SpotifyBridgeCompanion.exe
    python build_exe.py --onedir   a folder:  dist\\onedir\\SpotifyBridgeCompanion\\

It needs the same Python you use to run the app, with its packages installed
(pip install -r requirements.txt). PyInstaller is installed for you if it is missing.
The folder build starts faster and lets every file be code-signed on its own.
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = "SpotifyBridgeCompanion.py"
ICON = "SpotifyBridge.ico"
NAME = "SpotifyBridgeCompanion"


def read_version():
    with open(os.path.join(HERE, SCRIPT), encoding="utf-8") as f:
        m = re.search(r'^APP_VERSION\s*=\s*"([0-9.]+)"', f.read(), re.M)
    if not m:
        sys.exit("Could not find APP_VERSION in " + SCRIPT)
    return m.group(1)


def write_version_file(version):
    parts = (version.split(".") + ["0", "0", "0", "0"])[:4]
    tup = ", ".join(str(int(p)) for p in parts)
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({tup}),
    prodvers=({tup}),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName', 'Docjones72'),
        StringStruct('FileDescription', 'SpotifyBridge Companion'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('InternalName', '{NAME}'),
        StringStruct('OriginalFilename', '{NAME}.exe'),
        StringStruct('ProductName', 'SpotifyBridge'),
        StringStruct('ProductVersion', '{version}')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    path = os.path.join(HERE, "version_info.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def main():
    if os.name != "nt":
        sys.exit("This builds a Windows .exe, so run it on Windows.")
    os.chdir(HERE)
    version = read_version()
    print(f"Building {NAME}.exe v{version} ...")
    version_file = write_version_file(version)

    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller"])

    onedir = "--onedir" in sys.argv[1:]
    layout = ["--onedir", "--distpath", os.path.join("dist", "onedir")] if onedir else ["--onefile"]

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        *layout, "--noconsole",
        "--name", NAME,
        "--icon", ICON,
        "--version-file", version_file,
        "--add-data", f"{ICON};.",
        "--collect-all", "winsdk",
        SCRIPT,
    ]
    subprocess.check_call(cmd)
    if onedir:
        print("\nDone: " + os.path.join(HERE, "dist", "onedir", NAME, NAME + ".exe"))
    else:
        print("\nDone: " + os.path.join(HERE, "dist", NAME + ".exe"))


if __name__ == "__main__":
    main()
