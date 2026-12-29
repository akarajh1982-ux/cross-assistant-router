"""Build the reviewable Claude upload locally. Include only the four public skill files."""
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parent
SKILL = ROOT / ".agents/skills/route-assistant"
FILES = ("SKILL.md", "references/connections.md", "references/routing.md", "scripts/route.py")


def build():
    contents = {}
    for name in FILES:
        path = SKILL / name
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError("Expected a regular skill file: " + name)
        contents[SKILL.name + "/" + name] = path.read_bytes()
    archive = ROOT / (SKILL.name + ".zip")
    if archive.is_symlink():
        raise ValueError("Refusing symlink output")
    with ZipFile(archive, "w") as output:
        for name, data in contents.items():
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            output.writestr(info, data, compress_type=ZIP_DEFLATED)
    print(archive.name)


if __name__ == "__main__":
    build()
