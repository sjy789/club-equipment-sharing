"""Package an allowlisted, credential-free source checkout for teammates."""
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "deliverables" / "clubshare-source.zip"
FOLDERS = {"accounts", "club", "config", "docker", "docs", "static", "templates", "tools"}
FILES = {".dockerignore", ".env.example", ".env.production.example", ".gitignore", "compose.yaml",
         "Dockerfile", "manage.py", "README.md", "requirements.txt", "requirements-dev.txt",
         "start.ps1", "start.cmd", "start-share.ps1", "stop-share.ps1", "VERIFICATION.md"}


def sources():
    result = []
    for name in sorted(FILES):
        path = ROOT / name
        if not path.is_file():
            raise RuntimeError(f"Required source is missing: {name}")
        result.append(path)
    for folder in sorted(FOLDERS):
        for path in sorted((ROOT / folder).rglob("*")):
            relative = path.relative_to(ROOT)
            if path.is_symlink() or "__pycache__" in relative.parts or path.suffix in {".pyc", ".pyo"}:
                continue
            if path.is_file():
                result.append(path)
    return result


def main():
    OUTPUT.parent.mkdir(exist_ok=True)
    selected = sources()
    manifest = {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in selected}
    temporary = OUTPUT.with_suffix(".tmp")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in selected:
            archive.write(path, "clubshare/" + path.relative_to(ROOT).as_posix())
        archive.writestr("clubshare/SOURCE-MANIFEST.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    with zipfile.ZipFile(temporary) as archive:
        if archive.testzip():
            raise RuntimeError("Archive CRC validation failed.")
        for entry in archive.namelist():
            relative = Path(entry).relative_to("clubshare")
            if relative.parts[0] not in FOLDERS | FILES | {"SOURCE-MANIFEST.json"}:
                raise RuntimeError(f"Unexpected file in source package: {entry}")
            if any(part in {".env", ".local", ".venv", "media", "artifacts", "staticfiles", "__pycache__"} for part in relative.parts):
                raise RuntimeError(f"Runtime data must not enter source package: {entry}")
            if relative.suffix in {".sqlite3", ".dump", ".log"}:
                raise RuntimeError(f"Database or log found in source package: {entry}")
            if relative.as_posix() != "SOURCE-MANIFEST.json":
                if hashlib.sha256(archive.read(entry)).hexdigest() != manifest[relative.as_posix()]:
                    raise RuntimeError(f"Source checksum mismatch: {entry}")
    temporary.replace(OUTPUT)
    print(f"Source package: {OUTPUT}")
    print(f"Verified {len(selected)} source files; {OUTPUT.stat().st_size:,} bytes. Runtime data and credentials excluded.")


if __name__ == "__main__":
    main()
