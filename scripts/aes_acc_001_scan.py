#!/usr/bin/env python3
"""AES-ACC-001 accessibility checks for HTML and PDF files.

Every finding has a level:

    floor     fails a WCAG 2.0 A or AA criterion, which U.S. Section 508
              (E205.4) requires, or stops assistive technology reading the file
    catalyst  meets that floor but fails the higher AES-ACC-001 bar: WCAG 2.1
              and 2.2 AA, PDF/UA, and the owner's accessibility principles
    comfort   makes reading harder; reported, never changes the outcome

A clean result means only that no automated failure was found. Software cannot
judge most of accessibility, so every report lists the checks a person still
has to make, and nothing here says that a file is accessible or compliant.

HTML is read with the standard library. PDF needs pikepdf; without it a PDF is
``indeterminate``, never passed. ``aes_acc_001_render.py`` adds the checks that
need a browser. Exit codes: 0 pass, 1 violation, 2 indeterminate;
``--report-only`` always exits 0.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
import datetime as dt
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from typing import Any, Iterator


STANDARD = "AES-ACC-001"
WAIVER_SCHEMA = "aes.acc-001-waivers.v1"
WAIVER_MAX_DAYS = 365
FLOOR, CATALYST, COMFORT = "floor", "catalyst", "comfort"
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "third_party", "vendor"}

# The criteria each kind of check looks for a failure of. Reports print these, and a
# test keeps them equal to what the checks cite.
COVERAGE: dict[str, tuple[str, ...]] = {
    "html": ("1.1.1", "1.2.2", "1.3.1", "1.4.2", "1.4.4", "2.1.1", "2.2.1", "2.2.2", "2.4.1", "2.4.2", "2.4.3",
             "2.4.4", "2.4.6", "2.4.9", "3.1.1", "3.1.2", "4.1.2"),
    "browser": ("1.4.3", "1.4.4", "1.4.10", "1.4.12", "2.1.2", "2.2.2", "2.3.3", "2.4.7", "2.5.8"),
    "pdf": ("1.1.1", "1.3.1", "1.3.2", "1.4.5", "2.4.2", "2.4.3", "2.4.5", "2.4.6", "3.1.1", "4.1.2"),
}
PDF_UA_CLAUSES = ("5", "7.1", "7.3", "7.4.2", "7.5", "7.7", "7.16", "7.18.3", "7.18.5", "7.21.7")
AFTER_WCAG_20 = {"1.4.10", "1.4.12", "2.3.3", "2.5.8"}
LEVEL_AAA = {"2.3.3", "2.4.9"}
WCAG_20_TOTAL, WCAG_22_TOTAL = 38, 55  # Level A and AA criteria
NOT_CHECKED = ("EN 301 549 (Europe) was not checked as such. Its web rules build on WCAG.",)


def standards_checked(kinds: set[str], browser: bool) -> dict[str, list[str]]:
    """The standards, editions and criteria behind a report, in words, for each kind of file."""
    def order(items: set[str]) -> list[str]:
        return sorted(items, key=lambda c: [int(n) for n in c.split(".")])

    result: dict[str, list[str]] = {}
    for kind in sorted(kinds):
        cited = set(COVERAGE[kind]) | (set(COVERAGE["browser"]) if browser and kind == "html" else set())
        aa = cited - LEVEL_AAA
        first = order(aa - AFTER_WCAG_20)
        lines = [f"Section 508 (36 CFR 1194, E205.4), which requires WCAG 2.0 Levels A and AA: {len(first)} of "
                 f"{WCAG_20_TOTAL} criteria tested. They are {', '.join(first)}."]
        if kind == "html":
            later = order(aa & AFTER_WCAG_20)
            extra = f" The newer ones are {', '.join(later)}." if later else " None of the newer ones was tested; the browser check does that."
            lines.append(f"WCAG 2.2 Levels A and AA (ISO/IEC 40500:2025): {len(aa)} of {WCAG_22_TOTAL} criteria tested.{extra}")
            lines.append(f"{STANDARD} (Catalyst): names for tables, links that make sense alone and equations with real structure"
                         + (", reduced motion, doubled text size and reading comfort." if browser else "."))
        else:
            lines.append(f"PDF/UA-1 (ISO 14289-1:2014): parts of clauses {', '.join(PDF_UA_CLAUSES)}. PDF/UA-2 has no separate checks.")
            lines.append(f"{STANDARD} (Catalyst): text can be copied, and bookmarks in documents of 10 pages or more.")
        result[kind] = lines
    return result


HUMAN_CHECKS = {
    "html": (
        "Listen to the whole page with VoiceOver, TalkBack or NVDA: the order and the meaning hold up.",
        "Read it on a braille display, or check the braille output: symbols, numbers and mathematics survive.",
        "Do every task with the keyboard alone, and with voice control.",
        "Each text alternative says what the image is for, not only that it exists.",
        "Captions, transcripts and audio descriptions are accurate.",
        "Colour is never the only way something is shown; text over pictures is readable.",
        "The wording is plain, and errors say how to fix them.",
    ),
    "pdf": (
        "Listen to the whole document with VoiceOver or NVDA: the reading order is right.",
        "Read it on a braille display, or check the braille output: symbols, numbers and mathematics survive.",
        "Each tag matches what it marks: headings are headings, and table headers describe their cells.",
        "Each text alternative says what the figure is for.",
        "Colour contrast is at least 4.5:1, and colour is never the only way something is shown.",
        "Text that was scanned is accurate.",
        "It can be read enlarged or reflowed. If not, an HTML version is offered as well, not instead.",
    ),
}


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    check: str
    level: str
    criterion: str
    message: str
    waived: str = ""


# ---- HTML -------------------------------------------------------------------------------

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
CLOSES = {
    "li": {"li"}, "dt": {"dt", "dd"}, "dd": {"dt", "dd"}, "tr": {"tr", "td", "th"}, "td": {"td", "th"},
    "th": {"td", "th"}, "option": {"option"}, "tbody": {"thead", "tbody", "tr", "td", "th"},
    "tfoot": {"thead", "tbody", "tr", "td", "th"},
}
BLOCKS = {"address", "article", "aside", "blockquote", "div", "dl", "fieldset", "figure", "footer", "form", "h1", "h2",
          "h3", "h4", "h5", "h6", "header", "hr", "main", "nav", "ol", "p", "pre", "section", "table", "ul"}
SCOPE = {"ul", "ol", "dl", "table", "select"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
VAGUE = {"click here", "here", "read more", "more", "link", "this", "learn more", "details", "download"}
PLACEHOLDER = re.compile(r"^(?:image|img|picture|photo|graphic|figure|untitled|spacer)?[\s_\-\d]*$|\.(?:png|jpe?g|gif|svg|webp)$", re.I)
LANG = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
INTERACTIVE = {"a", "button", "input", "select", "textarea", "summary", "option", "label", "video", "audio"}
WIDGET_ROLES = {"button", "link", "checkbox", "radio", "switch", "tab", "menuitem", "option", "slider", "textbox"}


MAX_DEPTH = 400


class Node:
    __slots__ = ("tag", "attrs", "children", "parent", "line", "depth")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "Node | None", line: int) -> None:
        self.tag, self.attrs, self.parent, self.line = tag, attrs, parent, line
        self.children: list["Node | str"] = []
        self.depth: int = parent.depth + 1 if parent else 0

    def walk(self) -> Iterator["Node"]:
        for child in self.children:
            if isinstance(child, Node):
                yield child
                yield from child.walk()

    def ancestors(self) -> Iterator["Node"]:
        node = self.parent
        while node is not None:
            yield node
            node = node.parent

    def get(self, name: str) -> str:
        return self.attrs.get(name, "").strip()


class TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document", {}, None, 0)
        self.current = self.root

    def _implied_end(self, tag: str) -> None:
        closing = CLOSES.get(tag, set())
        while self.current.tag in closing or (tag in BLOCKS and self.current.tag == "p"):
            self.current = self.current.parent or self.root

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._implied_end(tag)
        # The first of a repeated attribute wins, as in browsers.
        values: dict[str, str] = {}
        for name, value in attrs:
            values.setdefault(name, value or "")
        node = Node(tag, values, self.current, self.getpos()[0])
        if node.depth > MAX_DEPTH:
            raise ValueError(f"line {node.line} is nested more than {MAX_DEPTH} levels deep")
        self.current.children.append(node)
        if tag not in VOID:
            self.current = node

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        # "/>" closes only void and SVG or MathML elements; HTML ignores it elsewhere.
        if tag not in VOID and any(n.tag in {"svg", "math"} for n in (self.current, *self.current.ancestors())):
            self.current = self.current.parent or self.root

    def handle_endtag(self, tag: str) -> None:
        node: Node | None = self.current
        while node is not None and node.tag != tag:
            if node.tag in SCOPE and tag in {"li", "dt", "dd", "option"}:
                return
            node = node.parent
        if node is not None and node.parent is not None:
            self.current = node.parent

    def handle_data(self, data: str) -> None:
        self.current.children.append(data)


def hides(node: Node) -> bool:
    """Whether the element itself hides its content. The browser check adds ``data-acc-hidden``."""
    style = "".join(node.get("style").split()).lower()
    return (node.tag in {"script", "style", "template", "head"} or "hidden" in node.attrs or "data-acc-hidden" in node.attrs
            or "display:none" in style or "visibility:hidden" in style)


def is_hidden(node: Node) -> bool:
    """Hidden from everyone, so not content a reader could miss."""
    return any(hides(item) for item in (node, *node.ancestors()))


def aria_hidden(node: Node) -> bool:
    return any(item.get("aria-hidden").lower() == "true" for item in (node, *node.ancestors()))


def text_of(node: Node) -> str:
    """Text a screen reader would speak from the node's content."""
    parts = []
    for child in node.children:
        if isinstance(child, str):
            parts.append(child)
        elif hides(child) or child.get("aria-hidden").lower() == "true":
            continue
        elif child.get("aria-label"):
            parts.append(child.get("aria-label"))
        elif child.tag in {"img", "area"}:
            parts.append(child.get("alt"))
        else:
            parts.append(text_of(child))
    return " ".join(" ".join(parts).split())


