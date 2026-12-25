#!/usr/bin/env python3
"""AES-ACC-001 conversion check: nothing may be lost silently.

Compares a source document with what was made from it and reports every figure,
figure description, table, table cell, heading, list item, equation, web link,
language label and block of text that did not come through. Reads HTML, EPUB,
Word (.docx), Markdown, LaTeX (.tex) and PDF in any combination:

    aes_acc_001_compare.py ROOT --source manual.pdf --pages 1-100 out.html out.epub

A converter can declare what it could not carry over in ``OUTPUT.losses.json``.
A declared loss is reported but does not fail; an undeclared one does.

A scan or an untagged PDF does not say what it contains, so it cannot be a
source by itself. A person counts its parts in an inventory file, given with
``--inventory``. Without one the outcome is ``indeterminate``.

Counting cannot show that the right things came through in the right order.
Every report says what a person still has to compare. Exit codes: 0 pass,
1 violation, 2 indeterminate; ``--report-only`` always exits 0.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import posixpath
import re
import sys
from typing import Any, Iterator
import urllib.parse
from xml.etree import ElementTree
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

import aes_acc_001_scan as base  # noqa: E402
from aes_acc_001_scan import CATALYST, FLOOR, Finding, Indeterminate, Node  # noqa: E402

LOSSES_SCHEMA = "aes.acc-001-losses.v1"
INVENTORY_SCHEMA = "aes.acc-001-inventory.v1"
KINDS = {
    "figure": "figures", "figure-description": "figure descriptions", "table": "tables", "table-cell": "table cells",
    "heading": "headings", "list-item": "list items", "equation": "equations", "math-structure": "equations with real structure",
    "web-link": "web links",
}
TEXT_KEPT = 0.95  # share of the source's words that must come through in the same language
SAME_TEXT = 0.60  # above this share, text labelled as another language was not translated
MAX_PART = 64 * 1024 * 1024
MAX_PARTS_TOTAL = 512 * 1024 * 1024
WORD = re.compile(r"[^\W\d_]{2,}|\d+(?:[.,]\d+)*")

HUMAN_CHECKS = (
    "Read both side by side: the order holds, and each caption and label is with the right figure or table.",
    "Check that figure descriptions are true, above all any that software wrote.",
    "Check numbers, units, tolerances, warnings and symbols against the source.",
    "If the text was translated, have someone who reads both languages check it.",
)


@dataclass
class Contents:
    """What a document holds. ``unknown`` names the kinds the file cannot tell us."""
    counts: Counter[str] = field(default_factory=Counter)
    links: set[str] = field(default_factory=set)
    language: str = ""
    words: Counter[str] = field(default_factory=Counter)
    unknown: set[str] = field(default_factory=set)


def words_of(text: str) -> Counter[str]:
    return Counter(w.lower() for w in WORD.findall(text.replace("\u00ad", "")))


def is_web(link: str) -> bool:
    return link.lower().startswith(("http://", "https://", "mailto:"))


# ---- HTML and EPUB ----------------------------------------------------------------------

MATH_TAGS = {"math", "mi", "mn", "mo", "ms", "mtext", "annotation"}


def add_html(contents: Contents, source: str) -> None:
    builder = base.TreeBuilder()
    builder.feed(source)
    builder.close()
    text: list[str] = []

    def visit(node: Node, pictured: bool) -> None:
        tag, role = node.tag, node.get("role").split(" ")[0].lower()
        if base.hides(node):
            return
        mark = contents.counts
        if tag == "html" and not contents.language:
            contents.language = node.get("lang") or node.get("xml:lang")
        if tag == "img" or role == "img" or (tag == "svg" and node.get("aria-hidden") != "true"):
            decorative = tag == "img" and "alt" in node.attrs and not node.get("alt")
            if not pictured and not decorative and role not in {"presentation", "none"}:
                mark["figure"] += 1
                name = node.get("alt") or node.get("aria-label") or " ".join(
                    base.text_of(c) for c in node.walk() if c.tag == "title")
                if name.strip() and not base.PLACEHOLDER.search(name.strip()):
                    mark["figure-description"] += 1
            pictured = True
        if (tag == "table" and role not in {"presentation", "none"}) or role in {"table", "grid"}:
            mark["table"] += 1
        if tag in {"td", "th"} or role in {"cell", "gridcell", "columnheader", "rowheader"}:
            mark["table-cell"] += 1
        if (tag in base.HEADINGS or role == "heading") and base.text_of(node):
            mark["heading"] += 1
        if tag in {"li", "dt"} or role == "listitem":
            mark["list-item"] += 1
        if (tag == "math" or role == "math") and not any(a.tag == "math" or a.get("role") == "math" for a in node.ancestors()):
            mark["equation"] += 1
            maths = [node] if tag == "math" else [n for n in node.walk() if n.tag == "math"]
            if maths and not any(base.is_raw_tex(n) for n in maths):
                mark["math-structure"] += 1
        if tag == "a" and is_web(node.get("href")):
            contents.links.add(node.get("href"))
        for child in node.children:
            if isinstance(child, str):
                # Notation differs between formats, so equations are counted, not compared as words.
                if tag not in MATH_TAGS:
                    text.append(child)
            else:
                visit(child, pictured)
        text.append(" ")

    visit(builder.root, False)
    contents.words += words_of("".join(text))


def read_html(path: Path) -> Contents:
    contents = Contents()
    add_html(contents, path.read_text(encoding="utf-8"))
    return contents


class Package:
    """A zip file read with limits on size and without DTDs."""

    def __init__(self, path: Path) -> None:
        self.zip = zipfile.ZipFile(path)
        if sum(i.file_size for i in self.zip.infolist()) > MAX_PARTS_TOTAL:
            raise Indeterminate("the file unpacks to more than the size limit")

    def read(self, name: str) -> bytes:
        if self.zip.getinfo(name).file_size > MAX_PART:
            raise Indeterminate(f"{name} is over the size limit")
        return self.zip.read(name)

    def xml(self, name: str) -> ElementTree.Element:
        data = self.read(name)
        if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
            raise Indeterminate(f"{name} declares a document type, which is not read")
        return ElementTree.fromstring(data)


def read_epub(path: Path) -> Contents:
    contents = Contents()
    package = Package(path)
    container = package.xml("META-INF/container.xml")
    rootfile = next((e.get("full-path", "") for e in container.iterfind(".//{*}rootfile")), "")
    opf = package.xml(rootfile)
    contents.language = next(((e.text or "").strip() for e in opf.iter("{http://purl.org/dc/elements/1.1/}language")), "")
    files = {e.get("id"): e for e in opf.iterfind(".//{*}manifest/{*}item")}
    spine = [files.get(e.get("idref")) for e in opf.iterfind(".//{*}spine/{*}itemref")]
    pages = [e for e in spine if e is not None and "nav" not in e.get("properties", "").split()]
    if not pages or None in spine:
        raise Indeterminate("the EPUB reading order is empty or points to a missing file")
    labels = set()
    for item in pages:
        name = posixpath.normpath(posixpath.join(posixpath.dirname(rootfile), urllib.parse.unquote(item.get("href", ""))))
        part = Contents()
        add_html(part, package.read(name).decode("utf-8"))
        contents.counts += part.counts
        contents.links |= part.links
        contents.words += part.words
        labels.add(part.language)
    # Reading systems speak the page's own label first.
    if len(labels) == 1 and labels != {""}:
        contents.language = labels.pop()
    return contents


# ---- Markdown ---------------------------------------------------------------------------

def read_markdown(path: Path) -> Contents:
    """Common Markdown: ATX and underlined headings, lists, pipe tables, pictures, links and TeX."""
    contents = Contents()
    mark = contents.counts
    lines = path.read_text(encoding="utf-8").splitlines()
    if lines and lines[0].strip() == "---" and "---" in (line.strip() for line in lines[1:]):
        end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
        for line in lines[1:end]:
            match = re.match(r"lang(?:uage)?:\s*[\"']?([A-Za-z-]+)", line)
            contents.language = match[1] if match else contents.language
        lines = lines[end + 1:]
    kept_lines: list[str] = []
    fence = ""
    for line in lines:
        opening = re.match(r"\s{0,3}(`{3,}|~{3,})", line)
        if fence:
            fence = "" if opening and opening[1].startswith(fence) else fence
        elif opening:
            fence = opening[1]
        else:
            kept_lines.append(line)
            continue
        contents.words += words_of(line)
    rule = re.compile(r"\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*")

    def cells(line: str) -> int:
        return len(re.split(r"(?<!\\)\|", line.strip().strip("|")))

    rows = 0
    for number, line in enumerate(kept_lines):
        after = kept_lines[number + 1] if number + 1 < len(kept_lines) else ""
        if rows:
            rows = cells(line) if "|" in line else 0
            if rows and not rule.fullmatch(line):
                mark["table-cell"] += rows
        elif "|" in line and "|" in after and rule.fullmatch(after) and cells(line) == cells(after):
            mark["table"] += 1
            mark["table-cell"] += cells(line)
            rows = 1
        elif re.match(r"\s{0,3}#{1,6}\s+\S", line):
            mark["heading"] += 1
        elif re.match(r"\s*(?:[-*+]|\d{1,9}[.)])\s+\S", line) and not re.fullmatch(r"\s*(?:[-*+]\s*){3,}", line):
            mark["list-item"] += 1
        elif line.strip() and not line.startswith(("    ", ">")) and re.fullmatch(r"\s{0,3}(?:=+|-{2,})\s*", after):
            mark["heading"] += 1
    text = "\n".join(kept_lines)
    text, equations = re.subn(r"\$\$.+?\$\$|\\\[.+?\\\]|\\\(.+?\\\)|(?<![\\$\w])\$(?=\S)[^$\n]+?(?<=\S)\$(?![\d$])", " ", text, flags=re.S)
    mark["equation"] += equations
    mark["math-structure"] += equations  # TeX source has the structure; an output must keep it
    for name in re.findall(r"!\[([^\]]*)\]", text):
        mark["figure"] += 1
        if name.strip() and not base.PLACEHOLDER.search(name.strip()):
            mark["figure-description"] += 1
    contents.links = {t for t in re.findall(r"(?<!!)\[[^\]]*\]\(\s*<?([^)\s>]+)", text) if is_web(t)}
    text = re.sub(r"(!?\[[^\]]*\])\([^)]*\)", r"\1", text)
    add_html(contents, re.sub(r"!\[[^\]]*\]", " ", text))
    return contents


# ---- LaTeX ------------------------------------------------------------------------------

MATH_BLOCKS = r"equation|align|gather|multline|eqnarray|displaymath|math|alignat|flalign"
LANGUAGES = {"english": "en", "american": "en-US", "british": "en-GB", "swedish": "sv", "german": "de", "ngerman": "de",
             "french": "fr", "spanish": "es", "norsk": "nb", "danish": "da", "finnish": "fi", "italian": "it", "dutch": "nl"}
ARGUMENT = r"\s*(?:\[[^\]]*\])*\s*\{((?:[^{}]|\{[^{}]*\})*)\}"


def read_latex(path: Path) -> Contents:
    """Standard LaTeX in one file. What an author's own macros produce cannot be counted."""
    contents = Contents()
    mark = contents.counts
    text = re.sub(r"(?<!\\)%.*", "", path.read_text(encoding="utf-8"))
    if re.search(r"\\(?:input|include|subfile)\b", text):
        raise Indeterminate("it pulls in other .tex files. Join them into one first, for example with latexpand")
    preamble, found, body = text.partition(r"\begin{document}")
    if not found:
        preamble, body = "", text
    body = body.partition(r"\end{document}")[0]
    if re.search(r"\\(?:newenvironment|NewDocumentEnvironment|def|newcommand|NewDocumentCommand)\b[^\n]*\\(?:begin|includegraphics|item|section)", text):
        raise Indeterminate("its own macros create figures, lists, tables or headings, which cannot be counted. Use a person's counts of the output of LaTeX instead")
    named = re.search(r"lang\s*=\s*([A-Za-z-]+)", preamble)
    packed = re.search(r"\\usepackage\[([^\]]*)\]\{babel\}|\\setdefaultlanguage(?:\[[^\]]*\])?\{(\w+)\}", preamble)
    if named:
        contents.language = named[1]
    elif packed:
        contents.language = LANGUAGES.get((packed[1] or packed[2]).split(",")[-1].strip().removeprefix("main="), "")

    body = re.sub(r"\\begin\{(verbatim|lstlisting|minted)\*?\}.*?\\end\{\1\*?\}", " ", body, flags=re.S)
    body, blocks = re.subn(rf"\\begin\{{({MATH_BLOCKS})(\*?)\}}.*?\\end\{{\1\2\}}", " ", body, flags=re.S)
    body, inline = re.subn(r"(?<!\\)\$\$.+?(?<!\\)\$\$|(?<!\\)\\\[.+?\\\]|\\\(.+?\\\)|(?<!\\)\$[^$]+?(?<!\\)\$", " ", body, flags=re.S)
    mark["equation"] = mark["math-structure"] = blocks + inline
    contents.links = {u for u in re.findall(r"\\(?:href|url)\s*\{([^}]*)\}", body) if is_web(u)}
    body = re.sub(r"\\href\s*\{[^}]*\}", " ", body)

    for options in re.findall(r"\\includegraphics\*?\s*(?:\[([^\]]*)\])?\s*\{", body):
        if re.search(r"\bartifact\b", options):
            continue
        mark["figure"] += 1
        described = re.search(r"\balt\s*=\s*(?:\{([^}]*)\}|([^,\]]+))", options)
        name = (described[1] or described[2] or "").strip() if described else ""
        if name and not base.PLACEHOLDER.search(name):
            mark["figure-description"] += 1
    mark["figure"] += len(re.findall(r"\\begin\{tikzpicture\}", body))
    body = re.sub(r"\\begin\{tikzpicture\}.*?\\end\{tikzpicture\}", " ", body, flags=re.S)
    for _, table in re.findall(r"\\begin\{(tabular[x*]?|longtable|tabulary)\}(.*?)\\end\{\1\}", body, flags=re.S):
        mark["table"] += 1
        table = re.sub(r"\\(?:hline|toprule|midrule|bottomrule|endhead|endfirsthead|endfoot|endlastfoot)\b|\\c(?:line|midrule)(?:\([^)]*\))?\{[^}]*\}", "", table)
        rows = [r for r in re.split(r"\\\\(?:\[[^\]]*\])?", table) if r.strip() and not re.match(r"\s*\\caption", r)]
        mark["table-cell"] += sum(len(re.split(r"(?<!\\)&", r)) for r in rows)
    mark["heading"] = len(re.findall(r"\\(?:part|chapter|(?:sub){0,2}section|(?:sub)?paragraph)\*?\s*[\[{]", body)) + (r"\maketitle" in body)
    mark["list-item"] = len(re.findall(r"\\item\b", body))

    body = re.sub(r"\\(?:label|ref|eqref|pageref|autoref|cref|Cref|cite\w*|includegraphics\*?|bibliography|bibliographystyle|vspace\*?|hspace\*?|begin|end|usepackage|setlength|input)"
                  + ARGUMENT, " ", body)
    body = re.sub(r"(?<=\s)\{[|lcrpmbX@{}.\d\s]*\}", " ", body)
    body = re.sub(r"\\[A-Za-z]+\*?(?:\[[^\]]*\])?|\\[^A-Za-z]|[{}~]", " ", body)
    contents.words = words_of(body)
    return contents


