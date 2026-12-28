"""The "O with baton" mark (variant L): app mark, favicons and loading animation.

The generated SVG is the contract shared by the .icns pipeline, the dashboard and
the presentation. These tests pin the geometry and the loading-state wiring so a
later regeneration cannot silently fall back to the old waveform or the old
ring-and-line concept.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARK_SVG_PATHS = (
    ROOT / "dashboard" / "assets" / "oncue-mark.svg",
    ROOT / "presentation" / "assets" / "oncue-mark.svg",
)
PAGES = (
    ROOT / "dashboard" / "index.html",
    ROOT / "dashboard" / "recorder.html",
    ROOT / "dashboard" / "library.html",
    ROOT / "dashboard" / "wizard" / "index.html",
)
LOADER_CSS = ROOT / "dashboard" / "css" / "oncue-loader.css"
BRAND_DIRS = (ROOT / "dashboard", ROOT / "presentation", ROOT / "demo")
BRAND_SUFFIXES = {".html", ".css", ".js", ".svg"}
_ICON_LINK = re.compile(r"<link\b[^>]*\brel=\"icon\"[^>]*>", re.IGNORECASE)


def _generator():
    spec = importlib.util.spec_from_file_location(
        "generate_icon", ROOT / "scripts" / "launcher" / "icon" / "generate_icon.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_generator_emits_the_committed_svg_verbatim() -> None:
    generator = _generator()
    svg = generator.build_svg()
    for path in MARK_SVG_PATHS:
        assert path.read_text(encoding="utf-8") == svg, path


def test_mark_geometry_and_colours_match_variant_l() -> None:
    svg = MARK_SVG_PATHS[0].read_text(encoding="utf-8")
    assert 'viewBox="0 0 64 64"' in svg
    assert '<rect x="2" y="2" width="60" height="60" rx="14" fill="#14171f" />' in svg
    assert '<circle cx="26" cy="26" r="14" fill="none" stroke="#f5f5f4" stroke-width="5" />' in svg
    assert '<circle cx="26" cy="26" r="2.75" fill="#f5f5f4" />' in svg
    assert '<polygon points="24.06,27.94 47.97,49.03 49.03,47.97 27.94,24.06" fill="#f5f5f4" />' in svg
    assert '<circle cx="50.20" cy="50.20" r="3.9" fill="#ef4444" />' in svg


def test_small_raster_sizes_thicken_only_the_baton() -> None:
    generator = _generator()
    start16, tip16 = generator.baton_widths_for(16)
    start32, tip32 = generator.baton_widths_for(32)
    start1024, tip1024 = generator.baton_widths_for(1024)
    assert start16 > start32 > generator.BATON_START_WIDTH
    assert tip16 > tip32 > generator.BATON_TIP_WIDTH
    assert (start1024, tip1024) == (generator.BATON_START_WIDTH, generator.BATON_TIP_WIDTH)


def test_each_page_has_exactly_one_svg_favicon() -> None:
    for page in PAGES:
        html = page.read_text(encoding="utf-8")
        links = _ICON_LINK.findall(html)
        assert len(links) == 1, f"{page}: expected one favicon, found {links}"
        assert 'type="image/svg+xml"' in links[0], page
        assert "oncue-mark.svg" in links[0], page


def test_loading_pages_share_one_loader_stylesheet_and_mark() -> None:
    for page in PAGES:
        html = page.read_text(encoding="utf-8")
        assert "oncue-loader.css" in html, f"{page}: loader stylesheet not linked"
        assert "oncue-loader" in html, f"{page}: loading state does not use the mark"


def test_loader_beats_a_4_4_bar_and_respects_reduced_motion() -> None:
    css = LOADER_CSS.read_text(encoding="utf-8")
    assert "transform-origin: 26px 26px;" in css
    assert "transform-origin: 50.2px 50.2px;" in css
    assert "animation: oncue-baton-beat 2.2s ease-in-out infinite;" in css
    assert "animation: oncue-dot-pulse 2.2s ease-in-out infinite;" in css
    for percentage, angle in (("18%", "13deg"), ("40%", "-8deg"), ("62%", "9deg"), ("82%", "-11deg")):
        assert re.search(rf"{percentage}\s*\{{\s*transform: rotate\({angle}\);", css), (percentage, angle)
    assert re.search(r"18%\s*\{\s*transform: scale\(1\.45\);", css)
    assert "@media (prefers-reduced-motion: reduce)" in css
    reduced = css.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert ".oncue-loader-baton" in reduced and ".oncue-loader-dot" in reduced
    assert "animation: none;" in reduced


def test_no_brand_file_keeps_the_old_ring_and_baton_geometry() -> None:
    """The old concept put the ring at (29,36) with a line baton from (24,41)."""
    offenders = []
    for base in BRAND_DIRS:
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix not in BRAND_SUFFIXES:
                continue
            text = path.read_text(encoding="utf-8")
            if 'cx="29"' in text and 'cy="36"' in text:
                offenders.append(f"{path.relative_to(ROOT)}: old ring centre (29,36)")
            if 'x1="24"' in text and 'y1="41"' in text:
                offenders.append(f"{path.relative_to(ROOT)}: old baton line (24,41)")
    assert not offenders, "\n".join(offenders)
