from django.core.management.base import BaseCommand
from club.jobs import process_jobs


class Command(BaseCommand):
    help = "Run one idempotent scheduling/outbox cycle."

    def handle(self, *args, **options):
        self.stdout.write(f"Processed {process_jobs()} durable tasks.")
