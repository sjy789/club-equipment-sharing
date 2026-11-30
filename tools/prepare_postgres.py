"""Project-local PostgreSQL binaries. Never installs a Windows service."""
from pathlib import Path
import hashlib
import urllib.request
import zipfile

root = Path(__file__).resolve().parent.parent / ".local"
root.mkdir(exist_ok=True)
archive = root / "postgresql-17.zip"
url = "https://get.enterprisedb.com/postgresql/postgresql-17.12-2-windows-x64-binaries.zip"
expected = "520c8c6f19abb3b31fa83ec5e486e2f769eedd7593d94e60a7cda8a5bfb4df91"
if not archive.exists():
    print("Downloading official PostgreSQL 17.12 binaries...", flush=True)
    urllib.request.urlretrieve(url, archive)
if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
    raise RuntimeError("PostgreSQL archive checksum mismatch")
if not (root / "pgsql" / "bin" / "postgres.exe").exists():
    with zipfile.ZipFile(archive) as bundle:
        for entry in bundle.infolist():
            if entry.filename.startswith(("pgsql/bin/", "pgsql/lib/", "pgsql/share/")):
                bundle.extract(entry, root)
print("Verified PostgreSQL binaries are ready in .local/pgsql.", flush=True)
