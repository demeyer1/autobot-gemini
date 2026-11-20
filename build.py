"""Build the distributable ZIP from an explicit list of portable source files."""
import hashlib
import os
from pathlib import Path
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
FILES = ("CHATGPT-SETUP.md", "dependencies.rb", "harness.rb", "install.sh", "live-smoke.rb")
NAME = "autobot-gemini.zip"


def build():
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        archive = Path(tmp) / NAME
        with zipfile.ZipFile(archive, "w") as out:
            for filename in FILES:
                path = ROOT / filename
                if path.is_symlink() or not path.is_file():
                    raise ValueError(f"Expected a regular source file: {filename}")
                info = zipfile.ZipInfo(f"autobot-gemini/{filename}", (1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                mode = 0o100755 if filename == "install.sh" else 0o100644
                info.external_attr = mode << 16
                out.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED,
                             compresslevel=9)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        sums = Path(tmp) / "SHA256SUMS"
        sums.write_text(f"{digest}  {NAME}\n", encoding="ascii")
        os.replace(archive, ROOT / NAME)
        os.replace(sums, ROOT / sums.name)
        print(f"{digest}  {NAME}")


if __name__ == "__main__":
    build()
