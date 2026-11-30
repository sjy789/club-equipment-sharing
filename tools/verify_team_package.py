"""Test a clean source package with cached dependencies and official binaries.

Creates an independent PostgreSQL cluster; removes only its temporary checkout.
The original data, credentials, media and running services are never copied.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile

ROOT = Path(__file__).resolve().parent.parent
ARCHIVE = ROOT / "deliverables" / "clubshare-source.zip"
SOURCE_BINARIES = ROOT / ".local" / "pgsql"
SOURCE_DATABASE_ARCHIVE = ROOT / ".local" / "postgresql-17.zip"
if not ARCHIVE.exists() or not SOURCE_BINARIES.exists() or not SOURCE_DATABASE_ARCHIVE.exists():
    raise RuntimeError("Prepare the source package and verified local PostgreSQL cache first.")
temporary = ROOT / ".local" / ("team-check-" + uuid.uuid4().hex)
temporary.mkdir(parents=True)
checkout = temporary / "clubshare"
alias = Path(tempfile.gettempdir()) / ("clubshare-postgres-" + hashlib.sha256(str(checkout).casefold().encode()).hexdigest()[:12])
report = {"checks": []}
environment = {key: value for key, value in os.environ.items()
               if not key.startswith(("DJANGO_", "CLUB_", "POSTGRES_")) and key not in {"DATABASE_URL", "PYTHONPATH", "TEAM_VERIFY_PASSWORD"}}
environment["PYTHONIOENCODING"] = "utf-8"


def run(arguments, extra_env=None, timeout=90):
    # PostgreSQL's Windows launcher can retain inherited standard handles after
    # its parent exits. Files avoid waiting for EOF on a live server's pipe.
    key = uuid.uuid4().hex
    stdout_path, stderr_path = temporary / (key + ".out"), temporary / (key + ".err")
    with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open("w", encoding="utf-8") as stderr:
        result = subprocess.run([sys.executable, *arguments], cwd=checkout,
            env={**environment, **(extra_env or {})}, stdout=stdout, stderr=stderr, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"Clean startup check failed in {arguments[0]}: {stderr_path.read_text(encoding='utf-8', errors='replace')[-1600:]}")
    return stdout_path.read_text(encoding="utf-8", errors="replace")


try:
    with zipfile.ZipFile(ARCHIVE) as bundle:
        for entry in bundle.infolist():
            if not (temporary / entry.filename).resolve().is_relative_to(temporary.resolve()):
                raise RuntimeError("Invalid source extraction path.")
        bundle.extractall(temporary)
    manifest = json.loads((checkout / "SOURCE-MANIFEST.json").read_text(encoding="utf-8"))
    for filename, digest in manifest.items():
        path = checkout / filename
        assert path.resolve().is_relative_to(checkout.resolve())
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    assert not (checkout / ".env").exists()
    assert not (checkout / ".local").exists()
    assert not (checkout / "media").exists()
    report["checks"].append("Source checksums match; no local credentials, database or media included")
    run(["tools/init_env.py"])
    generated = (checkout / ".env").read_text(encoding="utf-8")
    assert "DJANGO_SECRET_KEY=" in generated and "DATABASE_URL=" not in generated
    report["checks"].append("Fresh checkout generates independent private configuration")
    local = checkout / ".local"
    local.mkdir(exist_ok=True)
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(local / "pgsql"), str(SOURCE_BINARIES)], check=True, capture_output=True)
    os.link(SOURCE_DATABASE_ARCHIVE, local / "postgresql-17.zip")
    run(["tools/prepare_postgres.py"])
    run(["tools/start_postgres.py"])
    assert (local / "pgdata" / "PG_VERSION").exists()
    assert int((local / "postgres_port").read_text(encoding="ascii")) != 55432
    report["checks"].append("Independent PostgreSQL starts beside the original project on another port")
    run(["manage.py", "migrate", "--noinput"])
    run(["manage.py", "check"])
    seed = run(["manage.py", "seed_club"])
    match = re.search(r"^student: ([A-Za-z0-9_-]+)$", seed, re.MULTILINE)
    assert match, "Fresh member credentials should be generated"
    run(["manage.py", "collectstatic", "--noinput"])
    report["checks"].append("Fresh database migrations, demo data and static collection succeed")
    code = (
        "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings'); "
        "import django; django.setup(); from django.test import Client; "
        "from club.models import Item,Booking,Photo; "
        "assert Item.objects.count()==20 and Booking.objects.count()==8; "
        "assert Photo.objects.count()>=4; browser=Client(HTTP_HOST='localhost'); "
        "result=browser.post('/auth/login/',{'username':'student','password':os.environ['TEAM_VERIFY_PASSWORD']},HTTP_ACCEPT='application/json'); "
        "assert result.status_code==200 and browser.session.get('_auth_user_id'); "
        "assert browser.get('/workspace/').status_code==200; "
        "assert browser.get('/items/').status_code==200; "
        "print('Fresh credentials authenticate and actual pages render.')"
    )
    run(["-c", code], {"TEAM_VERIFY_PASSWORD": match.group(1)})
    report["checks"].append("New account logs in; 20 items, 8 bookings and independent demo photos exist")
    again = run(["manage.py", "seed_club"])
    assert "student: already exists; password unchanged." in again
    report["checks"].append("Repeated initialization preserves credentials and demo records")
    report["passed"] = True
finally:
    data = checkout / ".local" / "pgdata"
    if data.exists() and (data / "postmaster.pid").exists():
        assert data.resolve().is_relative_to(temporary.resolve())
        pid_data = (data / "postmaster.pid").read_text(encoding="utf-8").splitlines()[1]
        assert Path(pid_data).resolve() == data.resolve()
        subprocess.run([str(alias / "pgsql" / "bin" / "pg_ctl.exe"), "-D", str(alias / "pgdata"), "-w", "stop", "-m", "fast"],
                       check=True, capture_output=True, timeout=30)
    binary_link = checkout / ".local" / "pgsql"
    if binary_link.is_junction():
        assert binary_link.resolve() == SOURCE_BINARIES.resolve()
        os.rmdir(binary_link)
    if alias.is_junction():
        assert alias.resolve() == (checkout / ".local").resolve()
        os.rmdir(alias)
    assert temporary.resolve().parent == (ROOT / ".local").resolve()
    assert temporary.name.startswith("team-check-")
    shutil.rmtree(temporary)
    assert (SOURCE_BINARIES / "bin" / "postgres.exe").exists()
    output = ROOT / "artifacts" / "team-package-results.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