def name_of(node: Node, ids: dict[str, Node], labels: dict[str, str]) -> str:
    referenced = " ".join(text_of(ids[i]) or ids[i].get("aria-label") for i in node.get("aria-labelledby").split() if i in ids)
    if referenced.strip():
        return referenced.strip()
    if node.get("aria-label"):
        return node.get("aria-label")
    if node.tag in {"input", "select", "textarea", "meter", "progress", "output"}:
        if node.get("type").lower() in {"submit", "reset"}:
            return node.get("value") or node.get("type")
        if node.get("type").lower() == "button":
            return node.get("value") or node.get("title")
        if node.get("type").lower() == "image":
            return node.get("alt") or node.get("title")
        wrapper = next((text_of(a) for a in node.ancestors() if a.tag == "label"), "")
        return labels.get(node.get("id"), "") or wrapper or node.get("title")
    if node.tag in {"img", "area"}:
        return node.get("alt") or node.get("title")
    return text_of(node) or node.get("title")


TEX = re.compile(r"\\[A-Za-z]+|[\^_]\{|\w[\^_]\w")


def is_raw_tex(node: Node) -> bool:
    """MathML that holds TeX as plain text, so it has no fractions, roots or powers to speak or braille."""
    parts = [n for n in node.walk() if not n.tag.startswith("annotation") and not any(a.tag.startswith("annotation") for a in n.ancestors())]
    leaves = [text_of(n) for n in parts if n.tag in {"mtext", "mi", "mo", "mn", "ms"}] or [text_of(node)]
    return any(TEX.search(leaf) for leaf in leaves)


