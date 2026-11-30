"""Generate local secrets once, preserving every existing configuration value."""
from pathlib import Path
import secrets

root = Path(__file__).resolve().parent.parent
path = root / ".env"
old = path.read_text(encoding="utf-8") if path.exists() else ""
existing = {line.split("=", 1)[0]: line.split("=", 1)[1] for line in old.splitlines() if "=" in line and not line.startswith("#")}
key_file = root / ".local" / "secret_key"
defaults = {"DJANGO_SECRET_KEY": key_file.read_text(encoding="utf-8").strip() if key_file.exists() else secrets.token_urlsafe(50),
            "POSTGRES_PASSWORD": secrets.token_urlsafe(30), "DJANGO_ALLOWED_HOSTS": "localhost,127.0.0.1,[::1]",
            "SEED_DEMO": "1", "CLUB_PORT": "8000", "CLUB_BIND_ADDRESS": "127.0.0.1"}
lines = old.splitlines()
for key, value in defaults.items():
    if not existing.get(key):
        lines = [line for line in lines if not line.startswith(key + "=")]
        lines.append(f"{key}={value}")
for index, line in enumerate(lines):
    if line.startswith("DJANGO_SECRET_KEY="):
        value = line.split("=", 1)[1].strip().strip("\"'")
        if "'" not in value:
            # Single quoting prevents Docker Compose from interpreting $ in an
            # existing Django development key as an environment substitution.
            lines[index] = "DJANGO_SECRET_KEY='" + value + "'"
path.write_text("\n".join(lines) + "\n", encoding="utf-8")
print("Local configuration initialized. Existing values were preserved; secrets were not printed.")