# ---- Word -------------------------------------------------------------------------------

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
FIELD_LINK = re.compile(r'\bHYPERLINK\s+"([^"]+)"')
FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def read_docx(path: Path) -> Contents:
    contents = Contents()
    package = Package(path)
    names = set(package.zip.namelist())
    body = package.xml("word/document.xml")
    heading_styles, list_styles = set(), set()
    if "word/styles.xml" in names:
        styles = package.xml("word/styles.xml")
        parents = {s.get(W + "styleId"): s for s in styles.iter(W + "style")}
        for style_id, style in parents.items():
            chain, seen = style, set()
            while chain is not None and id(chain) not in seen:
                seen.add(id(chain))
                label = chain.find(W + "name")
                if label is not None and re.fullmatch(r"(?:heading [1-9]|title)", label.get(W + "val", ""), re.I):
                    heading_styles.add(style_id)
                if chain.find(f"{W}pPr/{W}outlineLvl") is not None:
                    heading_styles.add(style_id)
                if chain.find(f"{W}pPr/{W}numPr") is not None:
                    list_styles.add(style_id)
                based = chain.find(W + "basedOn")
                chain = parents.get(based.get(W + "val")) if based is not None else None
        default = styles.find(f"{W}docDefaults/{W}rPrDefault/{W}rPr/{W}lang")
        contents.language = default.get(W + "val", "") if default is not None else ""
    # Relationships also list linked pictures and links whose text is gone, so a target
    # counts only where the document uses it as a hyperlink.
    targets: dict[str, str] = {}
    if "word/_rels/document.xml.rels" in names:
        targets = {r.get("Id", ""): r.get("Target", "") for r in package.xml("word/_rels/document.xml.rels")
                   if r.get("TargetMode") == "External" and is_web(r.get("Target", ""))}
    text: list[str] = []
    mark = contents.counts

    def paragraph(node: ElementTree.Element) -> None:
        properties = node.find(W + "pPr")
        words = "".join(t.text or "" for t in node.iter(W + "t")).strip()
        if properties is None or not words:
            return
        style = properties.find(W + "pStyle")
        name = style.get(W + "val") if style is not None else ""
        outline = properties.find(W + "outlineLvl")
        if name in heading_styles or (outline is not None and outline.get(W + "val") != "9"):
            mark["heading"] += 1
        elif properties.find(W + "numPr") is not None or name in list_styles:
            mark["list-item"] += 1

    def field_links(node: ElementTree.Element) -> None:
        """Links written as fields. Word may split one field's code over several runs."""
        codes = [f.get(W + "instr", "") for f in node.iter(W + "fldSimple")]
        codes.append("".join(t.text or "" for t in node.iter(W + "instrText")))
        contents.links.update(url for code in codes for url in FIELD_LINK.findall(code) if is_web(url))

    def visit(node: ElementTree.Element, in_math: bool) -> None:
        if node.tag == FALLBACK:
            return
        if node.tag in {W + "hyperlink", A + "hlinkClick"} and node.get(R + "id") in targets:
            contents.links.add(targets[node.get(R + "id")])
        if node.tag == W + "p":
            paragraph(node)
            field_links(node)
        elif node.tag in {W + "drawing", W + "pict"}:
            described = next((e for e in node.iter() if e.tag.endswith("}docPr") or e.tag.endswith("}shape")), None)
            mark["figure"] += 1
            name = (described.get("descr") or described.get("alt") or "") if described is not None else ""
            if name.strip() and not base.PLACEHOLDER.search(name.strip()):
                mark["figure-description"] += 1
        elif node.tag == W + "tbl":
            mark["table"] += 1
        elif node.tag == W + "tc":
            mark["table-cell"] += 1
        elif node.tag == M + "oMath" and not in_math:
            mark["equation"] += 1
            mark["math-structure"] += 1
            in_math = True
        elif node.tag == W + "t":
            text.append(node.text or "")
        elif node.tag in {W + "tab", W + "br"}:
            text.append(" ")
        for child in node:
            visit(child, in_math)
        if node.tag == W + "p":
            text.append(" ")

    visit(body, False)
    contents.words = words_of("".join(text))
    return contents


