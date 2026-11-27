"""Build the portable GUI using PyInstaller and the local Windows Python runtime."""

import argparse
from importlib import metadata
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    folder = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-folder", type=Path, default=folder / "dist")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Build the Windows executable on Windows.")
    try:
        installer = metadata.distribution("pyinstaller")
    except metadata.PackageNotFoundError:
        parser.error("Install PyInstaller in this Python environment before building.")
    base = Path(sys.base_prefix)
    notices = [base / "LICENSE.txt", *sorted((base / "tcl").glob("tk*/license.terms"))]
    notices.extend(installer.locate_file(f) for f in installer.files or () if f.name == "COPYING.txt")
    with tempfile.TemporaryDirectory(prefix="model-archive-build-") as work:
        cmd = [
            sys.executable, "-m", "PyInstaller", "--onefile", "--windowed", "--noupx",
            "--name", "Model Archive Downloader", "--distpath", str(args.output_folder.resolve()),
            "--workpath", str(Path(work) / "build"), "--specpath", work,
            "--add-data", f"{folder / 'catalog.json'}:.",
        ]
        for notice in notices:
            cmd.extend(["--add-data", f"{notice}:licenses"])
        cmd.append(str(folder / "windows_app.py"))
        subprocess.run(cmd, cwd=folder, check=True)


if __name__ == "__main__":
    main()
