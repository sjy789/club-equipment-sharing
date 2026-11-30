from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import zipfile
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone


class Command(BaseCommand):
    help = "Back up PostgreSQL plus private media to a local ZIP without printing credentials."

    def add_arguments(self, parser):
        parser.add_argument("--output", default="")

    def handle(self, *args, **options):
        database = settings.DATABASES["default"]
        if database["ENGINE"] != "django.db.backends.postgresql":
            raise CommandError("PostgreSQL backup required.")
        binary = shutil.which("pg_dump")
        local = settings.BASE_DIR / ".local" / "pgsql" / "bin" / "pg_dump.exe"
        if not binary and local.exists():
            binary = str(local)
        if not binary:
            raise CommandError("Install the matching PostgreSQL client tools or use the documented Docker backup commands.")
        output = Path(options["output"]) if options["output"] else settings.BASE_DIR / ".local" / "backups" / f"clubshare-{timezone.localtime():%Y%m%d-%H%M%S}.zip"
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists():
            raise CommandError("Output already exists; refusing to overwrite a previous backup.")
        environment = {**os.environ, "PGPASSWORD": database["PASSWORD"]}
        with tempfile.TemporaryDirectory(prefix="clubshare-backup-") as temporary:
            dump = Path(temporary) / "database.dump"
            with dump.open("wb") as target:
                subprocess.run([binary, "-h", database["HOST"], "-p", str(database["PORT"]), "-U", database["USER"], "-Fc", database["NAME"]],
                               stdout=target, stderr=subprocess.PIPE, env=environment, check=True)
            with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.write(dump, "database.dump")
                media_root = Path(settings.MEDIA_ROOT).resolve()
                if media_root.exists():
                    for photo in media_root.rglob("*"):
                        if photo.is_file() and photo.resolve().is_relative_to(media_root):
                            archive.write(photo, "media/" + photo.relative_to(media_root).as_posix())
        self.stdout.write(f"Backup created: {output}")