# ---- PDF --------------------------------------------------------------------------------

PDF_KINDS = {"Figure": "figure", "Table": "table", "TD": "table-cell", "TH": "table-cell", "LI": "list-item",
             "Formula": "equation", "H": "heading", "Title": "heading", **{f"H{i}": "heading" for i in range(1, 7)}}
NEEDS_CONTENT = {"heading", "list-item", "equation", "figure"}


def read_pdf(path: Path, pages: range | None) -> Contents:
    try:
        import pikepdf
        import pypdf
    except ImportError as exc:
        raise Indeterminate(f"{exc.name} is not installed, so the PDF was not read") from exc
    contents = Contents()
    with pikepdf.open(path) as pdf:
        if pages is not None and pages.stop - 1 > len(pdf.pages):
            raise Indeterminate(f"the PDF has {len(pdf.pages)} pages, fewer than --pages asks for")
        wanted = set(pages or range(1, len(pdf.pages) + 1))
        contents.language = base._text(pdf.Root.get("/Lang"))
        tree = pdf.Root.get("/StructTreeRoot")
        if tree is None or tree.get("/K") is None:
            contents.unknown = set(KINDS) - {"web-link", "math-structure"}
        else:
            _count_tags(pikepdf, tree, {p.objgen: i for i, p in enumerate(pdf.pages, 1)}, wanted, contents)
        for number in wanted:
            for item in pdf.pages[number - 1].obj.get("/Annots", []):
                action = item.get("/A") if isinstance(item, pikepdf.Dictionary) else None
                target = base._text(action.get("/URI")) if isinstance(action, pikepdf.Dictionary) else ""
                if is_web(target):
                    contents.links.add(target)
    reader = pypdf.PdfReader(path)
    texts = [reader.pages[n - 1].extract_text() for n in sorted(wanted)]
    contents.words = words_of("\n".join(without_running_heads(texts)))
    return contents


