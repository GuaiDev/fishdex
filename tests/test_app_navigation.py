"""Beta navigation (PLAN P3.6): five tabs, Account in the header, no iframe, and the Vercel build
still ships Leaflet and the Fraunces font the app links to."""

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
VENDOR = Path("design/lavish/map-assets/vendor")


def _screens() -> list[tuple[str, str]]:
    src = (APP / "js" / "main.js").read_text()
    block = src[src.index("const SCREENS = [") : src.index("];", src.index("const SCREENS = ["))]
    return re.findall(r"id: '(\w+)', label: '([^']+)'", block)


def test_tabs_are_map_log_trips_dex_coach_in_order():
    visible = [label for id_, label in _screens() if id_ != "attributions"]
    assert visible == ["Map", "Log", "Trips", "Dex", "Coach"]


def test_account_is_a_header_entry_not_a_tab():
    ids = [id_ for id_, _ in _screens()]
    assert "account" not in ids  # added separately as headerOnly
    assert (
        "SCREENS.push({ id: 'account', label: 'Account', headerOnly: true });"
        in (APP / "js" / "main.js").read_text()
    )


def test_sample_tabs_are_gone():
    ids = [id_ for id_, _ in _screens()]
    assert "anglers" not in ids and "theme" not in ids


def test_app_embeds_no_iframe_and_loads_no_lavish_mockup():
    for path in APP.rglob("*"):
        if path.suffix not in {".js", ".html", ".css"}:
            continue
        text = path.read_text()
        assert "<iframe" not in text and "iframe'" not in text, path
        assert not re.search(r"design/lavish/[^'\" )]*\.html", text), path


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
