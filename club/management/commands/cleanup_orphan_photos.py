from pathlib import Path
from itertools import chain
from datetime import timedelta
from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone
from club.models import Item, ItemPhoto, Photo, UrgentEvidence


class Command(BaseCommand):
    help = "Report orphan image files older than 24h; --apply removes only verified private-media paths."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        root = Path(settings.MEDIA_ROOT).resolve()
        referenced = set(Photo.objects.values_list("image", flat=True))
        referenced.update(UrgentEvidence.objects.values_list("image", flat=True))
        referenced.update(Item.objects.values_list("cover", flat=True))
        referenced.update(ItemPhoto.objects.values_list("image", flat=True))
        cutoff = (timezone.now() - timedelta(days=1)).timestamp()
        count = 0
        for path in chain((root / "inspections").glob("*.jpg"), (root / "covers").glob("*.jpg")):
            resolved = path.resolve()
            if resolved.is_relative_to(root) and path.relative_to(root).as_posix() not in referenced and path.stat().st_mtime < cutoff:
                count += 1
                if options["apply"]:
                    resolved.unlink()
        self.stdout.write(f"{'Removed' if options['apply'] else 'Found'} {count} orphan files older than 24 hours.")
