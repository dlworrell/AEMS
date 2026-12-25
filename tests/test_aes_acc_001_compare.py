"""AES-ACC-001 conversion check: one document in six formats, then one loss at a time."""

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import aes_acc_001_compare as compare  # noqa: E402

HAS_PDF = all(importlib.util.find_spec(m) for m in ("pikepdf", "pypdf"))
TEXT = "The swept fin is cut from birch plywood and sealed twice before the final coat of paint is sprayed"

BODY = f"""<h1>Rocket parts</h1><h2>Fins</h2><p>{TEXT}. See the <a href="https://example.org/fins">drawings</a>.</p>
<ul><li>Sand the edge</li><li>Seal the grain</li></ul>
<figure><img src="fin.png" alt="A swept fin with three holes"/><figcaption>Fin</figcaption></figure>
<table><tr><th>Part</th><th>Width</th></tr><tr><td>Fin</td><td>40 mm</td></tr></table>
<p><math><mi>x</mi></math></p>"""
HTML = f'<!doctype html><html lang="en"><head><title>Rocket parts</title></head><body><main>{BODY}</main></body></html>'
MARKDOWN = f"""---
title: Rocket parts
lang: en
---

# Rocket parts

Fins
----

{TEXT}. See the [drawings](https://example.org/fins).

- Sand the edge
- Seal the grain

![A swept fin with three holes](fin.png)

Fin

| Part | Width |
|---|---|
| Fin | 40 mm |

$x$
"""
LATEX = r"""\documentclass{article}
\usepackage[swedish,english]{babel}
\begin{document}
\section{Rocket parts} % \section{Not this}
\subsection*{Fins}
""" + TEXT + r""". See the \href{https://example.org/fins}{drawings}.
\begin{itemize}\item Sand the edge \item Seal the grain\end{itemize}
\begin{figure}\includegraphics[width=2cm,alt={A swept fin with three holes}]{fin}\caption{Fin}\end{figure}
\begin{tabular}{ll}\hline Part & Width \\ \hline Fin & 40 mm \\ \end{tabular}
\[ x \]
\begin{verbatim}\section{no} $y$\end{verbatim}
\end{document}
"""
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
STYLES = (f'<w:styles {W}><w:docDefaults><w:rPrDefault><w:rPr><w:lang w:val="en-US"/></w:rPr></w:rPrDefault></w:docDefaults>'
          '<w:style w:styleId="Rubrik1"><w:name w:val="heading 1"/></w:style>'
          '<w:style w:styleId="Own"><w:name w:val="Own"/><w:basedOn w:val="Rubrik1"/></w:style></w:styles>')
RELS = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="r1" TargetMode="External" Target="https://example.org/fins"/>'
        '<Relationship Id="r2" TargetMode="External" Target="https://example.org/photo.png"/></Relationships>')
OPF = ('<package xmlns="http://www.idpf.org/2007/opf"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:language>en</dc:language>'
       '</metadata><manifest><item id="n" href="nav.xhtml" properties="nav"/><item id="a" href="text/a%20b.xhtml"/></manifest>'
       '<spine><itemref idref="n"/><itemref idref="a"/></spine></package>')
CONTAINER = ('<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
             '<rootfile full-path="OPS/book.opf"/></rootfiles></container>')


def word(inner: str = "", style: str = "", extra: str = "") -> str:
    mark = f'<w:pStyle w:val="{style}"/>' if style else ""
    return f"<w:p><w:pPr>{mark}{extra}</w:pPr><w:r><w:t>{inner}</w:t></w:r></w:p>"


LINK = '<w:p><w:hyperlink r:id="r1"><w:r><w:t>drawings.</w:t></w:r></w:hyperlink></w:p>'


