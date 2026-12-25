#!/usr/bin/env python3
"""AES-ACC-001 accessibility checks that need a browser.

Opens each HTML file in Chrome through Playwright, with the network blocked, and
measures what only a rendered page shows:

    contrast        text against its background            floor     WCAG 1.4.3
    enlarge         page zoomed to 200 percent            floor     WCAG 1.4.4
    text-enlarge    text alone made twice as large        catalyst  AES-ACC-001
    keyboard-trap   Tab stops moving                      floor     WCAG 2.1.2
    focus-visible   keyboard focus can be seen            floor     WCAG 2.4.7
    reflow          no sideways scrolling at 320 px       catalyst  WCAG 1.4.10
    text-spacing    wider spacing hides no text           catalyst  WCAG 1.4.12
    target-size     controls at least 24 by 24 px         catalyst  WCAG 2.5.8
    motion          reduced-motion setting is respected   catalyst  AES-ACC-001
    reading comfort small, tight, justified, slanted or   comfort   AES-ACC-001
                    all-capital text and long lines

It also runs every check in ``aes_acc_001_scan.py`` on the page as scripts
leave it. Text over a picture or gradient is listed for a person to judge.
Outcomes, exit codes and waivers are the same as the scanner's.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
import datetime as dt
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
from typing import Any
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import aes_acc_001_scan as base  # noqa: E402
from aes_acc_001_scan import CATALYST, COMFORT, FLOOR, Finding, Indeterminate  # noqa: E402

WIDTH, HEIGHT = 1280, 900
MAX_TABS = 400

HELPERS = r"""
window.__acc = (() => {
  const label = (e) => {
    const text = (e.getAttribute('aria-label') || e.innerText || e.value || e.id || '').trim().replace(/\s+/g, ' ').slice(0, 40);
    return '<' + e.tagName.toLowerCase() + '>' + (text ? ' "' + text + '"' : '');
  };
  const shown = (e) => {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && s.visibility === 'visible' && e.checkVisibility({opacityProperty: true});
  };
  const canvas = document.createElement('canvas'); canvas.width = canvas.height = 1;
  const ctx = canvas.getContext('2d', {willReadFrequently: true});
  const rgba = (color) => {
    ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = '#000'; ctx.fillStyle = color; ctx.fillRect(0, 0, 1, 1);
    const d = ctx.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255];
  };
  const over = (top, under) => [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])).concat(1);
  const lum = (c) => { const [r, g, b] = c.slice(0, 3).map((v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((m, n) => n - m); return (x + 0.05) / (y + 0.05); };
  const opacity = (e) => { let o = 1; for (let n = e; n; n = n.parentElement) o *= Number(getComputedStyle(n).opacity); return o; };
  // When <html> has no background, the browser paints the one on <body> behind the whole page
  // instead, so the opacity of <body> does not fade it.
  const fill = (n) => {
    const root = document.documentElement, own = (e) => rgba(getComputedStyle(e).backgroundColor);
    const moved = own(root)[3] === 0 && getComputedStyle(root).backgroundImage === 'none';
    if (moved && n === document.body) return [0, 0, 0, 0];
    return own(moved && n === root ? document.body : n);
  };
  // The colours a reader sees: [text, background]. An element's opacity fades its text and its
  // background together, towards whatever is behind that element. Null when a person has to judge.
  const seen = (e, text) => {
    const layers = [];
    for (let n = e; n; n = n.parentElement) {
      const s = getComputedStyle(n);
      if (s.backgroundImage !== 'none' || s.mixBlendMode !== 'normal' || s.filter !== 'none' || s.backdropFilter && s.backdropFilter !== 'none') return null;
      const c = fill(n);
      layers.unshift([c, Number(s.opacity)]);
      if (c[3] === 1 && opacity(n) === 1) break;
    }
    const paint = (i, behind, ink) => {
      if (i === layers.length) return ink ? over(ink, behind) : behind;
      const [color, o] = layers[i], inside = paint(i + 1, over(color, behind), ink);
      return over([...inside.slice(0, 3), o], behind);
    };
    return [text, null].map((ink) => paint(0, [255, 255, 255, 1], ink));
  };
  const texts = () => {
    const out = [], walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), seen = new Set();
    while (walker.nextNode()) {
      const e = walker.currentNode.parentElement;
      if (!walker.currentNode.data.trim() || !e || seen.has(e) || e.closest('script,style,template,noscript,svg') || !shown(e)) continue;
      seen.add(e); out.push(e);
    }
    return out;
  };
  return {label, shown, rgba, ratio, seen, texts};
})();
"""

CONTRAST = r"""() => { const a = window.__acc, bad = [], unsure = [];
  const typed = 'textarea,select,input:not([type=hidden],[type=checkbox],[type=radio],[type=range],[type=color],[type=image])';
  const fields = [...document.querySelectorAll(typed)].filter((e) => a.shown(e) && (e.value || e.placeholder));
  for (const e of new Set([...a.texts(), ...fields])) {
    const hint = Boolean(!e.value && e.placeholder && e.matches('input,textarea'));
    const paint = getComputedStyle(e, hint ? '::placeholder' : null);
    if (e.closest(':disabled,[aria-disabled="true"]')) continue;
    const s = getComputedStyle(e), size = parseFloat(s.fontSize), bold = Number(s.fontWeight) >= 700;
    const need = size >= 24 || (size >= 18.66 && bold) ? 3 : 4.5;
    const c = a.rgba(paint.color); c[3] *= hint ? Number(paint.opacity) : 1;
    const colors = a.seen(e, c);
    if (!colors) { unsure.push(a.label(e)); continue; }
    const got = a.ratio(...colors);
    if (got < need - 0.005) bad.push(`${a.label(e)}${hint ? ' hint text' : ''} has ${got.toFixed(2)}:1 and needs ${need}:1.`);
  } return {bad, unsure}; }"""

# Marks what style sheets hide, so the file checks do not count it as a name.
MARK_HIDDEN = r"""() => { const seen = (e) => e.checkVisibility({visibilityProperty: true});
  for (const e of document.body.querySelectorAll('*'))
    if (!e.matches('area,option,optgroup,source,track,svg *') && !seen(e) && ![...e.querySelectorAll('*')].some(seen)) e.setAttribute('data-acc-hidden', ''); }"""

DOUBLE_TEXT = r"""() => { const all = [document.documentElement, ...document.body.querySelectorAll('*'), document.body]
    .filter((e) => e.style).map((e) => [e, parseFloat(getComputedStyle(e).fontSize)]);
  for (const [e, size] of all) e.style.setProperty('font-size', 2 * size + 'px', 'important'); }"""

OVERFLOW = "() => document.scrollingElement.scrollWidth - document.scrollingElement.clientWidth"

CLIPPED = r"""() => { const a = window.__acc; return a.texts().filter((e) => {
    for (let n = e; n && n !== document.body; n = n.parentElement) {
      const s = getComputedStyle(n), box = n.getBoundingClientRect();
      if (box.width < 4 || box.height < 4) return false;
      if ((['hidden', 'clip'].includes(s.overflowY) && n.scrollHeight > n.clientHeight + 2) ||
          (['hidden', 'clip'].includes(s.overflowX) && n.scrollWidth > n.clientWidth + 2)) return true;
    } return false; }).map(a.label); }"""

TARGETS = r"""() => { const a = window.__acc;
  const all = [...document.querySelectorAll('a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=switch],[role=tab]')]
    .filter((e) => a.shown(e) && !e.disabled);
  const inline = (e) => e.tagName === 'A' && getComputedStyle(e).display.startsWith('inline') &&
    [...(e.closest('p,li,dd,td,figcaption,blockquote,div')?.childNodes || [])].some((n) => n.nodeType === 3 && n.data.trim().length > 1);
  const mid = (r) => [r.left + r.width / 2, r.top + r.height / 2];
  const boxes = all.map((e) => { let r = e.getBoundingClientRect();
    const l = e.labels && [...e.labels].find((x) => x.contains(e)); if (l) r = l.getBoundingClientRect(); return r; });
  return all.filter((e, i) => { const r = boxes[i];
    if ((r.width >= 24 && r.height >= 24) || inline(e)) return false;
    const [x, y] = mid(r);
    return boxes.some((o, j) => { if (i === j) return false;
      const dx = Math.max(o.left - x, 0, x - o.right), dy = Math.max(o.top - y, 0, y - o.bottom), [ox, oy] = mid(o);
      return Math.hypot(dx, dy) < 12 || ((o.width < 24 || o.height < 24) && Math.hypot(ox - x, oy - y) < 24); });
  }).map(a.label); }"""

COMFORT_JS = r"""() => { const a = window.__acc, out = {};
  const note = (k, e) => { (out[k] ||= []).push(a.label(e)); };
  for (const e of a.texts()) { const s = getComputedStyle(e), size = parseFloat(s.fontSize), text = e.innerText?.trim() || '';
    if (text.length < 60 || e.closest('pre,code,math,table')) continue;
    if (size < 16) note('The text is smaller than 16 px.', e);
    if (parseFloat(s.lineHeight) / size < 1.5 || s.lineHeight === 'normal') note('The lines are closer than 1.5 spacing.', e);
    if (s.textAlign === 'justify') note('The text is justified, which leaves uneven gaps.', e);
    if (s.fontStyle !== 'normal') note('A long passage is slanted.', e);
    if (s.textTransform === 'uppercase' || (text === text.toUpperCase() && /[A-Z]/.test(text))) note('A long passage is all capitals.', e);
    if (e.getBoundingClientRect().width / (size * 0.5) > 90) note('The lines are longer than about 90 characters.', e);
  } return out; }"""

FOCUS_STATE = r"""(e) => { const pick = (n) => { const s = getComputedStyle(n);
    return [s.outlineStyle === 'none' || parseFloat(s.outlineWidth) === 0 ? 'none' : s.outline, s.boxShadow, s.borderColor, s.borderWidth, s.backgroundColor, s.color, s.textDecoration].join('|'); };
  const near = [e, e.parentElement, ...(e.labels || [])].filter(Boolean);
  if (e.nextElementSibling) near.push(e.nextElementSibling);
  return near.map(pick).join('#'); }"""


def blocked(route: Any, origin: str) -> None:
    if route.request.url.startswith((origin, "data:", "blob:", "about:")):
        route.continue_()
    else:
        route.abort()


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_: Any) -> None:
        pass


def check_page(browser: Any, origin: str, relative: str) -> tuple[list[Finding], list[str], list[str]]:
    """Findings, text whose contrast a person has to judge, and checks that did not finish."""
    found: list[Finding] = []
    problems: list[str] = []

    def add(check: str, level: str, criterion: str, message: str) -> None:
        found.append(Finding(relative, 0, check, level, criterion, message))

    def examples(names: list[str]) -> str:
        unique = list(dict.fromkeys(names))
        return "; ".join(unique[:4]) + (f"; and {len(unique) - 4} more" if len(unique) > 4 else "")

    url = f"{origin}/{urllib.parse.quote(relative)}"

    @contextmanager
    def open_page(width: int = WIDTH, **options: Any) -> Iterator[Any]:
        """The loaded page. Its context is closed however the check ends."""
        with browser.new_context(viewport={"width": width, "height": HEIGHT}, service_workers="block", **options) as context:
            # A routed socket never connects unless the handler asks it to.
            context.route_web_socket("**/*", lambda _: None)
            context.route("**/*", lambda route: blocked(route, origin))
            page = context.new_page()
            response = page.goto(url, wait_until="load", timeout=30_000)
            if response is None or not response.ok:
                raise Indeterminate("the page did not load")
            page.wait_for_timeout(300)
            page.evaluate(HELPERS)
            yield page

    with open_page(reduced_motion="reduce") as page:
        page.evaluate(MARK_HIDDEN)
        try:
            found += base.scan_html(relative, page.content())
        except Indeterminate as exc:
            problems.append(str(exc))
        page.evaluate("() => document.querySelectorAll('[data-acc-hidden]').forEach((e) => e.removeAttribute('data-acc-hidden'))")
        moving = page.evaluate("() => document.getAnimations().filter((a) => a.playState === 'running' && a.effect?.getComputedTiming().endTime > 5000 && a.effect.target).map((a) => window.__acc.label(a.effect.target))")
        if moving:
            add("motion", CATALYST, "WCAG 2.2.2, 2.3.3; AES-ACC-001", f"Movement carries on when the reader asks for less motion: {examples(moving)}.")
        page.add_style_tag(content="*,*::before,*::after{transition:none!important;animation:none!important}")
        contrast = page.evaluate(CONTRAST)
        for message in dict.fromkeys(contrast["bad"]):
            add("contrast", FLOOR, "WCAG 1.4.3", message)
        small = page.evaluate(TARGETS)
        if small:
            add("target-size", CATALYST, "WCAG 2.5.8", f"Controls are smaller than 24 by 24 px and too close together: {examples(small)}.")
        for message, names in page.evaluate(COMFORT_JS).items():
            add("reading-comfort", COMFORT, "AES-ACC-001", f"{message} {examples(names)}.")
        problems += check_keyboard(page, add, examples)
        clipped = set(page.evaluate(CLIPPED))
        page.add_style_tag(content="*{line-height:1.5!important;letter-spacing:.12em!important;word-spacing:.16em!important}p{margin-bottom:2em!important}")
        lost = [n for n in page.evaluate(CLIPPED) if n not in clipped]
        if lost:
            add("text-spacing", CATALYST, "WCAG 1.4.12", f"Text is cut off when the reader widens its spacing: {examples(lost)}.")

    with open_page(320) as page:
        if page.evaluate(OVERFLOW) > 2:
            add("reflow", CATALYST, "WCAG 1.4.10", "At 320 px wide, or 400 percent zoom, the page scrolls sideways.")

    # Zooming to 200 percent halves the space the page has.
    with open_page(WIDTH // 2) as page:
        zoomed = page.evaluate(CLIPPED)
    with open_page() as page:
        clipped = set(page.evaluate(CLIPPED))
        lost = [n for n in zoomed if n not in clipped]
        if lost:
            add("enlarge", FLOOR, "WCAG 1.4.4", f"Text is cut off at 200 percent zoom: {examples(lost)}.")
        page.evaluate(DOUBLE_TEXT)
        lost = [n for n in page.evaluate(CLIPPED) if n not in clipped]
        if lost:
            add("text-enlarge", CATALYST, "AES-ACC-001 large text", f"Text is cut off when the reader doubles the text size alone: {examples(lost)}.")
    return found, list(dict.fromkeys(contrast["unsure"])), problems


def check_keyboard(page: Any, add: Any, examples: Any) -> list[str]:
    """Tab through the page and compare each stop with and without focus.

    After the last stop Chrome gives focus to the page body. Coming back to an
    earlier stop without that, or never leaving one, means the keyboard is caught,
    unless Escape lets it out. Returns what could not be finished.
    """
    page.evaluate("() => { document.activeElement?.blur(); window.scrollTo(0, 0); }")
    hidden: list[str] = []
    previous, repeats, seen = None, 0, set()
    after_escape: int | None = None
    escaped = None  # the stop that was already given its chance to let go on Escape
    unfinished = [f"the page has more than {MAX_TABS} keyboard stops, so the rest were not checked"]
    for _ in range(MAX_TABS):
        page.keyboard.press("Tab")
        handle = page.evaluate_handle("() => document.activeElement")
        element = handle.as_element()
        if element is None or element.evaluate("(e) => e === document.body || e === document.documentElement"):
            unfinished = []
            break
        key = element.evaluate("(e) => { window.__n = window.__n || 0; return e.__acc ||= ++window.__n; }")
        repeats = repeats + 1 if key == previous else 0
        native = element.evaluate("(e) => ['VIDEO', 'AUDIO', 'IFRAME', 'INPUT'].includes(e.tagName)")
        if repeats >= (40 if native else 3) and escaped != key:
            page.keyboard.press("Escape")
            escaped, repeats = key, 0
        elif repeats >= (40 if native else 3):
            add("keyboard-trap", FLOOR, "WCAG 2.1.2", f"The keyboard cannot leave {element.evaluate('(e) => window.__acc.label(e)')}.")
            return []
        if key in seen and key != previous:
            if after_escape is not None and after_escape > len(seen):
                add("keyboard-trap", FLOOR, "WCAG 2.1.2", f"The keyboard goes round and round and cannot leave {element.evaluate('(e) => window.__acc.label(e)')} and the controls near it.")
                return []
            if after_escape is None:
                page.keyboard.press("Escape")
            after_escape = (after_escape or 0) + 1
        elif key not in seen:
            after_escape = None
        if key not in seen:
            seen.add(key)
            name = element.evaluate("(e) => window.__acc.label(e)")
            focused = element.evaluate(FOCUS_STATE)
            visible = element.evaluate("(e) => window.__acc.shown(e)")
            element.evaluate("(e) => { e.blur(); }")
            plain = element.evaluate(FOCUS_STATE)
            element.evaluate("(e) => { e.focus({preventScroll: true}); }")
            if not visible or focused == plain:
                hidden.append(name)
        previous = key
    if hidden:
        add("focus-visible", FLOOR, "WCAG 2.4.7", f"Nothing shows that the keyboard is on: {examples(hidden)}.")
    return unfinished


def scan(root: Path, site: Path, targets: list[str], waiver_file: Path, today: dt.date) -> dict[str, Any]:
    findings: list[Finding] = []
    problems: list[str] = []
    files: list[Path] = []
    judge: dict[str, list[str]] = {}
    try:
        from playwright.sync_api import Error as BrowserError, sync_playwright
    except ImportError:
        return base.summarize([], [], ["Playwright is not installed, so no page was opened"])
    try:
        files = [f for f in base.discover(root, targets or [site.relative_to(root).as_posix()]) if f.suffix.lower() != ".pdf"]
        waivers = base.load_waivers(waiver_file, today)
        if not files:
            raise Indeterminate("no HTML files were found, so nothing was checked")
        if any(not f.is_relative_to(site) for f in files):
            raise Indeterminate("every page must be inside the site folder")
    except Indeterminate as exc:
        return base.summarize([], [], [str(exc)])
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    prefix = site.relative_to(root).as_posix()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome")
            for file in files:
                name = file.relative_to(root).as_posix()
                try:
                    page_findings, unsure, unfinished = check_page(browser, origin, file.relative_to(site).as_posix())
                    path = name if prefix == "." else f"{prefix}/{file.relative_to(site).as_posix()}"
                    findings += [base.replace(f, path=path) for f in page_findings]
                    problems += [f"{path}: {p}" for p in unfinished]
                    if unsure:
                        judge[path] = unsure
                except (Indeterminate, BrowserError) as exc:
                    problems.append(f"{name}: {str(exc).splitlines()[0]}")
            browser.close()
    except BrowserError as exc:
        problems.append(f"Chrome did not start: {str(exc).splitlines()[0]}")
    finally:
        server.shutdown()
        server.server_close()
    report = base.summarize([f.relative_to(root).as_posix() for f in files], base.apply_waivers(findings, waivers, today), problems, browser=True)
    for path, names in judge.items():
        report["still_needs_a_person"]["html"].append(
            f"{path}: judge the contrast of text over a picture, gradient or effect ({len(names)} places, starting with {names[0]}).")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path, help="governed repository checkout")
    parser.add_argument("targets", nargs="*", help="files or folders in the site; default: all of it")
    parser.add_argument("--site", default=".", help="folder the web server publishes, relative to root")
    parser.add_argument("--repo-name", default="")
    parser.add_argument("--waivers", type=Path, help="default: docs/engineering/AES-ACC-001-waivers.json")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--report-only", action="store_true", help="always exit 0")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    site = (root / args.site).resolve()
    if not site.is_dir() or not site.is_relative_to(root):
        parser.error("--site must be a folder inside root")
    report = scan(root, site, args.targets, args.waivers or root / "docs/engineering/AES-ACC-001-waivers.json", dt.date.today())
    sys.stdout.write(json.dumps(report, indent=2) + "\n" if args.format == "json" else base.render(report, args.repo_name or root.name))
    return base.exit_code(report["outcome"], args.report_only)


if __name__ == "__main__":
    sys.exit(main())
