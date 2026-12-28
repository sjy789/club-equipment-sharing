"""Restore to an isolated random database, verify it, remove only that database."""
from pathlib import Path
import hashlib
import os
import secrets
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from django.conf import settings
from django.core.management import call_command
from club.models import Item, ItemPhoto, Loan, Photo, SharingWindow, TrustEntry
from accounts.models import User
import psycopg
from psycopg import sql

database = settings.DATABASES["default"]
test_name = "clubshare_restorecheck_" + secrets.token_hex(5)
assert test_name.startswith("clubshare_restorecheck_") and test_name != database["NAME"]
archive_path = ROOT / ".local" / "backups" / (test_name + ".zip")
call_command("backup_data", output=str(archive_path))
binary = ROOT / ".local" / "pgsql" / "bin" / "pg_restore.exe"
environment = {**os.environ, "PGPASSWORD": database["PASSWORD"]}
expected = {"accounts_user": User.objects.count(), "club_item": Item.objects.count(), "club_loan": Loan.objects.count(), "club_photo": Photo.objects.count()}
expected["club_sharingwindow"] = SharingWindow.objects.count()
expected["club_itemphoto"] = ItemPhoto.objects.count()
expected["club_item_favorites"] = Item.favorites.through.objects.count()
expected["club_trustentry"] = TrustEntry.objects.count()
connection_info = dict(host=database["HOST"], port=database["PORT"], user=database["USER"], password=database["PASSWORD"])
with psycopg.connect(**connection_info, dbname="postgres", autocommit=True) as control:
    control.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(test_name)))
    try:
        with tempfile.TemporaryDirectory(prefix="clubshare-restorecheck-") as temporary:
            dump = Path(temporary) / "database.dump"
            with zipfile.ZipFile(archive_path) as archive:
                dump.write_bytes(archive.read("database.dump"))
                images = [photo.image for photo in Photo.objects.all()]
                images.extend(item.cover for item in Item.objects.exclude(cover=""))
                images.extend(photo.image for photo in ItemPhoto.objects.all())
                for image in images:
                    with image.open("rb") as source:
                        original = source.read()
                    restored = archive.read("media/" + image.name)
                    assert hashlib.sha256(original).digest() == hashlib.sha256(restored).digest()
            subprocess.run([str(binary), "-h", database["HOST"], "-p", str(database["PORT"]), "-U", database["USER"],
                "-d", test_name, "--no-owner", "--exit-on-error", str(dump)], env=environment, check=True, capture_output=True)
        with psycopg.connect(**connection_info, dbname=test_name) as restored:
            for table, count in expected.items():
                actual = restored.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(table))).fetchone()[0]
                assert actual == count, (table, actual, count)
        print("Backup and isolated restore verified: core counts and all referenced photo hashes match.")
    finally:
        control.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(test_name)))
