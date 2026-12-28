"""The palette token file: contrast of the named pairs and no leftover navy."""

from __future__ import annotations

import base64
import re
from pathlib import Path

import pytest

CSS = Path(__file__).resolve().parent.parent / "dashboard" / "css"
TOKENS = CSS / "shell-tokens.css"
PAGES = [
    "library.html",
    "recorder.html",
    "index.html",
    "wizard/index.html",
    "first-start.html",
    "settings.html",
    "consent.html",
    "silence.html",
    "bar.html",
    "tester.html",
]
SHEETS = ["app.css", "dashboard.css", "first-start.css", "settings.css", "wizard.css", "oncue-loader.css"]
NAVY = [
    "#0a2463",
    "#0e2d7a",
    "#061845",
    "#f4f8ff",
    "#eef4ff",
    "#4a5e8f",
    "#14306e",
    "#16203f",
    "#3f4a66",
    "#0b1220",
    "#141b2c",
    "#182036",
    "#eaf0ff",
    "#b7c2dd",
    "#7c8aae",
    "#8a93a8",
    "#5a6785",
    "#e5f6ff",
    "10, 36, 99",
    "6, 24, 69",
    "14, 45, 122",
    "2, 8, 28",
    "229, 246, 255",
]
# Each pair gives the light and dark values of one opaque role.
_ROLES = {
    "bg": ("#fffbf4", "#172230"),
    "card": ("#ffffff", "#203043"),
    "soft": ("#f6f1e9", "#293b50"),
    "text": ("#171d25", "#fffbf4"),
    "body": ("#42444a", "#e1e9f1"),
    "muted": ("#59585b", "#c1ccda"),
    "border": ("#cecac1", "#44576b"),
    "control": ("#81776b", "#90a3b8"),
    "focus": ("#1264b2", "#80caff"),
    "action": ("#171d25", "#fffbf4"),
    "action-hover": ("#303946", "#fee9d0"),
    "on-action": ("#ffffff", "#171d25"),
    "accent": ("#f97316", "#fb923c"),
    "accent-hover": ("#ff8a36", "#ffaf71"),
    "on-accent": ("#171d25", "#171d25"),
    "rust": ("#be431b", "#ffaf71"),
    "accent-text": ("#94360e", "#ffb47a"),
    "accent-soft": ("#fee9d0", "#493428"),
    "selection": ("#ffba79", "#ffba79"),
    "on-selection": ("#14171f", "#14171f"),
    "success": ("#12633e", "#76e3ae"),
    "success-soft": ("#e4f6e9", "#193e38"),
    "warn": ("#745300", "#ffda76"),
    "warn-soft": ("#fff3cc", "#423921"),
    "danger": ("#a1203c", "#ff9fa9"),
    "danger-soft": ("#fce8ec", "#492d40"),
    "danger-hover": ("#801630", "#ffc2c9"),
    "on-danger": ("#ffffff", "#171d25"),
    "client": ("#2e6fb0", "#84c1ff"),
    "on-client": ("#ffffff", "#171d25"),
    "client-text": ("#1f5490", "#a6d2ff"),
    "client-soft": ("#e8f2fd", "#233d57"),
    "paper": ("#ffffff", "#ffffff"),
    "mark-ink": ("#14171f", "#14171f"),
    "mark-light": ("#f5f5f4", "#f5f5f4"),
    "mark-cue": ("#ef4444", "#ef4444"),
    "print": ("#171d25", "#171d25"),
}
EXPECTED = {
    mode: {name: pair[index] for name, pair in _ROLES.items()}
    for index, mode in enumerate(("light", "dark"))
}


def _block(selector_re: str) -> dict[str, str]:
    css = TOKENS.read_text()
    m = re.search(selector_re + r"\s*\{([^}]*)\}", css)
    assert m, f"block {selector_re} missing"
    return dict(re.findall(r"--shell-([a-z-]+):\s*(#[0-9a-fA-F]{6})\s*;", m.group(1)))


