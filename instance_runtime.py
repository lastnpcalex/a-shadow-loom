"""Entry point for named instances: code is shared, writable cwd is private."""
import os
from pathlib import Path
import runpy


if __name__ == "__main__":
    root = Path(os.environ["LOOM_DATA_ROOT"]).resolve(strict=True)
    os.chdir(root)
    runpy.run_path(str(Path(__file__).with_name("server.py")), run_name="__main__")
