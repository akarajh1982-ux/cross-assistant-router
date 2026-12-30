"""Build the offline skill ZIP from an explicit five-file allowlist."""
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
SKILL = ROOT / ".agents/skills/route-assistant"
FILES = ("SKILL.md", "references/connections.md", "references/routing.md",
         "references/collaboration.md", "scripts/route.py")
ARCHIVE = ROOT / "route-assistant.zip"


def read_files(base, names):
    contents = {}
    for name in names:
        path = base / name
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or path.resolve(strict=True) != path):
            raise ValueError("Expected a regular, unlinked source file " + name)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
            current = os.fstat(source.fileno())
            if not os.path.samestat(before, current) or current.st_nlink != 1:
                raise ValueError("Source changed while opening " + name)
            contents[name] = source.read()
    return contents


def _check_output(path, default):
    if path.suffix.lower() != ".zip" or path.is_symlink():
        raise ValueError("Choose a regular ZIP output path.")
    if path.exists():
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Refusing linked or non-regular output.")
        if path.is_relative_to(ROOT) and path != default:
            raise ValueError("Refusing to replace a project file.")


def write_archive(contents, default, output=None, *, executable=None):
    path = Path(output) if output is not None else default
    path = path.parent.resolve(strict=True) / path.name
    _check_output(path, default)
    # Never open a prior release for writing. Replace it only after closing a complete ZIP.
    with NamedTemporaryFile(dir=path.parent, prefix=".release-", delete=False) as handle:
        temp = Path(handle.name)
        try:
            with ZipFile(handle, "w", compression=ZIP_DEFLATED) as archive:
                for name, data in contents.items():
                    info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                    info.create_system = 3
                    info.external_attr = (0o100755 if name == executable else 0o100644) << 16
                    archive.writestr(info, data, compress_type=ZIP_DEFLATED)
            handle.close()
            _check_output(path, default)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return path


def build(output=None):
    contents = {"route-assistant/" + name: data for name, data in read_files(SKILL, FILES).items()}
    return write_archive(contents, ARCHIVE, output)


if __name__ == "__main__":
    print(build().name)