def scan_html(path: str, source: str) -> list[Finding]:
    """Raises ``Indeterminate`` when the page cannot be read completely."""
    try:
        return _scan_html(path, source)
    except (ValueError, RecursionError, AssertionError) as exc:
        raise Indeterminate(f"the HTML could not be read: {exc or type(exc).__name__}") from exc


def _scan_html(path: str, source: str) -> list[Finding]:
    builder = TreeBuilder()
    builder.feed(source)
    builder.close()
    nodes = list(builder.root.walk())
    found: list[Finding] = []

    def add(node: Node | None, check: str, level: str, criterion: str, message: str) -> None:
        found.append(Finding(path, node.line if node else 1, check, level, criterion, message))

    ids: dict[str, Node] = {}
    repeated: dict[str, Node] = {}
    for node in nodes:
        key = node.get("id")
        if key and key in ids:
            repeated.setdefault(key, node)
        elif key:
            ids[key] = node
    labels = {n.get("for"): text_of(n) for n in nodes if n.tag == "label" and n.get("for")}

    root = next((n for n in nodes if n.tag == "html"), None)
    if root is None or not root.get("lang"):
        add(root, "page-language", FLOOR, "WCAG 3.1.1", "The page does not name its language, so speech and braille may use the wrong rules.")
    for node in nodes:
        if "lang" in node.attrs and node.get("lang") and not LANG.match(node.get("lang")):
            add(node, "language-code", FLOOR, "WCAG 3.1.1, 3.1.2", f"{node.get('lang')!r} is not a language code.")
    title = next((n for n in nodes if n.tag == "title" and not any(a.tag == "svg" for a in n.ancestors())), None)
    if title is None or not text_of(title):
        add(title, "page-title", FLOOR, "WCAG 2.4.2", "The page has no title.")

    visible = [n for n in nodes if not is_hidden(n)]
    exposed = [n for n in visible if not aria_hidden(n)]

    for node in exposed:
        tag, role = node.tag, node.get("role").split(" ")[0].lower()
        decorative = role in {"presentation", "none"}
        if tag == "img" or (tag == "area" and node.get("href")):
            if "alt" not in node.attrs and not decorative and not node.get("aria-label") and not node.get("aria-labelledby"):
                add(node, "text-alternative", FLOOR, "WCAG 1.1.1", "The image has no text alternative. Use alt=\"\" only if it is decorative.")
            elif node.get("alt") and PLACEHOLDER.search(node.get("alt")):
                add(node, "text-alternative", FLOOR, "WCAG 1.1.1", f"The text alternative {node.get('alt')!r} is a placeholder or file name.")
        if role == "img" and tag != "img" and not name_of(node, ids, labels):
            add(node, "text-alternative", FLOOR, "WCAG 1.1.1", "An element with role=\"img\" has no name.")
        if tag == "svg" and not role and not node.get("aria-label") and not any(
            a.tag in {"a", "button"} or a.get("role") == "img" for a in node.ancestors()) and not any(c.tag == "title" for c in node.walk()):
            add(node, "text-alternative", FLOOR, "WCAG 1.1.1", "The drawing has no name. Name it with role=\"img\" and aria-label, or hide it with aria-hidden=\"true\".")
        if tag in {"input", "select", "textarea"} and node.get("type").lower() != "hidden" and not name_of(node, ids, labels):
            add(node, "control-name", FLOOR, "WCAG 1.3.1, 4.1.2", f"The {tag} has no label.")
        if (tag == "button" or role in WIDGET_ROLES) and tag not in {"input", "select", "textarea"} and not name_of(node, ids, labels):
            add(node, "control-name", FLOOR, "WCAG 4.1.2", "The control has no name to speak or show in braille.")
        if tag == "a" and "href" in node.attrs:
            name = name_of(node, ids, labels)
            if not name:
                add(node, "link-name", FLOOR, "WCAG 2.4.4, 4.1.2", "The link has no text.")
            elif name.lower().strip(" .…>»") in VAGUE:
                add(node, "link-purpose", COMFORT, "WCAG 2.4.9 (AAA)", f"The link text {name!r} says nothing when read from a list of links.")
        if tag in {"iframe", "frame"} and not (node.get("title") or node.get("aria-label")):
            add(node, "frame-title", FLOOR, "WCAG 4.1.2", "The frame has no title.")
        if tag in HEADINGS and not name_of(node, ids, labels):
            add(node, "heading-empty", FLOOR, "WCAG 1.3.1", "The heading is empty.")
        if tag == "table" and not decorative:
            cells = [n for n in node.walk() if n.tag in {"td", "th"}]
            if cells and not any(n.tag == "th" or n.get("role") in {"columnheader", "rowheader"} for n in cells):
                add(node, "table-headers", FLOOR, "WCAG 1.3.1", "The table has no header cells.")
            elif cells and not (any(n.tag == "caption" for n in node.walk()) or name_of_table(node, ids)):
                add(node, "table-name", COMFORT, "AES-ACC-001", "The table has no caption, so a listener cannot tell what it is before entering it.")
        if role in {"table", "grid"} and tag != "table" and not any(n.tag == "tr" or n.get("role") == "row" for n in node.walk()):
            add(node, "table-rows", FLOOR, "WCAG 1.3.1", "This is called a table but has no rows, so its cells run together as plain text.")
        if tag == "math" and is_raw_tex(node):
            add(node, "math-structure", CATALYST, "AES-ACC-001 mathematics", "The equation is LaTeX code inside MathML, so speech and braille get the code instead of the mathematics.")
        if tag == "video" and not any(c.tag == "track" and c.get("kind").lower() in {"captions", "subtitles"} for c in node.walk()):
            add(node, "captions", FLOOR, "WCAG 1.2.2", "The video has no captions track.")
        if tag in {"video", "audio"} and "autoplay" in node.attrs and "muted" not in node.attrs and "controls" not in node.attrs:
            add(node, "autoplay-sound", FLOOR, "WCAG 1.4.2", "Sound starts by itself, over speech output, with no control to stop it.")
        if tag in {"marquee", "blink"}:
            add(node, "moving-text", FLOOR, "WCAG 2.2.2", f"<{tag}> moves and cannot be paused.")
        if ("onclick" in node.attrs or "onmousedown" in node.attrs) and tag not in INTERACTIVE and (
                role not in WIDGET_ROLES or "tabindex" not in node.attrs):
            add(node, "keyboard", FLOOR, "WCAG 2.1.1, 4.1.2", f"The <{tag}> reacts to a click but not to a keyboard or switch.")
        for attribute in ("aria-labelledby", "aria-describedby"):
            missing = [i for i in node.get(attribute).split() if i not in ids]
            if missing:
                add(node, "broken-reference", FLOOR, "WCAG 1.3.1, 4.1.2", f"{attribute} points to {', '.join(missing)}, which is not on the page.")
        if tag == "label" and node.get("for") and node.get("for") not in ids:
            add(node, "broken-reference", FLOOR, "WCAG 1.3.1", f"The label is for {node.get('for')!r}, which is not on the page.")
        if node.get("tabindex").lstrip("+").isdecimal() and int(node.get("tabindex")) > 0:
            add(node, "focus-order", FLOOR, "WCAG 2.4.3", "A tabindex above 0 moves this out of reading order.")

    for node in visible:
        focusable = (node.tag in {"button", "select", "textarea"} or (node.tag == "input" and node.get("type") != "hidden")
                     or (node.tag == "a" and "href" in node.attrs)) and "disabled" not in node.attrs and node.get("tabindex") != "-1"
        if focusable and aria_hidden(node):
            add(node, "hidden-focus", FLOOR, "WCAG 4.1.2", "The keyboard reaches this, but it is hidden from speech and braille.")

    used = {i for n in nodes for a in ("aria-labelledby", "aria-describedby", "for") for i in n.get(a).split()}
    for key, node in repeated.items():
        if key in used:
            add(node, "duplicate-id", FLOOR, "WCAG 1.3.1, 4.1.2", f"The id {key!r} is used twice and something refers to it.")

    headings = [(int(n.tag[1]), n) for n in exposed if n.tag in HEADINGS]
    if not any(level == 1 for level, _ in headings):
        add(None, "heading-structure", CATALYST, "WCAG 2.4.6", "The page has no main heading (h1).")
    previous = 0
    for level, node in headings:
        if previous and level > previous + 1:
            add(node, "heading-structure", CATALYST, "WCAG 2.4.6", f"The heading level jumps from {previous} to {level}.")
        previous = level

    if not any(n.tag == "main" or n.get("role") == "main" for n in exposed):
        add(None, "main-landmark", CATALYST, "WCAG 2.4.1", "There is no main landmark to jump to.")

    for node in nodes:
        if node.tag != "meta":
            continue
        content = node.get("content").lower().replace(" ", "")
        if node.get("name").lower() == "viewport":
            scale = re.search(r"maximum-scale=(\d*\.?\d+)", content)
            if "user-scalable=no" in content or "user-scalable=0" in content or (scale and float(scale.group(1)) < 2):
                add(node, "zoom", FLOOR, "WCAG 1.4.4", "The page stops readers from enlarging it.")
        if node.get("http-equiv").lower() == "refresh":
            delay = re.match(r"\d+", content)
            if delay and int(delay.group()) > 0:
                add(node, "timed-refresh", FLOOR, "WCAG 2.2.1", "The page changes by itself after a delay.")
    return sorted(found)


