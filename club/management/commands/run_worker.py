import signal
import time
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from club.jobs import process_jobs


class Command(BaseCommand):
    help = "Continuously run scheduling and durable notification delivery."

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=int, default=15)

    def handle(self, *args, **options):
        self.running = True
        def stop(*_):
            self.running = False
        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        self.stdout.write("Club worker started.")
        while self.running:
            try:
                close_old_connections()
                count = process_jobs()
                if count:
                    self.stdout.write(f"Processed {count} tasks.")
            except Exception as error:
                self.stderr.write(f"Worker cycle failed: {type(error).__name__}: {error}")
            for _ in range(max(1, options["interval"])):
                if not self.running:
                    break
                time.sleep(1)