def docx_body() -> str:
    number = "<w:numPr><w:numId w:val=\"1\"/></w:numPr>"
    picture = ('<w:p><w:r><mc:AlternateContent><mc:Choice><w:drawing><wp:inline><wp:docPr id="1" name="p" descr="A swept fin with three holes"/>'
               "</wp:inline></w:drawing></mc:Choice><mc:Fallback><w:pict/></mc:Fallback></mc:AlternateContent></w:r></w:p>")

    def row(*items: str) -> str:
        return "<w:tr>" + "".join(f"<w:tc>{word(i)}</w:tc>" for i in items) + "</w:tr>"
    return (word("Rocket parts", "Rubrik1") + word("Fins", "Own") + word(TEXT + ". See the ") + LINK + word("Sand the edge", extra=number)
            + word("Seal the grain", extra=number) + picture + word("Fin") + f"<w:tbl>{row('Part', 'Width')}{row('Fin', '40 mm')}</w:tbl>"
            + "<w:p><m:oMath><m:r><m:t>x</m:t></m:r></m:oMath></w:p>")


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.write("source.html", HTML)

    def write(self, name: str, text: str) -> str:
        (self.root / name).write_text(text, encoding="utf-8")
        return name

    def docx(self, body: str, name: str = "out.docx") -> str:
        spaces = ('xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
                  'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                  'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"')
        with zipfile.ZipFile(self.root / name, "w") as package:
            package.writestr("word/document.xml", f"<w:document {W} {spaces}><w:body>{body}</w:body></w:document>")
            package.writestr("word/styles.xml", STYLES)
            package.writestr("word/_rels/document.xml.rels", RELS)
        return name

    def epub(self, page: str, name: str = "out.epub") -> str:
        with zipfile.ZipFile(self.root / name, "w") as package:
            package.writestr("META-INF/container.xml", CONTAINER)
            package.writestr("OPS/book.opf", OPF)
            package.writestr("OPS/nav.xhtml", "<html><body><h1>Contents</h1></body></html>")
            package.writestr("OPS/text/a b.xhtml", page)
        return name

    def run_on(self, *outputs: str, source: str = "source.html", **options) -> dict:
        return compare.run(self.root, source, list(outputs), **options)

    def checks(self, *outputs: str, **options) -> set[str]:
        report = self.run_on(*outputs, **options)
        self.assertEqual(report["problems"], [])
        return {f["check"] for f in report["findings"]}


class CompareTests(Fixture):
    def test_every_format_carries_the_same_document(self) -> None:
        names = [self.write("out.html", HTML), self.write("out.md", MARKDOWN), self.write("out.tex", LATEX), self.docx(docx_body()), self.epub(HTML)]
        for source in names:
            with self.subTest(source):
                report = self.run_on(*names, source=source)
                self.assertEqual((report["outcome"], report["findings"], report["problems"]), ("pass", [], []))
        kinds = set(compare.KINDS)
        self.assertTrue(all(report["counts"]["out.html"][k] for k in kinds), "the sample must hold every kind")

    def test_markdown_code_is_not_structure(self) -> None:
        found = compare.read(self.root / self.write("a.md", "Cost is $5 or $6.\n\n```\n# no\n- no\n```\n\n---\n"))
        self.assertEqual(sum(found.counts.values()), 0)

    def test_each_loss_is_reported_alone(self) -> None:
        cases = {
            "figure and description": ('<img src="fin.png" alt="A swept fin with three holes"/>', "", {"lost-figure", "lost-figure-description"}),
            "description": ("A swept fin with three holes", "fin.png", {"lost-figure-description"}),
            "heading": ("<h2>Fins</h2>", "<p>Fins</p>", {"lost-heading"}),
            "empty heading": ("<h2>Fins</h2>", "<h2></h2><p>Fins</p>", {"lost-heading"}),
            "list item": ("<li>Seal the grain</li>", "<p>Seal the grain</p>", {"lost-list-item"}),
            "flat table": (HTML[HTML.index("<table>"):HTML.index("</table>") + 8], '<div role="table">Part Width Fin 40 mm</div>', {"lost-table-cell"}),
            "equation": ("<math><mi>x</mi></math>", "x", {"lost-equation", "lost-math-structure"}),
            "equation as code": ("<mi>x</mi>", r"<mtext>\frac{x}{2}</mtext>", {"lost-math-structure"}),
            "link": (' href="https://example.org/fins"', "", {"lost-web-link"}),
            "language": (' lang="en"', "", {"lost-language"}),
            "text": (TEXT, "The swept fin", {"lost-text"}),
            "hidden": ("<h2>", '<h2 style="display:none">', {"lost-heading"}),
        }
        for name, (old, new, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(HTML.count(old), 1)
                self.assertEqual(self.checks(self.write("out.html", HTML.replace(old, new))), expected)

    def test_word_links_are_the_ones_a_reader_can_follow(self) -> None:
        def field(*codes: str) -> str:
            return "<w:p>" + "".join(f"<w:r><w:instrText>{c}</w:instrText></w:r>" for c in codes) + "</w:p>"
        url = "https://example.org/fins"
        cases = {
            "hyperlink": (LINK, {url}),
            "linked shape": ('<w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="p"><a:hlinkClick r:id="r1"/></wp:docPr></wp:inline></w:drawing></w:r></w:p>', {url}),
            "field in pieces": (field(" HYPERLINK ", '"https://example.', 'org/fins" '), {url}),
            "simple field": (f"<w:p><w:fldSimple w:instr=' HYPERLINK \"{url}\" '/></w:p>", {url}),
            "other field": (field(f' INCLUDEPICTURE "{url}" '), set()),
            "linked picture": ('<w:p><w:r><w:drawing><a:blip r:link="r2"/></w:drawing></w:r></w:p>', set()),
            "unused relationships": (word("Fins"), set()),
        }
        for name, (body, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(compare.read(self.root / self.docx(body)).links, expected)

    def test_text_still_in_the_source_language(self) -> None:
        swedish = self.write("sv.html", HTML.replace('lang="en"', 'lang="sv"'))
        self.assertEqual(self.checks("source.html", source=swedish), {"wrong-language"})
        translated = self.write("out.html", HTML.replace(TEXT, "Den svepta fenan sågas av björk " * 9))
        report = self.run_on(translated, source=swedish)
        self.assertEqual(report["findings"], [])
        self.assertIn("so the words were not compared", " ".join(report["notes"]))

    def declare(self, count: int, **changes) -> None:
        item = {"kind": "list-item", "count": count, "where": "Fins", "reason": "Merged into the text", **changes}
        self.write("out.html.losses.json", json.dumps({"schema": compare.LOSSES_SCHEMA, "losses": [item]}))

    def test_declared_losses_are_shown_and_pass(self) -> None:
        out = self.write("out.html", HTML.replace("<li>Sand the edge</li><li>Seal the grain</li>", "<li></li>").replace("<li></li>", "<p>Sand the edge Seal the grain</p>"))
        self.assertEqual(self.checks(out), {"lost-list-item"})
        self.declare(1)
        report = self.run_on(out)
        self.assertIn("1 of 2 list items are missing", report["findings"][0]["message"])
        self.declare(2)
        report = self.run_on(out)
        self.assertEqual(report["outcome"], "pass")
        self.assertIn("Fins: Merged into the text", compare.render(report, "demo"))

    def test_bad_declarations_stop_the_check(self) -> None:
        out = self.write("out.html", HTML)
        for change in ({"kind": "everything"}, {"count": 0}, {"count": True}, {"reason": " "}, {"where": ""}):
            with self.subTest(change):
                self.declare(**{"count": 1, **change})
                self.assertEqual(self.run_on(out)["outcome"], "indeterminate")

    def test_what_cannot_be_read_is_never_a_pass(self) -> None:
        self.write("bad.docx", "not a zip")
        self.write("notes.rtf", "x")
        with zipfile.ZipFile(self.root / "dtd.docx", "w") as package:
            package.writestr("word/document.xml", '<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')
        for output in ("bad.docx", "notes.rtf", "dtd.docx", "missing.html", "../outside.html"):
            with self.subTest(output):
                self.assertEqual(self.run_on(output)["outcome"], "indeterminate")
        self.assertEqual(self.run_on()["outcome"], "indeterminate")
        self.assertEqual(self.run_on("source.html", source="missing.pdf")["outcome"], "indeterminate")

    def test_report_names_standards_and_human_checks(self) -> None:
        text = compare.render(self.run_on("source.html"), "demo")
        self.assertIn("## Standards checked", text)
        self.assertIn("Equal counts do not show that a conversion is correct or accessible.", text)
        for check in compare.HUMAN_CHECKS:
            self.assertIn(check, text)

    def test_latex_that_cannot_be_counted_needs_a_person(self) -> None:
        for line in (r"\input{chapter}", r"\newcommand{\fig}[1]{\includegraphics{#1}}"):
            with self.subTest(line):
                self.write("part.tex", LATEX.replace(r"\begin{document}", line + "\n" + r"\begin{document}"))
                self.assertEqual(self.run_on("source.html", source="part.tex")["outcome"], "indeterminate")

    def test_latex_mathematics(self) -> None:
        self.write("m.tex", r"$a$ and \(b\) and $$c$$ and \[d\] for \$5 or \$6 \begin{align*}e&=f\\g&=h\end{align*}")
        found = compare.read(self.root / "m.tex")
        self.assertEqual((found.counts["equation"], found.counts["table"]), (5, 0))

    def test_page_ranges(self) -> None:
        self.assertEqual(list(compare.page_range("2-4")), [2, 3, 4])
        for bad in ("4-2", "0-3", "x", "3"):
            with self.subTest(bad), self.assertRaises(Exception):
                compare.page_range(bad)
        self.assertEqual(self.run_on("source.html", pages=range(1, 2))["outcome"], "indeterminate")


@unittest.skipUnless(HAS_PDF, "pikepdf and pypdf are not installed")
class PdfSourceTests(Fixture):
    def pdf(self, tagged: bool = True) -> str:
        """Two pages: a heading, a figure and a 1-cell table, then a second heading."""
        import pikepdf
        from pikepdf import Array, Dictionary, Name, String

        pdf = pikepdf.new()
        font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
        for words in (b"Rocket parts", b"Fins"):
            page = pdf.add_blank_page()
            page.obj.Resources = Dictionary(Font=Dictionary(F1=font))
            page.obj.Contents = pdf.make_stream(b"/H1 <</MCID 0>> BDC BT /F1 12 Tf 72 700 Td (" + words + b") Tj ET EMC")
        pdf.Root.Lang = String("en")
        if tagged:
            first, second = (p.obj for p in pdf.pages)

            def tag(kind: str, kids: list, **extra):
                return pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + kind), K=Array(kids), **extra))
            table = tag("Table", [tag("TR", [tag("TD", [Dictionary(Type=Name.MCR, Pg=first, MCID=1)])])])
            pdf.Root.StructTreeRoot = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, RoleMap=Dictionary({"/Rubrik": Name.H1}), K=Array([
                tag("Rubrik", [0], Pg=first), tag("Figure", [2], Pg=first), table, tag("H2", [], Pg=first), tag("H2", [0], Pg=second)])))
        pdf.save(self.root / "source.pdf")
        return "source.pdf"

    def test_tags_are_counted_for_the_pages_converted(self) -> None:
        source = self.pdf()
        out = self.write("out.html", '<html lang="en"><h1>Rocket parts</h1><img src="a"><table><tr><td></table></html>')
        self.assertEqual(self.checks(out, source=source, pages=range(1, 2)), set())
        self.assertEqual(self.checks(out, source=source), {"lost-heading", "lost-text"})
        self.assertEqual(self.run_on(out, source=source, pages=range(1, 9))["outcome"], "indeterminate")

    def test_a_table_counts_on_every_page_it_covers(self) -> None:
        import pikepdf
        from pikepdf import Array, Dictionary, Name

        with pikepdf.open(self.root / self.pdf(), allow_overwriting_input=True) as pdf:
            def cell(page) -> Dictionary:
                return Dictionary(Type=Name.StructElem, S=Name.TD, K=Dictionary(Type=Name.MCR, Pg=page.obj, MCID=1))
            row = Dictionary(Type=Name.StructElem, S=Name.TR, K=Array([cell(pdf.pages[0]), cell(pdf.pages[1])]))
            pdf.Root.StructTreeRoot.K.append(pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Table, K=row)))
            pdf.save(self.root / "source.pdf")

        def tables(pages) -> tuple[int, int]:
            counts = compare.read(self.root / "source.pdf", pages).counts
            return counts["table"], counts["table-cell"]
        self.assertEqual(tables(None), (2, 3))
        self.assertEqual(tables(range(1, 2)), (2, 2))
        self.assertEqual(tables(range(2, 3)), (1, 1))

    def test_a_source_without_tags_needs_a_person(self) -> None:
        source = self.pdf(tagged=False)
        out = self.write("out.html", '<html lang="en"><h1>Rocket parts</h1><p>Fins</html>')
        self.assertEqual(self.run_on(out, source=source)["outcome"], "indeterminate")
        counts = {k: 0 for k in compare.KINDS if k != "web-link"}
        data = {"schema": compare.INVENTORY_SCHEMA, "counted_by": "D. Worrell", "counts": {**counts, "heading": 1}}
        self.write("i.json", json.dumps(data))
        self.assertEqual(self.checks(out, source=source, inventory="i.json"), set())
        data["counts"]["heading"] = 2
        self.write("i.json", json.dumps(data))
        self.assertEqual(self.checks(out, source=source, inventory="i.json"), {"lost-heading"})
        for change in ({"counted_by": ""}, {"counts": {"heading": -1}}, {"counts": {"heading": 1}}):
            with self.subTest(change):
                self.write("i.json", json.dumps({**data, **change}))
                self.assertEqual(self.run_on(out, source=source, inventory="i.json")["outcome"], "indeterminate")

    def test_an_output_without_tags_is_not_a_pass(self) -> None:
        self.assertEqual(self.run_on(self.pdf(tagged=False))["outcome"], "indeterminate")

    def test_running_heads_are_not_lost_text(self) -> None:
        pages = [f"HERKULES 1934\nPage text number {n}\n{n}" for n in range(1, 21)]
        self.assertEqual(" ".join(compare.without_running_heads(pages)).count("HERKULES"), 0)
        self.assertIn("Page text number 7", " ".join(compare.without_running_heads(pages)))


if __name__ == "__main__":
    unittest.main()
