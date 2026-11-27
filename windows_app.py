"""Entry point for the portable Windows executable and its download worker."""

from pathlib import Path
import sys


def main():
    if sys.argv[1:2] == ["--worker"]:
        import downloader
        return downloader.main(sys.argv[2:])

    import gui
    beside_app = Path(sys.executable).resolve().parent / "Model Archive"
    destination = beside_app if (beside_app / "models").is_dir() else None
    return gui.main(initial_destination=destination)


if __name__ == "__main__":
    raise SystemExit(main())
