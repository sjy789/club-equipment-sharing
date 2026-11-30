import hashlib
import json
from datetime import datetime, timezone
from django.db import migrations


def normalize(apps, schema_editor):
    Booking = apps.get_model("club", "Booking")
    for booking in Booking.objects.all().iterator():
        merged = {}
        for value in booking.requirements:
            value = value.copy()
            value["models"] = sorted(set(m.casefold() for m in value.get("models", [])))
            value["substitute"] = bool(value.get("item") and value.get("substitute"))
            key = json.dumps({k: v for k, v in value.items() if k != "quantity"}, sort_keys=True)
            if key in merged:
                merged[key]["quantity"] += value["quantity"]
            else:
                merged[key] = value
        requirements = [merged[key] for key in sorted(merged)]
        windows = [{key: datetime.fromisoformat(window[key]).astimezone(timezone.utc).isoformat() for key in ("start", "end")} for window in booking.windows]
        windows = list({(w["start"], w["end"]): w for w in windows}.values())
        windows.sort(key=lambda w: w["start"])
        data = {"requirements": requirements, "windows": windows, "duration_minutes": booking.duration_minutes}
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        booking.requirements, booking.windows, booking.fingerprint = requirements, windows, fingerprint
        booking.save(update_fields=["requirements", "windows", "fingerprint"])


class Migration(migrations.Migration):
    dependencies = [("club", "0003_item_version_loan_loan_return_after_checkout")]
    operations = [migrations.RunPython(normalize, migrations.RunPython.noop)]
