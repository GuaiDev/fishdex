"""Beta navigation (PLAN P3.6): the Vercel build still ships Leaflet and the Fraunces font the app
links to. The tab layout is covered by tests/js/navigation.test.mjs."""

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
VENDOR = Path("design/lavish/map-assets/vendor")


def test_vercel_build_still_serves_leaflet_and_the_font(tmp_path):
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "build_vercel.sh", tmp_path / "scripts")
    shutil.copytree(APP, tmp_path / "app", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / VENDOR, tmp_path / VENDOR)
    subprocess.run(
        ["sh", str(tmp_path / "scripts" / "build_vercel.sh")], check=True, capture_output=True
    )

    index = (tmp_path / "dist" / "app" / "index.html").read_text()
    linked = re.findall(r'(?:href|src)="(\.\./design/lavish/[^"]+)"', index)
    assert linked, "index.html should still link Leaflet and the font"
    for rel in linked:
        assert (tmp_path / "dist" / "app" / rel).resolve().is_file(), rel
    fonts = tmp_path / "dist" / VENDOR / "fonts"
    assert list(fonts.glob("*.woff2"))
    assert (tmp_path / "dist" / "app" / "config.js").is_file()