def _count_tags(pikepdf: Any, tree: Any, pages: dict[tuple[int, int], int], wanted: set[int], contents: Contents) -> None:
    roles = {str(k): str(v) for k, v in dict(tree.get("/RoleMap", {})).items()}
    # Each tag: kind, own page, whether it holds content, parent, whether it has a description or
    # MathML, the pages its content is on, and the pages named by it and the tags inside it.
    tags: list[list[Any]] = []
    stack: list[tuple[Any, int]] = [(tree.get("/K"), -1)]
    while stack:
        node, parent = stack.pop()
        if len(tags) + len(stack) > base.MAX_NODES:
            raise Indeterminate("the tag tree is too large or loops")
        if isinstance(node, pikepdf.Array):
            stack.extend((item, parent) for item in reversed(list(node)))
            continue
        page = pages.get(node.Pg.objgen) if isinstance(node, pikepdf.Dictionary) and node.get("/Pg") is not None else None
        if not isinstance(node, pikepdf.Dictionary) or node.get("/S") is None:
            up = parent
            while page is None and up >= 0:  # content without a page is on the page of the nearest tag that has one
                page, up = tags[up][1], tags[up][3]
            up = parent
            while up >= 0 and not (tags[up][2] and (page is None or page in tags[up][6])):
                tags[up][2] = True
                if page is not None:
                    tags[up][6].add(page)
                up = tags[up][3]
            continue
        name = str(node.get("/S"))
        for _ in range(20):
            if roles.get(name, name) == name:
                break
            name = roles[name]
        description = base._text(node.get("/Alt")) or base._text(node.get("/ActualText"))
        tags.append([PDF_KINDS.get(name.lstrip("/"), ""), page, False, parent,
                     bool(description) and not base.PLACEHOLDER.search(description), node.get("/AF") is not None, set(), set()])
        here = up = len(tags) - 1
        while page is not None and up >= 0 and page not in tags[up][7]:
            tags[up][7].add(page)
            up = tags[up][3]
        if node.get("/K") is not None:
            stack.append((node.get("/K"), here))
    everything = wanted == set(pages.values())
    for kind, _, filled, _, described, mathml, covered, named in tags:
        if kind and (everything or (covered or named) & wanted) and (filled or kind not in NEEDS_CONTENT):
            contents.counts[kind] += 1
            if kind == "figure" and described:
                contents.counts["figure-description"] += 1
            if kind == "equation" and mathml:
                contents.counts["math-structure"] += 1


