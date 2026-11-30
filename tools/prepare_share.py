"""Download the official Cloudflare Windows client into the ignored local folder."""
import hashlib
import json
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / ".local" / "cloudflared.exe"
METADATA = ROOT / ".local" / "cloudflared-release.json"


def prepare():
    if TARGET.exists() and METADATA.exists():
        release = json.loads(METADATA.read_text(encoding="utf-8"))
        if hashlib.sha256(TARGET.read_bytes()).hexdigest() == release.get("sha256"):
            return TARGET
        raise RuntimeError("Local Cloudflare binary checksum differs from its verified download.")
    request = urllib.request.Request("https://api.github.com/repos/cloudflare/cloudflared/releases/latest", headers={"User-Agent": "CLUBSHARE-setup"})
    with urllib.request.urlopen(request, timeout=30) as response:
        release = json.load(response)
    asset = next(a for a in release["assets"] if a["name"] == "cloudflared-windows-amd64.exe")
    address = asset["browser_download_url"]
    if not address.startswith("https://github.com/cloudflare/cloudflared/releases/download/"):
        raise RuntimeError("Unexpected download source.")
    expected = asset.get("digest", "")
    if not expected.startswith("sha256:"):
        raise RuntimeError("The official release did not supply a SHA-256 asset digest.")
    TARGET.parent.mkdir(exist_ok=True)
    temporary = TARGET.with_suffix(".download")
    print(f"Downloading official cloudflared {release['tag_name']}...", flush=True)
    urllib.request.urlretrieve(address, temporary)
    digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
    if digest != expected.removeprefix("sha256:"):
        raise RuntimeError("Official Cloudflare binary checksum validation failed.")
    temporary.replace(TARGET)
    METADATA.write_text(json.dumps({"version": release["tag_name"], "sha256": digest, "source": address}, indent=2), encoding="utf-8")
    print("Official client downloaded and SHA-256 verified.", flush=True)
    return TARGET


if __name__ == "__main__":
    print(prepare())
