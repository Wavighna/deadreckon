"""Run a historical audit against a temporary copy of the pinned Git tree."""
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REV = "6586c0a63dbc9de1da2c0958c5058ec7946d4caa"


def main(args):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        git = ["git", "--no-replace-objects", "-C", str(HERE.parents[1])]
        archive = root / "files.zip"
        try:
            listing = subprocess.check_output([*git, "ls-tree", "-r", REV])
            subprocess.run([*git, "archive", "--format=zip", "-o", str(archive), REV], check=True)
        except subprocess.CalledProcessError:
            sys.exit("Cannot export the pinned tree. Use a full clone containing " + REV)
        (root / "pinned-tree.txt").write_bytes(listing)
        with zipfile.ZipFile(archive) as z:
            z.extractall(root / "snapshot")
        import realcheck
        realcheck.check_inputs(root / "snapshot", root / "pinned-tree.txt")
        import os
        env = dict(os.environ, DEADRECKON_LOG_TREE=str(root))
        script, options = ("test_realcheck.py", []) if args == ["test"] else ("realcheck.py", args)
        return subprocess.call([sys.executable, "-E", "-s", "-B", str(HERE / script), *options], env=env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