def without_running_heads(pages: list[str]) -> Iterator[str]:
    """Drops lines that repeat on many pages, and bare page numbers."""
    def key(line: str) -> str:
        return " ".join(line.split())
    seen = Counter(line for page in pages for line in {key(raw) for raw in page.splitlines()} if line)
    limit = max(5, len(pages) * 0.15)
    for page in pages:
        yield "\n".join(raw for raw in page.splitlines() if key(raw) and seen[key(raw)] < limit and not key(raw).isdecimal())


# ---- Comparing --------------------------------------------------------------------------

READERS = {".html": read_html, ".htm": read_html, ".xhtml": read_html, ".epub": read_epub, ".docx": read_docx,
           ".md": read_markdown, ".markdown": read_markdown, ".tex": read_latex}


def read(path: Path, pages: range | None = None) -> Contents:
    """Raises ``Indeterminate`` when the document cannot be read completely."""
    suffix = path.suffix.lower()
    if suffix != ".pdf" and suffix not in READERS:
        raise Indeterminate(f"{suffix or 'this kind of file'} is not supported; use HTML, EPUB, Word (.docx), Markdown, LaTeX or PDF")
    if pages is not None and suffix != ".pdf":
        raise Indeterminate("--pages works only for a PDF source")
    try:
        return read_pdf(path, pages) if suffix == ".pdf" else READERS[suffix](path)
    except Indeterminate:
        raise
    except Exception as exc:  # any reader failure means the document was not compared
        raise Indeterminate(f"it could not be read: {type(exc).__name__}: {exc}") from exc


