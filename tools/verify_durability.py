from pathlib import Path
import hashlib
import json
import os
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from club.models import Booking, Item, Loan, Photo

state = {"items": Item.objects.count(), "bookings": Booking.objects.count(), "loans": Loan.objects.count(), "photos": {}}
for photo in Photo.objects.all():
    with photo.image.open("rb") as file:
        state["photos"][str(photo.pk)] = hashlib.sha256(file.read()).hexdigest()
target = ROOT / "artifacts" / "durability.json"
target.parent.mkdir(exist_ok=True)
if "--snapshot" in sys.argv:
    target.write_text(json.dumps(state, indent=2), encoding="utf-8")
    print("Core data and private-photo hash snapshot saved.")
else:
    assert state == json.loads(target.read_text(encoding="utf-8"))
    print("Service restart durability verified: all core counts and private photo hashes unchanged.")