def _palette(mode: str) -> dict[str, str]:
    if mode == "light":
        return _block(r"(?m)^:root")
    return _block(r"@media \(prefers-color-scheme: dark\)\s*\{\s*:root")


def _lum(hex_: str) -> float:
    chans = [int(hex_[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in chans]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _ratio(a: str, b: str) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_palette_values_match_the_plan(mode):
    assert _palette(mode) == EXPECTED[mode]


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize(
    ("fg", "bg", "minimum"),
    [
        ("text", "bg", 4.5),
        ("text", "card", 4.5),
        ("muted", "bg", 4.5),
        ("on-accent", "accent", 4.5),
        ("success", "card", 3.0),
        ("danger", "card", 3.0),
        ("warn", "card", 3.0),
    ],
)
def test_contrast_of_named_pairs(mode, fg, bg, minimum):
    p = _palette(mode)
    assert _ratio(p[fg], p[bg]) >= minimum


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_muted_on_card_is_readable(mode):
    p = _palette(mode)
    assert _ratio(p["muted"], p["card"]) >= 4.5


def test_theme_class_blocks_repeat_the_same_values():
    assert _block(r"body\.theme-light") == EXPECTED["light"]
    assert _block(r"body\.theme-dark") == EXPECTED["dark"]


def test_system_and_explicit_themes_match_including_fonts_and_shadows():
    css = TOKENS.read_text()
    blocks = re.findall(r"(?:^\s*:root|body\.theme-\w+)\s*\{([^}]+)\}", css, re.M)
    light, dark, manual_light, manual_dark = [block.split() for block in blocks]
    assert light == manual_light
    assert dark == manual_dark
    for mode in ("light", "dark"):
        assert f':root[data-theme="{mode}"],\nbody.theme-{mode}' in css
    assert _lum(_palette("dark")["card"]) > _lum(_palette("dark")["bg"])


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_text_and_controls_on_shell_surfaces_meet_aa(mode):
    p = _palette(mode)
    surfaces = ["bg", "card", "soft", "accent-soft", "client-soft", "success-soft", "warn-soft", "danger-soft"]
    text = ["text", "body", "muted", "accent-text", "client-text", "success", "warn", "danger"]
    for bg in surfaces:
        for fg in text:
            assert _ratio(p[fg], p[bg]) >= 4.5, (mode, fg, bg)
        for fg in ("focus", "control"):
            assert _ratio(p[fg], p[bg]) >= 3, (mode, fg, bg)
    for bg in ("bg", "card", "soft"):
        assert _ratio(p["rust"], p[bg]) >= 4.5
    for fill in ("accent", "action", "danger", "client", "selection"):
        for bg in (fill, f"{fill}-hover"):
            if bg in p:
                assert _ratio(p[f"on-{fill}"], p[bg]) >= 4.5, (mode, bg)
    for fg in ("mark-light", "mark-cue"):
        assert _ratio(p[fg], p["mark-ink"]) >= 3
    assert _ratio(p["print"], p["paper"]) >= 4.5


def test_no_leftover_navy_in_changed_css():
    for name in ("app.css", "first-start.css", "wizard.css", "dashboard.css"):
        text = (CSS / name).read_text().lower()
        for needle in NAVY:
            assert needle.lower() not in text, f"{name} still has {needle}"


@pytest.mark.parametrize("page", PAGES)
def test_pages_load_tokens_before_other_styles(page):
    html = (CSS.parent / page).read_text()
    links = re.findall(r'<link rel="stylesheet" href="([^"]+)"', html)
    assert "shell-tokens.css" in links[0]


def test_accent_buttons_use_on_accent_text():
    for name in ("app.css", "first-start.css"):
        css = (CSS / name).read_text()
        assert not re.search(r"background: var\(--secondary\); color: #fff", css)


def test_library_embeds_the_same_local_fonts_as_the_coach():
    # Every screen can load this sheet, including the text-only routes.
    files = ("hanken-grotesk-latin-wght-normal.woff2", "newsreader-latin-opsz-italic.woff2")
    inline = re.findall(r'url\("data:font/woff2;base64,([^"]+)"\)', TOKENS.read_text())
    assert TOKENS.read_text().count("@font-face") == 2
    for sheet in CSS.glob("*.css"):
        if sheet != TOKENS:
            assert "data:font/woff2" not in sheet.read_text()
    assert len(files) == len(inline) == 2
    directory = CSS.parent / "assets" / "fonts"
    for name, encoded in zip(files, inline, strict=True):
        assert base64.b64decode(encoded, validate=True) == (directory / name).read_bytes()
    for family in ("Hanken-Grotesk", "Newsreader"):
        assert "SIL OPEN FONT LICENSE" in (directory / f"{family}-OFL.txt").read_text()


def _rule(selector: str) -> str:
    css = (CSS / "dashboard.css").read_text()
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, f"rule {selector} missing"
    return m.group(1)


def _resolve(value: str, mode: str) -> str:
    value = value.strip()
    if value.startswith("#"):
        return value if len(value) == 7 else "#" + "".join(ch * 2 for ch in value[1:])
    name = re.fullmatch(r"var\(--([a-z-]+)\)", value)
    assert name, f"cannot resolve {value}"
    if name.group(1).startswith("shell-"):
        return _palette(mode)[name.group(1)[len("shell-") :]]
    css = (CSS / "dashboard.css").read_text()
    m = re.search(r"--" + name.group(1) + r":\s*([^;]+);", css)
    assert m, f"--{name.group(1)} missing"
    return _resolve(m.group(1), mode)


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize("state", ["", ":hover"])
def test_expired_license_cta_text_is_readable(mode, state):
    rule = _rule(f".app .license-banner.expired .license-banner-cta{state}")
    fg = re.search(r"(?<![-\w])color:\s*([^;]+);", rule)
    bg = re.search(r"background:\s*([^;]+);", rule)
    assert fg and bg
    assert _ratio(_resolve(fg.group(1), mode), _resolve(bg.group(1), mode)) >= 4.5


def test_shell_tokens_are_served_by_the_notetaker_router():
    import tempfile

    from tests.test_notetaker_router import _client, _state

    with tempfile.TemporaryDirectory() as tmp:
        response = _client(_state(Path(tmp))).get("/css/shell-tokens.css")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")
    assert "--shell-accent: #f97316" in response.text


# Recognize literals even in CSS fallbacks, shadows and gradients. "red" and
# "green" are also protocol values, so only check names in styling contexts.
_LITERAL = re.compile(
    r"(?<!&)#(?:[\da-f]{3,4}|[\da-f]{6}|[\da-f]{8})(?![\w-])"
    r"|(?<![\w-])(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color|device-cmyk)\s*\(",
    re.I,
)
_COLOR_NAMES = """
aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue blueviolet brown burlywood
cadetblue chartreuse chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan darkgoldenrod
darkgray darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon
darkseagreen darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue dimgray
dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite gold goldenrod gray green
greenyellow grey honeydew hotpink indianred indigo ivory khaki lavender lavenderblush lawngreen lemonchiffon
lightblue lightcoral lightcyan lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon
lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue lightyellow lime limegreen linen
magenta maroon mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue
mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin navajowhite navy
oldlace olive olivedrab orange orangered orchid palegoldenrod palegreen paleturquoise palevioletred papayawhip
peachpuff peru pink plum powderblue purple rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown
seagreen seashell sienna silver skyblue slateblue slategray slategrey snow springgreen steelblue tan teal
thistle tomato turquoise violet wheat white whitesmoke yellow yellowgreen
""".split()
_NAMED = re.compile(r"(?<![\w-])(?:" + "|".join(_COLOR_NAMES) + r")(?![\w-])", re.I)
_STYLE_VALUE = re.compile(
    r"""(?:\bstyle\.[\w]+\s*=|\b(?:color|background[\w-]*|border[\w-]*|fill|stroke|box-shadow)\s*[:=]"""
    r"""|\b(?:setAttribute|setProperty)\(\s*['"](?:fill|stroke|color|style|background|--[\w-]+)['"]\s*,)"""
    r"""([^;\n<>]+)""",
    re.I,
)


def test_all_workspaces_use_solid_surfaces():
    for path in [TOKENS, *(CSS / name for name in SHEETS), *(CSS.parent / name for name in PAGES)]:
        text = path.read_text()
        assert not re.search(r"(?:linear|radial|conic)-gradient\s*\(", text, re.I), path
        assert not re.search(r"background(?:-image)?\s*:[^;}]*url\s*\(", text, re.I), path


def test_talk_time_is_outside_the_scrolling_lists():
    page = (CSS.parent / "index.html").read_text()
    grid = page.split('<div class="body">', 1)[1]
    card, rest = grid.split("</section>", 1)
    assert 'class="card talk-time-card"' in card and 'class="col' not in card
    for name in ("talk-time-bar", "rolling-self", "rolling-prospect", "cumulative-self", "cumulative-prospect"):
        assert f'id="{name}"' in card
    assert 'class="col"' in rest and 'class="col rail"' in rest
    css = (CSS / "dashboard.css").read_text()
    assert 'grid-template-areas: "conversation time" "conversation signals"' in _rule(".body")
    assert "grid-template-rows: auto minmax(0, 1fr)" in _rule(".body")
    assert "overflow-y: auto" in _rule(".col")
    narrow = css.split("@media (max-width: 980px)")[1]
    column = narrow.split(".body {", 1)[1].split("}", 1)[0]
    assert "display: flex" in column and "flex-direction: column" in column and "overflow: visible" in column
    assert re.search(r"\.talk-time-card\s*\{[^}]*position: sticky;[^}]*top: 0", narrow)
    columns = "grid-template-columns: fit-content(min(7.875rem, 36%)) minmax(0, 1fr) max-content"
    assert columns in _rule(".tr-body:has(.transcript-row)")
    assert "grid-template-columns: subgrid" in _rule(".transcript-row")


def test_bar_states_have_distinct_shapes_in_the_native_frame():
    html = (CSS.parent / "bar.html").read_text()
    assert "width: 340px; height: 56px;" in html
    assert re.search(r"\.rec::after\s*\{[^}]*border-radius: var\(--shell-circle\)", html)
    assert re.search(r"\.recording \.rec::after\s*\{[^}]*border-radius: 0", html)
    assert re.search(r"\.pause-tag::before\s*\{[^}]*Ⅱ", html)
    assert re.search(r"\.meter\.silent \.track\s*\{[^}]*dashed", html)
    assert "@media (prefers-reduced-motion: reduce)" in html


def test_speaker_background_hugs_the_label_inside_its_column():
    label = _rule(".transcript-speaker")
    assert "justify-self: start" in label
    assert "width: fit-content" in label and "max-width: 100%" in label


def test_recording_picker_and_note_use_their_own_available_space():
    bar = (CSS.parent / "bar.html").read_text()
    picker = bar.split(".ai-choice select {", 1)[1].split("}", 1)[0]
    assert "field-sizing: content" in picker and "max-width:" in picker
    assert "width: 100%;" not in picker
    recorder = (CSS / "app.css").read_text()
    assert re.search(r"\.rec-row \.ai-choice:not\(\[hidden\]\)\s*\{[^}]*display: contents", recorder)
    note = recorder.split(".rec-row .hint {", 1)[1].split("}", 1)[0]
    assert "order: 1" in note and "flex: 0 0 100%" in note


def test_paused_stop_controls_share_an_outline_and_warning_color():
    for path, selector in (
        (CSS.parent / "bar.html", ".recording.paused .rec:enabled"),
        (CSS / "app.css", ".recorder-card .rec-btn.paused:enabled"),
    ):
        rule = path.read_text().split(selector + " {", 1)[1].split("}", 1)[0]
        assert "border: 2px solid currentColor" in rule
        assert "color: var(--shell-warn)" in rule and "background: var(--shell-card)" in rule


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_secondary_screen_text_on_its_declared_background(mode):
    # Check actual foreground/fill declarations as well as the cross-product
    # of inherited text/surface roles in test_text_and_controls_on_shell_surfaces_meet_aa.
    palette = _palette(mode)
    app = (CSS / "app.css").read_text().split("}", 1)[0]
    aliases = dict(re.findall(r"--([a-z-]+):\s*var\(--shell-([a-z-]+)\)", app))
    coach = (CSS / "dashboard.css").read_text().split("}", 1)[0]
    wizard = (CSS / "wizard.css").read_text().split(".wizard-layout {")[1].split("}", 1)[0]
    wizard_aliases = dict(re.findall(r"--([a-z-]+):\s*var\(--shell-([a-z-]+)\)", coach + wizard))

    def color(value, roles):
        role = re.fullmatch(r"var\(--([a-z-]+)\)", value)
        assert role, value
        key = role[1]
        return palette[roles.get(key, key.removeprefix("shell-"))]

    sheets = ["css/app.css", "css/first-start.css", "css/settings.css", "css/wizard.css"]
    for name in [*sheets, "consent.html", "silence.html", "bar.html", "tester.html"]:
        roles = wizard_aliases if name == "css/wizard.css" else aliases
        styles = (CSS.parent / name).read_text()
        if name.endswith(".html"):
            styles = styles.split("<style>")[1].split("</style>")[0]
        checked = 0
        for rule in re.findall(r"\{([^{}]*)\}", styles):
            props = dict(re.findall(r"(?:^|;)\s*(color|background(?:-color)?)\s*:\s*([^;]+)", rule))
            fg = props.get("color")
            bg = props.get("background", props.get("background-color"))
            if not fg or not bg or bg in ("none", "transparent") or fg == "inherit":
                continue
            assert _ratio(color(fg.strip(), roles), color(bg.strip(), roles)) >= 4.5, (name, mode, fg, bg)
            checked += 1
        assert checked >= 2, name


def test_no_fixed_colors_in_library_and_coach():
    dashboard = CSS.parent
    files = [CSS / name for name in SHEETS]
    files.extend(dashboard / name for name in [*PAGES, "first-start.js"])
    for folder in ("js", "notetaker"):
        files.extend((dashboard / folder).glob("*.js"))
    for path in files:
        text = re.sub(r"/\*.*?\*/|<!--.*?-->", "", path.read_text(), flags=re.S)
        text = re.sub(r"data:[^;]+;base64,[A-Za-z0-9+/=]+", "", text)
        if path.suffix != ".css":
            text = re.sub(r"^\s*//.*", "", text, flags=re.M)
        match = _LITERAL.search(text)
        assert not match, f"{path.name}: move {match[0]} into shell-tokens.css"
        styles = text if path.suffix == ".css" else "\n".join(_STYLE_VALUE.findall(text))
        if path.suffix == ".html":
            styles += "\n" + "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", text, re.S | re.I))
        match = _NAMED.search(styles)
        assert not match, f"{path.name}: move {match[0]} into shell-tokens.css"


def test_native_windows_use_adaptive_system_pairs_offline():
    # The fallback HTML has no base URL, and the offline window can predate
    # WebKit. Enforce paired system roles here. Their RGB values belong to macOS.
    source = CSS.parents[1] / "native" / "oncue-bar" / "Sources" / "OnCueBar"
    bar = (source / "main.swift").read_text()
    window = (source / "OfflineView.swift").read_text()
    named = re.compile(r"\.(?:system)?(?:" + "|".join(_COLOR_NAMES) + r")\b", re.I)
    for swift in (bar, window):
        assert not _LITERAL.search(swift)
        assert not named.search(swift)
        assert not re.search(r"#colorLiteral|(?:NS|CG)Color\s*\(", swift)
        assert "NSColor.textBackgroundColor.setFill()" in swift
    assert "NSColor.textColor.setFill()" in bar and "label.textColor = .textColor" in window
    css = bar.split("<style>")[1].split("</style>")[0]
    assert not _NAMED.search(css) and "gradient(" not in css
    assert "color-scheme: light dark" in css
    assert "background: Canvas;" in css and "color: CanvasText;" in css
    assert "width: 340px; height: 56px;" in css
