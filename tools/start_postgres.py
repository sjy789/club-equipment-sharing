"""Start a loopback-only project database and save generated local configuration."""
from pathlib import Path
import hashlib
import os
import secrets
import socket
import subprocess
import tempfile
import psycopg

base = Path(__file__).resolve().parent.parent
local = base / ".local"
local.mkdir(exist_ok=True)
# PostgreSQL's Windows initdb cannot safely round-trip a Chinese install path.
# A temp-directory junction points at the same project-owned data, without moving it.
checkout_key = hashlib.sha256(str(base).casefold().encode("utf-8")).hexdigest()[:12]
alias = Path(tempfile.gettempdir()) / ("clubshare-postgres-" + checkout_key)
if alias.exists() and alias.resolve() == local.resolve():
    local = alias
elif not alias.exists():
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(alias), str(local)], check=True, capture_output=True)
    local = alias
else:
    raise RuntimeError("The temporary PostgreSQL alias belongs to another checkout; no existing path was changed.")
binary = local / "pgsql" / "bin"
data = local / "pgdata"
password_file = local / "postgres_password"
if not password_file.exists():
    password_file.write_text(secrets.token_urlsafe(30), encoding="ascii")
password = password_file.read_text(encoding="ascii").strip()
if not data.exists():
    subprocess.run([str(binary / "initdb.exe"), "-D", str(data), "-U", "clubshare", "--encoding=UTF8", "--locale=C", "--auth=scram-sha-256", "--pwfile", str(password_file)], check=True)
status = subprocess.run([str(binary / "pg_ctl.exe"), "-D", str(data), "status"], capture_output=True)
port_file = local / "postgres_port"
port = int(port_file.read_text(encoding="ascii").strip()) if port_file.exists() else 55432
if status.returncode == 0:
    # Existing clusters, including the original checkout, retain their live port.
    pid_lines = (data / "postmaster.pid").read_text(encoding="utf-8").splitlines()
    port = int(pid_lines[3])
if status.returncode:
    while port < 55532:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", port))
                break
            except OSError:
                port += 1
    if port >= 55532:
        raise RuntimeError("No available local PostgreSQL port in the project range.")
    subprocess.run([str(binary / "pg_ctl.exe"), "-D", str(data), "-l", str(local / "postgres.log"), "-o", f"-p {port} -h 127.0.0.1", "-w", "start"], check=True)
port_file.write_text(str(port), encoding="ascii")
with psycopg.connect(host="127.0.0.1", port=port, user="clubshare", password=password, dbname="postgres", autocommit=True) as connection:
    if not connection.execute("SELECT 1 FROM pg_database WHERE datname='clubshare'").fetchone():
        connection.execute("CREATE DATABASE clubshare")
env_file = base / ".env"
old = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
lines = [line for line in old.splitlines() if not line.startswith("DATABASE_URL=")]
lines.append(f"DATABASE_URL=postgresql://clubshare:{password}@127.0.0.1:{port}/clubshare")
env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"Project PostgreSQL is ready at 127.0.0.1:{port} (generated credentials saved privately).")