def name_of_table(node: Node, ids: dict[str, Node]) -> bool:
    return bool(node.get("aria-label") or any(i in ids for i in node.get("aria-labelledby").split())
                or any(a.tag == "figure" and any(c.tag == "figcaption" for c in a.walk()) for a in node.ancestors()))


# ---- PDF --------------------------------------------------------------------------------

PDF_HEADINGS = {f"H{i}": i for i in range(1, 7)}
SHOW_TEXT = {"Tj", "TJ", "'", '"'}
MAX_NODES = 500_000


def scan_pdf(path: str, file: Path) -> list[Finding]:
    """Raises ``Indeterminate`` when the file cannot be read completely."""
    try:
        import pikepdf
    except ImportError as exc:
        raise Indeterminate("pikepdf is not installed, so the PDF was not checked") from exc
    found: list[Finding] = []

    def add(page: int, check: str, level: str, criterion: str, message: str) -> None:
        found.append(Finding(path, page, check, level, criterion, message))

    try:
        pdf = pikepdf.open(file)
    except pikepdf.PasswordError:
        add(0, "locked", FLOOR, "WCAG 1.3.1, 4.1.2", "The file needs a password to open.")
        return found
    except pikepdf.PdfError as exc:
        raise Indeterminate(f"the PDF could not be read: {exc}") from exc

    with pdf:
        try:
            _scan_open_pdf(pikepdf, pdf, add)
        except (pikepdf.PdfError, RecursionError, ValueError, TypeError, AttributeError, KeyError) as exc:
            raise Indeterminate(f"the PDF structure could not be read: {type(exc).__name__}: {exc}") from exc
    return sorted(found)


