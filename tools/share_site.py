"""Temporary HTTPS sharing of the running club application.

Uses the official cloudflared binary, a production-configured loopback-only
origin in this process, and the existing PostgreSQL/media. No router, database
port or inbound firewall opening is required. Ctrl+C stops this sharing session.
"""
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from prepare_share import prepare

SHARE = ROOT / ".local" / "share"
SESSION = SHARE / "session.json"
LOG = SHARE / "tunnel.log"
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def healthy(port):
    try:
        with direct.open(f"http://127.0.0.1:{port}/health/", timeout=2) as response:
            return response.status == 200 and response.read() == b"ok"
    except (OSError, urllib.error.URLError):
        return False


def save_state(**values):
    temporary = SESSION.with_suffix(".tmp")
    temporary.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(SESSION)


def main():
    SHARE.mkdir(parents=True, exist_ok=True)
    if SESSION.exists():
        old = json.loads(SESSION.read_text(encoding="utf-8"))
        if old.get("running") and healthy(old.get("origin_port", 0)):
            print("An existing sharing session is running:", old["url"], flush=True)
            print("Use stop-share.ps1 before creating a replacement.", flush=True)
            return
    if not healthy(8000):
        raise RuntimeError("Start the local website with start.ps1 before sharing.")
    binary = prepare()
    port, metrics = free_port(), free_port()
    while port == metrics:
        metrics = free_port()
    tunnel, server, server_thread = None, None, None
    state = {"running": False, "pid": os.getpid(), "origin_port": port}
    try:
        with LOG.open("wb") as output:
            args = [str(binary), "tunnel", "--no-autoupdate", "--protocol", "http2", "--edge-ip-version", "4",
                    "--metrics", f"127.0.0.1:{metrics}", "--url", f"http://127.0.0.1:{port}"]
            tunnel = subprocess.Popen(args, cwd=ROOT, stdout=output, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            state["tunnel_pid"] = tunnel.pid
            print("Requesting a temporary HTTPS address...", flush=True)
            deadline = time.monotonic() + 50
            address = None
            while time.monotonic() < deadline:
                text = LOG.read_text(encoding="utf-8", errors="replace")
                urls = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", text)
                address = next((url for url in urls if url != "https://api.trycloudflare.com"), None)
                if address:
                    break
                if tunnel.poll() is not None:
                    raise RuntimeError("Cloudflare exited before creating an address. See .local/share/tunnel.log.")
                time.sleep(.5)
            if not address:
                raise RuntimeError("The current network could not obtain a sharing address within 50 seconds. See .local/share/tunnel.log.")
            hostname = urlsplit(address).hostname
            os.environ.update({
                "DJANGO_SETTINGS_MODULE": "config.settings", "DJANGO_DEBUG": "0",
                "DJANGO_ALLOWED_HOSTS": f"127.0.0.1,localhost,{hostname}",
                "DJANGO_CSRF_TRUSTED_ORIGINS": address,
                "DJANGO_SECURE_COOKIES": "1", "DJANGO_SSL_REDIRECT": "1",
                "DJANGO_TRUST_PROXY": "1", "DJANGO_HSTS_SECONDS": "0",
            })
            from config.wsgi import application
            from waitress import create_server
            server = create_server(application, host="127.0.0.1", port=port, threads=8, map={},
                trusted_proxy="127.0.0.1", trusted_proxy_headers={"x-forwarded-proto"},
                clear_untrusted_proxy_headers=True)
            server_thread = threading.Thread(target=server.run, name="clubshare-share-origin", daemon=True)
            server_thread.start()
            if not healthy(port):
                raise RuntimeError("The production-configured sharing origin failed its database health check.")
            state.update(url=address, running=True, hostname=hostname, metrics_port=metrics)
            save_state(**state)
            print("Sharing address:", address, flush=True)
            print("The site still requires individual member accounts. Keep this computer awake.", flush=True)
            print("Stop sharing with Ctrl+C here, or run .\\stop-share.ps1.", flush=True)
            while tunnel.poll() is None and server_thread.is_alive():
                time.sleep(1)
            if tunnel.returncode:
                raise RuntimeError("Cloudflare connection stopped. See .local/share/tunnel.log.")
    except KeyboardInterrupt:
        print("Stopping the temporary sharing connection...", flush=True)
    finally:
        if tunnel and tunnel.poll() is None:
            tunnel.terminate()
            try:
                tunnel.wait(timeout=5)
            except subprocess.TimeoutExpired:
                tunnel.kill()
                tunnel.wait(timeout=5)
        if server:
            from waitress import wasyncore
            wasyncore.close_all(map=server._map)
            server.task_dispatcher.shutdown(timeout=5)
        if server_thread:
            server_thread.join(timeout=3)
        state["running"] = False
        save_state(**state)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Sharing could not start: {error}", file=sys.stderr, flush=True)
        sys.exit(1)
