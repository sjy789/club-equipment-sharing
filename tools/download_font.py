"""Fetch the self-hosted, OFL-licensed display font once during development."""
from pathlib import Path
import re
import urllib.request

root = Path(__file__).resolve().parent.parent / "static" / "fonts"
root.mkdir(parents=True, exist_ok=True)
request = urllib.request.Request(
    "https://fonts.googleapis.com/css2?family=Bodoni+Moda:opsz,wght@6..96,900&display=swap",
    headers={"User-Agent": "Mozilla/5.0 Chrome/130.0.0.0 Safari/537.36"},
)
with urllib.request.urlopen(request, timeout=30) as response:
    css = response.read().decode()
urls = re.findall(r"url\((https://[^)]+)\)", css)
with urllib.request.urlopen(urls[-1], timeout=30) as response:
    (root / "bodoni-latin.woff2").write_bytes(response.read())
with urllib.request.urlopen("https://raw.githubusercontent.com/google/fonts/main/ofl/bodonimoda/OFL.txt", timeout=30) as response:
    (root / "OFL.txt").write_bytes(response.read())
print("Bodoni Moda font and OFL license saved locally.")