class Indeterminate(RuntimeError):
    """The check could not run completely, so there is no result."""


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _scan_open_pdf(pikepdf: Any, pdf: Any, add: Any) -> None:
    root = pdf.Root
    if pdf.is_encrypted:
        if not pdf.allow.accessibility:
            add(0, "locked", FLOOR, "WCAG 1.3.1, 4.1.2; PDF/UA 7.16", "The security settings keep screen readers and braille displays out.")
        if not pdf.allow.extract:
            add(0, "copy-blocked", CATALYST, "AES-ACC-001 open data", "The security settings stop readers copying the text into a tool that works for them.")

    if not _text(root.get("/Lang")):
        add(0, "document-language", FLOOR, "WCAG 3.1.1", "The document does not name its language, so speech and braille may use the wrong rules.")
    elif not LANG.match(_text(root.get("/Lang"))):
        add(0, "language-code", FLOOR, "WCAG 3.1.1", f"{_text(root.get('/Lang'))!r} is not a language code.")

    with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as meta:
        xmp_title, claims_ua = _text(meta.get("dc:title")), _text(meta.get("pdfuaid:part"))
    if not xmp_title and not _text(pdf.docinfo.get("/Title")):
        add(0, "document-title", FLOOR, "WCAG 2.4.2", "The document has no title.")
    elif not xmp_title:
        add(0, "document-title", CATALYST, "PDF/UA 7.1", "The title is missing from the XMP metadata.")
    preferences = root.get("/ViewerPreferences")
    if preferences is None or not bool(preferences.get("/DisplayDocTitle", False)):
        add(0, "show-title", CATALYST, "PDF/UA 7.1", "The window shows the file name instead of the title.")

    marked = root.get("/MarkInfo") is not None and bool(root.MarkInfo.get("/Marked", False))
    tree = root.get("/StructTreeRoot")
    tagged = marked and tree is not None and tree.get("/K") is not None
    if not tagged:
        add(0, "tags", FLOOR, "WCAG 1.3.1, 1.3.2; PDF/UA 7.1", "The document has no tags, so headings, lists, tables and reading order are lost.")
    elif not claims_ua:
        add(0, "pdf-ua-identifier", COMFORT, "PDF/UA 5", "The file does not say that it follows PDF/UA. Add that only after checking it against PDF/UA.")

    linked: set[tuple[int, int]] = set()
    described: set[int] = set()
    if tagged:
        linked, described = _scan_tags(pikepdf, tree, {p.objgen: i for i, p in enumerate(pdf.pages, 1)}, add)

    empty_pages, untagged_pages, unreadable = [], [], {}
    for number, page in enumerate(pdf.pages, 1):
        text, loose, images, fonts = _page_text(pikepdf, page)
        if images and not text and number in described:
            add(number, "picture-page", COMFORT, "WCAG 1.4.5", "The page is only pictures, with descriptions. A person should confirm that they carry any words shown.")
        elif images and not text:
            empty_pages.append(number)
        if tagged and loose:
            untagged_pages.append(number)
        for font in fonts:
            unreadable.setdefault(font, number)
        annotations = [a for a in page.obj.get("/Annots", []) if a is not None]
        shown = [a for a in annotations if not int(a.get("/F", 0)) & 2 and a.get("/Subtype") != "/Popup"]
        if shown and page.obj.get("/Tabs") != "/S":
            add(number, "tab-order", CATALYST, "PDF/UA 7.18.3; WCAG 2.4.3", "The keyboard order of links and fields is not set to follow the structure.")
        for item in shown:
            if item.get("/Subtype") == "/Link":
                if tagged and item.objgen not in linked:
                    add(number, "link-tag", FLOOR, "WCAG 1.3.1, 4.1.2; PDF/UA 7.18.5", "A link is not tagged as a link.")
                if not _text(item.get("/Contents")):
                    # The rule is in PDF/UA-1. A PDF/UA-2 file is only advised.
                    add(number, "link-description", COMFORT if claims_ua == "2" else CATALYST, "PDF/UA-1 7.18.5", "A link has no description of where it goes.")
            if item.get("/Subtype") == "/Widget":
                parent = item.get("/Parent")
                if not _text(item.get("/TU")) and not (parent is not None and _text(parent.get("/TU"))):
                    add(number, "field-name", FLOOR, "WCAG 1.3.1, 4.1.2", "A form field has no description.")
    for number in empty_pages:
        add(number, "image-only-page", FLOOR, "WCAG 1.1.1, 1.4.5", "The page is a picture with no real text, so there is nothing to speak, enlarge or show in braille.")
    for number in untagged_pages:
        add(number, "untagged-text", FLOOR, "WCAG 1.3.1; PDF/UA 7.1", "Text on this page is neither tagged nor marked as decoration, so it may be skipped.")
    for font, number in unreadable.items():
        add(number, "unreadable-font", FLOOR, "WCAG 1.3.1; PDF/UA 7.21.7", f"The font {font} does not say which characters its shapes stand for, so its text may be spoken or brailled as nonsense.")
    if len(pdf.pages) >= 10 and root.get("/Outlines") is None:
        add(0, "bookmarks", CATALYST, "WCAG 2.4.5", "A document of 10 pages or more has no bookmarks.")


