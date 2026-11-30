"""Local convenience runner; production uses a separate Compose worker."""
import logging
import threading
from serve import application, serve
from django.db import close_old_connections, connections
from club.jobs import process_jobs

stop = threading.Event()


def work():
    try:
        while not stop.is_set():
            try:
                close_old_connections()
                process_jobs()
            except Exception:
                logging.exception("Local background worker cycle failed")
            stop.wait(15)
    finally:
        connections.close_all()


if __name__ == "__main__":
    worker = threading.Thread(target=work, name="clubshare-worker", daemon=True)
    worker.start()
    print("CLUBSHARE: http://127.0.0.1:8000 (background scheduling enabled)", flush=True)
    try:
        serve(application, host="127.0.0.1", port=8000, threads=8)
    finally:
        stop.set()
        worker.join(timeout=10)