def apply_inventory(contents: Contents, path: Path) -> str:
    """Uses a person's counts for what the source cannot say. Returns who counted."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["schema"] != INVENTORY_SCHEMA or not data["counted_by"].strip():
            raise ValueError(f"schema must be {INVENTORY_SCHEMA}, and counted_by must name a person")
        for kind, count in data["counts"].items():
            if kind not in KINDS or kind == "web-link" or type(count) is not int or count < 0:
                raise ValueError(f"{kind!r} is not a kind with a whole number")
            if kind in contents.unknown:
                contents.counts[kind] = count
                contents.unknown.discard(kind)
        contents.language = contents.language or str(data.get("language", ""))
    except (KeyError, TypeError, ValueError, OSError, AttributeError) as exc:
        raise Indeterminate(f"the inventory {path.name} is not valid: {exc}") from exc
    return data["counted_by"].strip()


def load_losses(output: Path) -> dict[str, tuple[int, str]]:
    path = output.with_name(output.name + ".losses.json")
    if not path.exists():
        return {}
    declared: dict[str, tuple[int, str]] = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["schema"] != LOSSES_SCHEMA or not isinstance(data["losses"], list):
            raise ValueError(f"schema must be {LOSSES_SCHEMA} with a list of losses")
        for item in data["losses"]:
            kind, count = item["kind"], item["count"]
            if kind not in KINDS or type(count) is not int or count < 1:
                raise ValueError(f"{kind!r} is not a kind with a whole number above 0")
            if not item["reason"].strip() or not item["where"].strip():
                raise ValueError("every loss says where it was and why")
            before = declared.get(kind, (0, ""))
            declared[kind] = (before[0] + count, "; ".join(filter(None, (before[1], f"{item['where'].strip()}: {item['reason'].strip()}"))))
    except (KeyError, TypeError, ValueError, OSError, AttributeError) as exc:
        raise Indeterminate(f"{path.name} is not valid: {exc}") from exc
    return declared


def kept(source: Counter[str], output: Counter[str]) -> float:
    total = sum(source.values())
    return sum((source & output).values()) / total if total else 1.0


def compare(path: str, source: Contents, output: Contents, declared: dict[str, tuple[int, str]]) -> tuple[list[Finding], list[str], list[str]]:
    """Findings, losses that were declared, and notes on what was not compared."""
    findings: list[Finding] = []
    listed: list[str] = []
    notes: list[str] = []

    def lose(kind: str, lost: int, had: int, detail: str = "") -> None:
        count, reasons = declared.get(kind, (0, ""))
        if count:
            listed.append(f"{path}: {min(count, lost)} of {had} {KINDS[kind]}. {reasons}")
        if lost > count:
            extra = f" {count} more were declared." if count else ""
            findings.append(Finding(path, 0, f"lost-{kind}", CATALYST, "AES-ACC-001 conversion",
                                    f"{lost - count} of {had} {KINDS[kind]} are missing and nobody declared it.{extra}{detail}"))

    for kind in KINDS:
        if kind == "web-link" or kind in source.unknown:
            continue
        if kind in output.unknown:
            if source.counts[kind]:
                notes.append(f"{path}: {KINDS[kind]} could not be counted, because the output has no tags.")
            continue
        if output.counts[kind] < source.counts[kind]:
            lose(kind, source.counts[kind] - output.counts[kind], source.counts[kind])
    missing = sorted(source.links - output.links)
    if missing:
        lose("web-link", len(missing), len(source.links), f" The first is {missing[0]}.")

    before, after = (c.language.split("-")[0].lower() for c in (source, output))
    share = kept(source.words, output.words)
    if not source.words:
        notes.append(f"{path}: the source has no readable text, so a person has to compare the words.")
    elif before and after and before != after:
        if share > SAME_TEXT:
            findings.append(Finding(path, 0, "wrong-language", FLOOR, "WCAG 3.1.1",
                                    f"The output says its language is {output.language}, but its words are still the source's ({source.language})."))
        else:
            notes.append(f"{path}: the language changed from {source.language} to {output.language}, so the words were not compared.")
    elif share < TEXT_KEPT:
        findings.append(Finding(path, 0, "lost-text", CATALYST, "AES-ACC-001 conversion",
                                f"Only {share:.0%} of the source's words came through. At least {TEXT_KEPT:.0%} should."))
    if before and not after:
        findings.append(Finding(path, 0, "lost-language", FLOOR, "WCAG 3.1.1", f"The source names its language ({source.language}) and the output does not."))
    if not before:
        notes.append(f"{path}: the source does not name its language, so a person has to check the output's label.")
    return findings, listed, notes


def run(root: Path, source_name: str, outputs: list[str], pages: range | None = None, inventory: str = "") -> dict[str, Any]:
    findings: list[Finding] = []
    problems: list[str] = []
    listed: list[str] = []
    notes: list[str] = []
    counts: dict[str, dict[str, Any]] = {}
    source = None

    def inside(name: str) -> Path:
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise Indeterminate(f"{name} is not a file inside {root.name}")
        return path

    def describe(contents: Contents) -> dict[str, Any]:
        return {**{k: None if k in contents.unknown else contents.counts[k] for k in KINDS if k != "web-link"},
                "web-link": len(contents.links), "language": contents.language, "words": sum(contents.words.values())}

    try:
        source = read(inside(source_name), pages)
        if inventory:
            notes.append(f"{source_name}: parts the file cannot name were counted by {apply_inventory(source, inside(inventory))}.")
        counts[source_name] = describe(source)
        if source.unknown:
            raise Indeterminate(f"it has no tags, so it cannot say how many {', '.join(KINDS[k] for k in KINDS if k in source.unknown)} "
                                "it has. Give a person's counts with --inventory")
    except Indeterminate as exc:
        problems.append(f"{source_name}: {exc}")
        source = None
    if not outputs:
        problems.append("no output was given, so nothing was compared")
    for name in outputs if source is not None else []:
        try:
            path = inside(name)
            output = read(path)
            counts[name] = describe(output)
            new, declared, more = compare(name, source, output, load_losses(path))
            findings, listed, notes = findings + new, listed + declared, notes + more
        except Indeterminate as exc:
            problems.append(f"{name}: {exc}")
    unsure = any("could not be counted" in n for n in notes)
    outcome = "indeterminate" if problems or unsure else "violation" if findings else "pass"
    return {
        "standard": base.STANDARD, "check": "conversion", "outcome": outcome, "source": source_name,
        "pages": f"{pages.start}-{pages.stop - 1}" if pages else "all", "problems": problems, "counts": counts,
        "findings": [asdict(f) for f in sorted(findings)], "declared_losses": listed, "notes": notes,
        "standards_checked": [f"{base.STANDARD} (Catalyst): the conversion rule, that nothing is lost silently.",
                              "Section 508 (36 CFR 1194, E205.4) through WCAG 2.0: 3.1.1, language of the page, only."],
        "still_needs_a_person": list(HUMAN_CHECKS),
        "claim": "Equal counts do not show that a conversion is correct or accessible.",
    }


def render(report: dict[str, Any], name: str) -> str:
    """Headings and lists, so the report reads well aloud."""
    lead = {"pass": "Nothing was found to be lost silently.", "violation": "Something was lost without being declared.",
            "indeterminate": "The comparison did not finish, so there is no result."}[report["outcome"]]
    lines = [f"# Conversion report: {name}", "", f"**{lead}** {report['claim']}", "", f"- Outcome: {report['outcome']}",
             f"- Source: {report['source']}, pages: {report['pages']}", ""]

    def section(title: str, items: list[str], empty: str = "") -> None:
        if items or empty:
            lines.extend([f"## {title}", "", *(f"- {i}" for i in items or [empty]), ""])

    section("Standards checked", report["standards_checked"])
    section("Could not be compared", report["problems"])
    section("Lost and not declared", [f"{f['path']}: {f['message']} ({f['check']}; {f['criterion']})" for f in report["findings"]])
    section("Lost and declared", report["declared_losses"])
    section("Notes", report["notes"])
    if report["counts"]:
        lines += ["## What each file contains", ""]
        for path, found in report["counts"].items():
            lines += [f"### {path}", "", *(f"- {KINDS.get(k, k).capitalize()}: {'not known' if v is None else v or ('none' if k != 'language' else 'not named')}"
                                          for k, v in found.items()), ""]
    section("Still needs a person", report["still_needs_a_person"])
    return "\n".join(lines).rstrip() + "\n"


def page_range(value: str) -> range:
    match = re.fullmatch(r"([1-9]\d{0,5})-([1-9]\d{0,5})", value)
    if not match or int(match[1]) > int(match[2]):
        raise argparse.ArgumentTypeError("use a range such as 1-100")
    return range(int(match[1]), int(match[2]) + 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path, help="governed repository checkout")
    parser.add_argument("outputs", nargs="+", help="files made from the source, relative to root")
    parser.add_argument("--source", required=True, help="the original document, relative to root")
    parser.add_argument("--pages", type=page_range, help="the part of a PDF source that was converted, such as 1-100")
    parser.add_argument("--inventory", default="", help="a person's counts, for a source without tags")
    parser.add_argument("--repo-name", default="")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--report-only", action="store_true", help="always exit 0")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    report = run(root, args.source, args.outputs, args.pages, args.inventory)
    sys.stdout.write(json.dumps(report, indent=2) + "\n" if args.format == "json" else render(report, args.repo_name or root.name))
    return base.exit_code(report["outcome"], args.report_only)


if __name__ == "__main__":
    sys.exit(main())