def _scan_tags(pikepdf: Any, tree: Any, pages: dict[tuple[int, int], int], add: Any) -> tuple[set[tuple[int, int]], set[int]]:
    """Links that have a tag, and pages that have a figure with a description."""
    roles = {str(k): str(v) for k, v in dict(tree.get("/RoleMap", {})).items()}
    linked: set[tuple[int, int]] = set()
    described: set[int] = set()
    previous, headings, count = 0, 0, 0

    def standard(name: str) -> str:
        for _ in range(20):
            if name not in roles or roles[name] == name:
                break
            name = roles[name]
        return name.lstrip("/")

    stack: list[tuple[Any, int, tuple[str, ...], list[bool] | None]] = [(tree, 0, (), None)]
    tables: list[tuple[int, list[bool]]] = []
    while stack:
        node, page, above, table = stack.pop()
        count += 1
        if count > MAX_NODES:
            raise ValueError("the tag tree is too large or loops")
        if not isinstance(node, pikepdf.Dictionary):
            continue
        if node.get("/Pg") is not None:
            page = pages.get(node.Pg.objgen, page)
        if node.get("/Type") == "/OBJR":
            if "Link" in above and node.get("/Obj") is not None:
                linked.add(node.Obj.objgen)
            continue
        kind = standard(str(node.get("/S"))) if node.get("/S") is not None else ""
        if kind == "Figure" and not _text(node.get("/Alt")) and not _text(node.get("/ActualText")):
            add(page, "text-alternative", FLOOR, "WCAG 1.1.1; PDF/UA 7.3", "A figure has no text alternative.")
        if kind == "Figure" and _text(node.get("/Alt")) and PLACEHOLDER.search(_text(node.get("/Alt"))):
            add(page, "text-alternative", FLOOR, "WCAG 1.1.1", f"The text alternative {_text(node.get('/Alt'))!r} is a placeholder or file name.")
        if kind == "Formula" and not any(_text(node.get(k)) for k in ("/Alt", "/ActualText")) and node.get("/AF") is None:
            add(page, "formula-alternative", FLOOR, "WCAG 1.1.1; PDF/UA 7.7", "A formula has no text alternative or attached MathML.")
        if kind == "Table":
            table = [False]
            tables.append((page, table))
        if kind == "TH" and table is not None:
            table[0] = True
        if kind in PDF_HEADINGS or kind == "H":
            headings += 1
        if kind in PDF_HEADINGS:
            if previous and PDF_HEADINGS[kind] > previous + 1:
                add(page, "heading-structure", CATALYST, "PDF/UA 7.4.2", f"The heading level jumps from {previous} to {PDF_HEADINGS[kind]}.")
            elif not previous and PDF_HEADINGS[kind] != 1:
                add(page, "heading-structure", CATALYST, "PDF/UA 7.4.2", f"The first heading is level {PDF_HEADINGS[kind]}, not 1.")
            previous = PDF_HEADINGS[kind]
        children = node.get("/K")
        if children is None:
            continue
        items = list(children) if isinstance(children, pikepdf.Array) else [children]
        description = _text(node.get("/Alt")) or _text(node.get("/ActualText"))
        filled = any(isinstance(i, int) or (isinstance(i, pikepdf.Dictionary) and i.get("/S") is None) for i in items)
        if kind == "Figure" and filled and description and not PLACEHOLDER.search(description):
            described.add(page)
            described |= {pages.get(i.Pg.objgen, page) for i in items if isinstance(i, pikepdf.Dictionary) and i.get("/Pg") is not None}
        stack.extend((item, page, above + (kind,), table) for item in reversed(items))
    for page, header in tables:
        if not header[0]:
            add(page, "table-headers", FLOOR, "WCAG 1.3.1; PDF/UA 7.5", "A table has no header cells.")
    if not headings:
        add(0, "no-headings", CATALYST, "WCAG 2.4.6", "No headings are tagged, so there is no way to skim by listening.")
    return linked, described


