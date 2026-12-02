"""Publish the website (site/) to Vercel, and check that what is online is what is here.

    python tools/site_deploy.py          # build en/ and es/, publish, verify
    python tools/site_deploy.py --check  # only compare the live pages with the local ones

tools/release.py runs it after a release is on GitHub, so the site never announces a version
people cannot download yet. Between releases, run it by hand for changes to the site alone.
"""
import argparse
import hashlib
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
URL = "https://refrata.vercel.app"
PAGES = {"/": "index.html", "/en/": "en/index.html", "/es/": "es/index.html", "/main.js": "main.js", "/styles.css": "styles.css"}


def _digest(data: bytes) -> str:
    # line endings may differ between the working tree and what was uploaded
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def live_matches(tries: int = 6) -> list[str]:
    """The pages that differ online from here ([] when all match). Vercel may take a moment."""
    bad = []
    for attempt in range(tries):
        bad = []
        for path, local in PAGES.items():
            try:
                req = urllib.request.Request(f"{URL}{path}?v={int(time.time())}", headers={"Cache-Control": "no-cache"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    online = r.read()
            except Exception as exc:   # noqa: BLE001 (network: report, do not crash)
                bad.append(f"{path} ({exc})")
                continue
            if _digest(online) != _digest((SITE / local).read_bytes()):
                bad.append(path)
        if not bad:
            return []
        time.sleep(5 * (attempt + 1))
    return bad


def deploy() -> bool:
    print("== site: en/ e es/ a partir da página em português", flush=True)
    if subprocess.run([sys.executable, str(ROOT / "tools" / "site_i18n.py")], cwd=str(ROOT)).returncode:
        print("site: a geração das traduções falhou; o site não foi publicado", flush=True)
        return False
    print("== site: publicando na Vercel", flush=True)
    vercel = "vercel.cmd" if sys.platform == "win32" else "vercel"
    r = subprocess.run([vercel, "--prod", "--yes"], cwd=str(SITE), capture_output=True, text=True,
                       encoding="utf8", errors="replace")
    if r.returncode:
        print("site: a Vercel recusou a publicação:\n" + (r.stderr or r.stdout)[-1500:], flush=True)
        return False
    bad = live_matches()
    if bad:
        print("site: publicado, mas o que está no ar difere do local: " + ", ".join(bad), flush=True)
        return False
    print(f"site: no ar e conferido ({URL})", flush=True)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if a.check:
        bad = live_matches(tries=1)
        print("igual ao local" if not bad else "diferente: " + ", ".join(bad))
        sys.exit(1 if bad else 0)
    sys.exit(0 if deploy() else 1)


if __name__ == "__main__":
    main()
