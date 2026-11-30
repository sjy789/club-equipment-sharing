"""Validate real production settings without printing or changing secrets."""
from pathlib import Path
import os
import subprocess
import sys

root = Path(__file__).resolve().parent.parent
environment = {**os.environ, "DJANGO_DEBUG": "0", "DJANGO_SECURE_COOKIES": "1", "DJANGO_SSL_REDIRECT": "1",
               "DJANGO_HSTS_SECONDS": "31536000"}
subprocess.run([sys.executable, "manage.py", "check", "--deploy", "--fail-level", "WARNING"], cwd=root, env=environment, check=True)