def _page_text(pikepdf: Any, page: Any) -> tuple[bool, bool, bool, set[str]]:
    """Whether the page shows text, shows any outside a tag, has images, and its unreadable fonts."""
    text = loose = images = False
    fonts: set[str] = set()

    def read(stream: Any, resources: Any, inside: bool, depth: int, seen: frozenset[Any]) -> None:
        nonlocal text, loose, images
        if depth > 12:
            raise ValueError("form content is nested too deeply")
        marks: list[bool] = []
        font = None
        invisible = False
        for operands, operator in pikepdf.parse_content_stream(stream):
            op = str(operator)
            if op in {"BDC", "BMC"}:
                tag = str(operands[0]) if operands else ""
                properties = operands[1] if len(operands) > 1 else None
                if isinstance(properties, pikepdf.Name) and resources is not None:
                    properties = resources.get("/Properties", {}).get(str(properties))
                marks.append(tag == "/Artifact" or (isinstance(properties, pikepdf.Dictionary) and "/MCID" in properties))
            elif op == "EMC":
                if marks:
                    marks.pop()
            elif op == "Tf" and resources is not None:
                font = resources.get("/Font", {}).get(str(operands[0]))
            elif op == "Tr":
                invisible = int(operands[0]) == 3
            elif op in SHOW_TEXT:
                if not _shows_something(pikepdf, operands[-1]):
                    continue
                text = True
                if not (inside or any(marks)):
                    loose = True
                if font is not None and not _font_is_readable(font) and not invisible:
                    fonts.add(_text(font.get("/BaseFont")).lstrip("/") or "with no name")
            elif op == "INLINE IMAGE":
                images = True
            elif op == "Do" and resources is not None:
                form = resources.get("/XObject", {}).get(str(operands[0]))
                if form is None:
                    continue
                if form.get("/Subtype") == "/Image":
                    images = True
                elif form.get("/Subtype") == "/Form" and form.objgen not in seen:
                    read(form, form.get("/Resources", resources), inside or any(marks), depth + 1, seen | {form.objgen})

    read(page, page.obj.get("/Resources") if "/Resources" in page.obj else getattr(page, "resources", None), False, 0, frozenset())
    return text, loose, images, fonts


def _shows_something(pikepdf: Any, operand: Any) -> bool:
    parts = operand if isinstance(operand, pikepdf.Array) else [operand]
    return any(isinstance(p, pikepdf.String) and bytes(p).strip(b" \x00") for p in parts)


def _font_is_readable(font: Any) -> bool:
    """Whether software can turn the font's codes back into characters."""
    if font.get("/ToUnicode") is not None:
        return True
    if font.get("/Subtype") == "/Type0":
        return str(font.get("/Encoding", "")) not in {"/Identity-H", "/Identity-V"}
    encoding = font.get("/Encoding")
    if font.get("/Subtype") == "/Type3":
        return False
    descriptor = font.get("/FontDescriptor")
    symbolic = descriptor is not None and bool(int(descriptor.get("/Flags", 0)) & 4)
    return encoding is not None or not symbolic


# ---- waivers, reports and the command line ----------------------------------------------


def load_waivers(path: Path, today: dt.date) -> list[dict[str, Any]]:
    """A waiver needs an owner, a reason and an end date within a year."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["schema"] != WAIVER_SCHEMA or not isinstance(data["waivers"], list):
            raise ValueError(f"schema must be {WAIVER_SCHEMA} with a list of waivers")
        for item in data["waivers"]:
            for field in ("path", "check", "owner", "reason", "plan"):
                if not isinstance(item[field], str) or not item[field].strip() or item[field].strip() == "*":
                    raise ValueError(f"every waiver names one {field}")
            granted, expires = (dt.date.fromisoformat(item[k]) for k in ("granted", "expires"))
            if not granted <= expires <= granted + dt.timedelta(days=WAIVER_MAX_DAYS):
                raise ValueError(f"a waiver lasts at most {WAIVER_MAX_DAYS} days")
            if granted > today:
                raise ValueError("a waiver cannot start in the future")
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise Indeterminate(f"the waiver file {path} is not valid: {exc}") from exc
    return data["waivers"]


def apply_waivers(findings: list[Finding], waivers: list[dict[str, Any]], today: dt.date) -> list[Finding]:
    current = {(w["path"], w["check"]): w for w in waivers if dt.date.fromisoformat(w["expires"]) >= today}
    return [replace(f, waived=current[(f.path, f.check)]["expires"]) if (f.path, f.check) in current else f for f in findings]


def discover(root: Path, targets: list[str]) -> list[Path]:
    files: set[Path] = set()
    for target in targets or ["."]:
        place = (root / target).resolve()
        if not place.is_relative_to(root):
            raise Indeterminate(f"{target} is outside the repository")
        if not place.exists():
            raise Indeterminate(f"{target} does not exist")
        candidates = [place] if place.is_file() else place.rglob("*")
        files |= {f for f in candidates if f.is_file() and f.suffix.lower() in {".html", ".htm", ".xhtml", ".pdf"}
                  and not SKIP_DIRS & set(f.relative_to(root).parts)}
    return sorted(files)


def scan(root: Path, targets: list[str], waiver_file: Path, today: dt.date) -> dict[str, Any]:
    findings: list[Finding] = []
    problems: list[str] = []
    files: list[Path] = []
    try:
        files = discover(root, targets)
        waivers = load_waivers(waiver_file, today)
    except Indeterminate as exc:
        problems.append(str(exc))
        waivers = []
    if not files and not problems:
        problems.append("no HTML or PDF files were found, so nothing was checked")
    for file in files:
        relative = file.relative_to(root).as_posix()
        try:
            if file.suffix.lower() == ".pdf":
                findings += scan_pdf(relative, file)
            else:
                findings += scan_html(relative, file.read_text(encoding="utf-8"))
        except (Indeterminate, OSError, UnicodeDecodeError) as exc:
            problems.append(f"{relative}: {exc}")
    return summarize([f.relative_to(root).as_posix() for f in files], apply_waivers(findings, waivers, today), problems)


def summarize(files: list[str], findings: list[Finding], problems: list[str], browser: bool = False) -> dict[str, Any]:
    def blocks(level: str) -> int:
        return sum(f.level == level and not f.waived for f in findings)

    outcome = "indeterminate" if problems else "violation" if blocks(FLOOR) or blocks(CATALYST) else "pass"
    kinds = {"pdf" if f.lower().endswith(".pdf") else "html" for f in files}
    return {
        "standard": STANDARD, "outcome": outcome, "files": files, "problems": problems,
        "counts": {"floor": blocks(FLOOR), "catalyst": blocks(CATALYST), "comfort": blocks(COMFORT),
                   "waived": sum(bool(f.waived) for f in findings)},
        "findings": [asdict(f) for f in sorted(findings)],
        "standards_checked": standards_checked(kinds, browser),
        "still_needs_a_person": {k: list(HUMAN_CHECKS[k]) for k in sorted(kinds)},
        "claim": "No automated result shows that a file is accessible or conforms to Section 508.",
    }


def render(report: dict[str, Any], name: str) -> str:
    """Markdown in headings and lists, not tables, so the report reads well aloud."""
    counts = report["counts"]
    lead = {"pass": "No automated failure was found.", "violation": "Failures were found.",
            "indeterminate": "The check did not finish, so there is no result."}[report["outcome"]]
    lines = [f"# Accessibility report: {name}", "", f"**{lead}** {report['claim']}", "",
             f"- Outcome: {report['outcome']}", f"- Files checked: {len(report['files'])}",
             f"- Section 508 floor (WCAG 2.0 AA): {counts['floor']} open",
             f"- Catalyst bar (WCAG 2.2 AA, PDF/UA and AES-ACC-001): {counts['catalyst']} more open",
             f"- Reading comfort: {counts['comfort']} suggestions", f"- Waived for now: {counts['waived']}", ""]
    lines += ["## Standards checked", ""]
    if report["standards_checked"]:
        lines += ["Software tests only part of each criterion or clause named here.", ""]
        for kind, standards in report["standards_checked"].items():
            lines += [f"### {kind.upper()} files", "", *(f"- {s}" for s in standards), ""]
        lines += ["### Not checked", "", *(f"- {s}" for s in NOT_CHECKED), "- Every criterion and clause not named above.", ""]
    else:
        lines += ["None, because no file was checked.", ""]
    if report["problems"]:
        lines += ["## Could not be checked", "", *(f"- {p}" for p in report["problems"]), ""]
    titles = {FLOOR: "Section 508 floor", CATALYST: "Catalyst bar", COMFORT: "Reading comfort"}
    for level, title in titles.items():
        chosen = [f for f in report["findings"] if f["level"] == level]
        if not chosen:
            continue
        lines += [f"## {title}", ""]
        for path in sorted({f["path"] for f in chosen}):
            lines += [f"### {path}", ""]
            grouped: dict[tuple[str, str, str, str], list[int]] = {}
            for f in chosen:
                if f["path"] == path:
                    grouped.setdefault((f["check"], f["criterion"], f["message"], f["waived"]), []).append(f["line"])
            unit = "page" if path.lower().endswith(".pdf") else "line"
            for (check, criterion, message, waived), places in grouped.items():
                spots = sorted({p for p in places if p})
                where = f" At {unit} {', '.join(map(str, spots[:12]))}{' and more' if len(spots) > 12 else ''}." if spots else ""
                times = f" Found {len(places)} times." if len(places) > 1 else ""
                note = f" Waived until {waived}." if waived else ""
                lines.append(f"- {message}{where}{times}{note} ({check}; {criterion})")
            lines.append("")
    lines += ["## Still needs a person", "", "Software cannot make these checks:", ""]
    for kind, checks in report["still_needs_a_person"].items():
        lines += [f"### {kind.upper()} files", "", *(f"- {c}" for c in checks), ""]
    return "\n".join(lines).rstrip() + "\n"


def exit_code(outcome: str, report_only: bool) -> int:
    return 0 if report_only else {"pass": 0, "violation": 1}.get(outcome, 2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path, help="governed repository checkout")
    parser.add_argument("targets", nargs="*", help="files or folders in it; default: everything")
    parser.add_argument("--repo-name", default="")
    parser.add_argument("--waivers", type=Path, help="default: docs/engineering/AES-ACC-001-waivers.json")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--report-only", action="store_true", help="always exit 0")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    report = scan(root, args.targets, args.waivers or root / "docs/engineering/AES-ACC-001-waivers.json", dt.date.today())
    sys.stdout.write(json.dumps(report, indent=2) + "\n" if args.format == "json" else render(report, args.repo_name or root.name))
    return exit_code(report["outcome"], args.report_only)


if __name__ == "__main__":
    sys.exit(main())
