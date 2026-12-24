"""AES-ACC-001 file checks: each test breaks one thing in a sound file."""

import datetime as dt
import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import aes_acc_001_scan as acc  # noqa: E402

HAS_PIKEPDF = importlib.util.find_spec("pikepdf") is not None
TODAY = dt.date(2026, 12, 24)

GOOD = """<!doctype html>
<html lang="en"><head><title>Rocket parts</title><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body><main><h1>Rocket parts</h1><h2>Fins</h2>
<p>Each fin is <a href="fins.html">cut from ply</a>.<p>Paint is optional.
<img src="fin.png" alt="A swept fin with three holes"><img src="line.png" alt="">
<table><caption>Sizes</caption><tr><th scope="col">Part<th scope="col">Width<tr><td>Fin<td>40 mm</table>
<form><label for="n">Name</label><input id="n"><label>Size <select><option>Small<option>Large</select></label>
<button><svg aria-hidden="true"><path d="M0 0"/></svg><span>Save</span></button></form>
<ul><li>One<li>Two</ul>
<video controls><source src="a.mp4"><track kind="captions" src="a.vtt" srclang="en"></video>
</main></body></html>"""


def checks(source: str) -> set[tuple[str, str]]:
    return {(f.check, f.level) for f in acc.scan_html("page.html", source)}


class HtmlTests(unittest.TestCase):
    def test_sound_page_has_no_findings(self) -> None:
        self.assertEqual(acc.scan_html("page.html", GOOD), [])

    def test_each_failure_is_reported_alone(self) -> None:
        cases = {
            "language": ('<html lang="en">', "<html>", "page-language", "floor"),
            "bad language": ('<html lang="en">', '<html lang="english language">', "language-code", "floor"),
            "title": ("<title>Rocket parts</title>", "", "page-title", "floor"),
            "zoom blocked": ("initial-scale=1", "initial-scale=1, user-scalable=no", "zoom", "floor"),
            "zoom capped": ("initial-scale=1", "maximum-scale=1.5", "zoom", "floor"),
            "no alt": (' alt="A swept fin with three holes"', "", "text-alternative", "floor"),
            "file name alt": ("A swept fin with three holes", "IMG_2041.png", "text-alternative", "floor"),
            "placeholder alt": ("A swept fin with three holes", "image", "text-alternative", "floor"),
            "unnamed drawing": ("<h2>Fins</h2>", '<h2>Fins</h2><svg><path d="M0 0"/></svg>', "text-alternative", "floor"),
            "no label": ('<label for="n">Name</label>', "", "control-name", "floor"),
            "nameless button": ("<span>Save</span>", "", "control-name", "floor"),
            "nameless link": (">cut from ply</a>", "></a>", "link-name", "floor"),
            "vague link": (">cut from ply</a>", ">Click here</a>", "link-purpose", "comfort"),
            "no headers": ("<th", "<td", "table-headers", "floor"),
            "no caption": ("<caption>Sizes</caption>", "", "table-name", "comfort"),
            "flat table": ("<ul>", '<div role="table">Bolt 12 mm Nut 9 mm</div><ul>', "table-rows", "floor"),
            "TeX as MathML": ("<ul>", "<math><mtext>\\frac{a}{b}</mtext></math><ul>", "math-structure", "catalyst"),
            "power as text": ("<ul>", "<math><mtext>x^2</mtext></math><ul>", "math-structure", "catalyst"),
            "empty heading": ("<h2>Fins</h2>", "<h2> </h2>", "heading-empty", "floor"),
            "heading jump": ("<h2>Fins</h2>", "<h4>Fins</h4>", "heading-structure", "catalyst"),
            "no main heading": ("<h1>Rocket parts</h1>", "", "heading-structure", "catalyst"),
            "no main": ("<main>", "<div>", "main-landmark", "catalyst"),
            "no captions": ('<track kind="captions" src="a.vtt" srclang="en">', "", "captions", "floor"),
            "autoplay": ("<video controls>", "<video autoplay>", "autoplay-sound", "floor"),
            "click only": ("<ul>", '<div onclick="go()">Open</div><ul>', "keyboard", "floor"),
            "tabindex": ('<input id="n">', '<input id="n" tabindex="3">', "focus-order", "floor"),
            "broken reference": ('<input id="n">', '<input id="n" aria-describedby="gone">', "broken-reference", "floor"),
            "hidden focus": ("<ul>", '<div aria-hidden="true"><a href="x">Next page</a></div><ul>', "hidden-focus", "floor"),
            "repeated id": ("<ul>", '<ul id="n">', "duplicate-id", "floor"),
            "frame": ("<ul>", '<iframe src="x"></iframe><ul>', "frame-title", "floor"),
            "refresh": ("<title>", '<meta http-equiv="refresh" content="30"><title>', "timed-refresh", "floor"),
            "marquee": ("<ul>", "<marquee>News</marquee><ul>", "moving-text", "floor"),
        }
        for name, (old, new, check, level) in cases.items():
            with self.subTest(name):
                self.assertIn(old, GOOD)
                self.assertEqual(checks(GOOD.replace(old, new)), {(check, level)})

    def test_names_come_from_what_is_spoken(self) -> None:
        for body in ('<button aria-label="Close">×</button>', '<button><img src="x" alt="Close"></button>',
                     '<span id="c">Close</span><button aria-labelledby="c"></button>', '<input type="submit">',
                     '<svg role="img" aria-label="A fin"></svg>', '<svg><title>A fin</title></svg>',
                     '<div hidden><img src="x"></div>', '<img src="x" role="presentation">',
                     r'<math><semantics><msup><mi>x</mi><mn>2</mn></msup><annotation encoding="application/x-tex">x^2</annotation></semantics></math>'):
            with self.subTest(body):
                self.assertEqual(checks(GOOD.replace("<ul>", body + "<ul>")), set())
        for body in ('<button><span aria-hidden="true">×</span></button>', '<input type="button">', '<input placeholder="Name">',
                     '<button><span style="display: none">Save</span></button>', '<button><span style="visibility:hidden">Save</span></button>'):
            with self.subTest(body):
                self.assertEqual(checks(GOOD.replace("<ul>", body + "<ul>")), {("control-name", "floor")})

    def test_line_numbers_point_at_the_problem(self) -> None:
        finding = acc.scan_html("page.html", GOOD.replace(' alt="A swept fin with three holes"', ""))[0]
        self.assertEqual(GOOD.splitlines()[finding.line - 1].count("fin.png"), 1)


class ReportTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.waivers = self.root / "waivers.json"

    def scan(self, *targets: str) -> dict:
        return acc.scan(self.root, list(targets), self.waivers, TODAY)

    def waive(self, **changes: str) -> None:
        item = {"path": "page.html", "check": "page-title", "owner": "D. Worrell", "reason": "Old page", "plan": "Rewrite it",
                "granted": "2026-12-01", "expires": "2027-03-01", **changes}
        self.waivers.write_text(json.dumps({"schema": acc.WAIVER_SCHEMA, "waivers": [item]}))

    def test_nothing_to_check_is_not_a_pass(self) -> None:
        self.assertEqual(self.scan()["outcome"], "indeterminate")
        self.assertEqual(self.scan("missing")["outcome"], "indeterminate")
        self.assertEqual(self.scan("..")["outcome"], "indeterminate")

    def test_a_clean_report_claims_nothing_and_lists_human_checks(self) -> None:
        (self.root / "page.html").write_text(GOOD)
        report = self.scan()
        self.assertEqual(report["outcome"], "pass")
        text = acc.render(report, "demo")
        self.assertIn("No automated result shows that a file is accessible", text)
        for check in acc.HUMAN_CHECKS["html"]:
            self.assertIn(check, text)
        self.assertNotIn("|", text)

    def test_reports_name_the_standards_they_checked(self) -> None:
        (self.root / "page.html").write_text(GOOD)
        text = acc.render(self.scan(), "demo")
        self.assertIn("Section 508 (36 CFR 1194, E205.4), which requires WCAG 2.0 Levels A and AA: 16 of 38", text)
        self.assertIn("WCAG 2.2 Levels A and AA (ISO/IEC 40500:2025): 16 of 55", text)
        self.assertNotIn("PDF/UA-1", text)
        self.assertIn("### Not checked", text)
        both = acc.standards_checked({"html", "pdf"}, browser=True)
        self.assertIn("PDF/UA-1 (ISO 14289-1:2014)", " ".join(both["pdf"]))
        self.assertIn("1.4.10, 1.4.12, 2.5.8", " ".join(both["html"]))
        (self.root / "page.html").unlink()
        self.assertIn("None, because no file was checked", acc.render(self.scan(), "demo"))

    def test_the_standards_list_matches_the_checks(self) -> None:
        html, pdf = (ROOT / "scripts/aes_acc_001_scan.py").read_text().split("def scan_html(", 1)[1].split("def scan_pdf(", 1)
        browser = (ROOT / "scripts/aes_acc_001_render.py").read_text().split("def check_page(", 1)[1]

        def cited(source: str, name: str) -> set[str]:
            groups = re.findall(rf'"[^"\n]*?{name}(?:-1)? ([0-9][0-9., ]*)', source)
            return {c.strip(" .") for g in groups for c in g.split(",") if c.strip(" .")}
        for kind, source in (("html", html), ("pdf", pdf), ("browser", browser)):
            with self.subTest(kind):
                self.assertEqual({c for c in cited(source, "WCAG") if c.count(".") == 2}, set(acc.COVERAGE[kind]))
        self.assertEqual(cited(pdf, "PDF/UA"), set(acc.PDF_UA_CLAUSES))
        self.assertEqual(cited(html + browser, "PDF/UA"), set())

    def test_comfort_never_fails_a_file(self) -> None:
        (self.root / "page.html").write_text(GOOD.replace(">cut from ply</a>", ">here</a>"))
        report = self.scan()
        self.assertEqual((report["outcome"], report["counts"]["comfort"]), ("pass", 1))

    def test_waivers_are_temporary(self) -> None:
        (self.root / "page.html").write_text(GOOD.replace("<title>Rocket parts</title>", ""))
        self.assertEqual(self.scan()["outcome"], "violation")
        self.waive()
        report = self.scan()
        self.assertEqual((report["outcome"], report["counts"]["waived"]), ("pass", 1))
        self.assertIn("Waived until 2027-03-01", acc.render(report, "demo"))
        self.waive(expires="2026-12-23")
        self.assertEqual(self.scan()["outcome"], "violation")

    def test_bad_waivers_stop_the_check(self) -> None:
        (self.root / "page.html").write_text(GOOD)
        for change in ({"expires": "2028-01-01"}, {"plan": ""}, {"path": "*"}, {"granted": "2027-01-01"}, {"expires": "never"}):
            with self.subTest(change):
                self.waive(**change)
                self.assertEqual(self.scan()["outcome"], "indeterminate")

    def test_odd_html_never_stops_the_other_files(self) -> None:
        (self.root / "bad.html").write_text("<title></title>")
        (self.root / "deep.html").write_text(GOOD + "<div>" * 3000)
        report = self.scan()
        self.assertEqual(report["outcome"], "indeterminate")
        self.assertEqual(len(report["problems"]), 1)
        self.assertIn("page-title", {f["check"] for f in report["findings"]})

    def test_odd_numbers_are_read(self) -> None:
        self.assertEqual(checks(GOOD.replace("initial-scale=1", "maximum-scale=1.2.3")), {("zoom", "floor")})
        self.assertEqual(checks(GOOD.replace("initial-scale=1", "maximum-scale=.")), set())
        self.assertEqual(checks(GOOD.replace('<input id="n">', '<input id="n" tabindex="²">')), set())

    def test_unreadable_files_are_not_passed(self) -> None:
        (self.root / "page.html").write_bytes(b"\xff\xfe\x00bad")
        self.assertEqual(self.scan()["outcome"], "indeterminate")

    def test_exit_codes(self) -> None:
        self.assertEqual([acc.exit_code(o, False) for o in ("pass", "violation", "indeterminate")], [0, 1, 2])
        self.assertEqual(acc.exit_code("violation", True), 0)


@unittest.skipUnless(HAS_PIKEPDF, "pikepdf is not installed")
class PdfTests(unittest.TestCase):
    def build(self, change=None, content: bytes | None = None, **save) -> list[acc.Finding]:
        import pikepdf
        from pikepdf import Array, Dictionary, Name, String

        pdf = pikepdf.new()
        page = pdf.add_blank_page(page_size=(612, 792))
        page.obj.Resources = Dictionary(Font=Dictionary(F1=Dictionary(
            Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica, Encoding=Name.WinAnsiEncoding)))
        page.obj.Contents = pdf.make_stream(content or b"/H1 <</MCID 0>> BDC BT /F1 24 Tf 72 700 Td (Rocket parts) Tj ET EMC "
                                            b"/Artifact BMC BT /F1 9 Tf 300 20 Td (1) Tj ET EMC")
        page.obj.Tabs = Name.S
        link = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=Array([72, 600, 200, 620]), Contents=String("Fin drawings")))
        page.obj.Annots = Array([link])
        tree = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))

        def tag(kind: str, *children, **extra):
            return pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name("/" + kind), Pg=page.obj, K=Array(children), **extra))

        parts = {
            "heading": tag("H1", 0), "link": tag("Link", Dictionary(Type=Name.OBJR, Obj=link)),
            "figure": tag("Figure", Alt=String("A swept fin with three holes")),
            "table": tag("Table", tag("TR", tag("TH"), tag("TD"))), "formula": tag("Formula", Alt=String("x squared")),
        }
        tree.K = tag("Document", *parts.values())
        pdf.Root.StructTreeRoot = tree
        pdf.Root.MarkInfo = Dictionary(Marked=True)
        pdf.Root.Lang = String("en-US")
        pdf.Root.ViewerPreferences = Dictionary(DisplayDocTitle=True)
        with pdf.open_metadata() as meta:
            meta["dc:title"] = "Rocket parts"
            meta["pdfuaid:part"] = "1"
        if change:
            change(pdf, page, parts)
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "file.pdf"
            pdf.save(file, **save)
            return acc.scan_pdf("file.pdf", file)

    def assert_only(self, check: str, level: str, findings: list[acc.Finding]) -> None:
        self.assertEqual({(f.check, f.level) for f in findings}, {(check, level)})

    def test_sound_file_has_no_findings(self) -> None:
        self.assertEqual(self.build(), [])

    def test_each_failure_is_reported_alone(self) -> None:
        from pikepdf import Array, Dictionary, Name, String

        def untitled(pdf, *_):
            with pdf.open_metadata() as meta:
                del meta["dc:title"]

        def form(pdf, page, _):
            page.obj.Annots.append(pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Widget, FT=Name.Tx, T=String("a"), Rect=Array([0, 0, 9, 9]))))

        def opaque_font(_, page, __):
            page.obj.Resources.Font.F1 = Dictionary(Type=Name.Font, Subtype=Name.Type0, BaseFont=Name("/Mystery"), Encoding=Name("/Identity-H"))

        cases = {
            "language": (lambda p, *_: p.Root.__delitem__("/Lang"), "document-language", "floor"),
            "title": (untitled, "document-title", "floor"),
            "title bar": (lambda p, *_: p.Root.__delitem__("/ViewerPreferences"), "show-title", "catalyst"),
            "figure": (lambda _, __, t: t["figure"].__delitem__("/Alt"), "text-alternative", "floor"),
            "figure file name": (lambda _, __, t: t["figure"].__setitem__("/Alt", String("fig1.png")), "text-alternative", "floor"),
            "formula": (lambda _, __, t: t["formula"].__delitem__("/Alt"), "formula-alternative", "floor"),
            "table": (lambda _, __, t: t["table"].K[0].K[0].__setitem__("/S", Name.TD), "table-headers", "floor"),
            "heading": (lambda _, __, t: t["heading"].__setitem__("/S", Name.H3), "heading-structure", "catalyst"),
            "no headings": (lambda _, __, t: t["heading"].__setitem__("/S", Name.P), "no-headings", "catalyst"),
            "tab order": (lambda _, page, __: page.obj.__delitem__("/Tabs"), "tab-order", "catalyst"),
            "link tag": (lambda _, __, t: t["link"].__setitem__("/S", Name.Span), "link-tag", "floor"),
            "link text": (lambda _, page, __: page.obj.Annots[0].__delitem__("/Contents"), "link-description", "catalyst"),
            "field": (form, "field-name", "floor"),
            "font": (opaque_font, "unreadable-font", "floor"),
        }
        for name, (change, check, level) in cases.items():
            with self.subTest(name):
                self.assert_only(check, level, self.build(change))

    def test_repeats_on_one_page_are_all_counted(self) -> None:
        from pikepdf import Array, Dictionary, Name

        def three_figures(pdf, page, parts):
            del parts["figure"]["/Alt"]
            for _ in range(2):
                pdf.Root.StructTreeRoot.K.K.append(pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Figure, Pg=page.obj, K=Array([]))))
        found = self.build(three_figures)
        self.assertEqual([f.check for f in found], ["text-alternative"] * 3)
        self.assertIn("Found 3 times", acc.render(acc.summarize(["file.pdf"], found, []), "demo"))

    def test_untagged_file(self) -> None:
        self.assert_only("tags", "floor", self.build(lambda p, *_: p.Root.__delitem__("/StructTreeRoot")))

    def test_text_outside_tags(self) -> None:
        loose = b"/H1 <</MCID 0>> BDC BT /F1 24 Tf (Parts) Tj ET EMC BT /F1 12 Tf (Danger: hot) Tj ET"
        self.assert_only("untagged-text", "floor", self.build(content=loose))

    def test_scanned_page(self) -> None:
        def scanned(pdf, page, _):
            from pikepdf import Dictionary, Name
            image = pdf.make_stream(b"\x00", Dictionary(Type=Name.XObject, Subtype=Name.Image, Width=1, Height=1, ColorSpace=Name.DeviceGray, BitsPerComponent=8))
            page.obj.Resources.XObject = Dictionary(I=image)
        self.assert_only("image-only-page", "floor", self.build(scanned, content=b"/Artifact BMC q 612 0 0 792 0 0 cm /I Do Q EMC"))

    def test_a_described_picture_page_is_left_to_a_person(self) -> None:
        def picture(described):
            def change(pdf, page, parts):
                from pikepdf import Array, Dictionary, Name
                image = pdf.make_stream(b"\x00", Dictionary(Type=Name.XObject, Subtype=Name.Image, Width=1, Height=1, ColorSpace=Name.DeviceGray, BitsPerComponent=8))
                page.obj.Resources.XObject = Dictionary(I=image)
                parts["figure"].K = Array([0])
                if not described:
                    parts["figure"].S = Name.Div
            return change
        content = b"/Figure <</MCID 0>> BDC q 612 0 0 792 0 0 cm /I Do Q EMC"
        self.assert_only("picture-page", "comfort", self.build(picture(True), content=content))
        self.assert_only("image-only-page", "floor", self.build(picture(False), content=content))

    def test_locked_files(self) -> None:
        import pikepdf
        self.assert_only("locked", "floor", self.build(encryption=pikepdf.Encryption(owner="o", user="u")))
        self.assert_only("copy-blocked", "catalyst", self.build(encryption=pikepdf.Encryption(owner="o", allow=pikepdf.Permissions(extract=False))))

    def test_role_map_is_followed(self) -> None:
        from pikepdf import Dictionary, Name

        def renamed(pdf, _, parts):
            parts["heading"].S = Name("/Chapter")
            pdf.Root.StructTreeRoot.RoleMap = Dictionary({"/Chapter": Name.H1})
        self.assertEqual(self.build(renamed), [])

    def test_a_looping_tree_is_indeterminate(self) -> None:
        limit, acc.MAX_NODES = acc.MAX_NODES, 200
        self.addCleanup(setattr, acc, "MAX_NODES", limit)
        with self.assertRaises(acc.Indeterminate):
            self.build(lambda _, __, t: t["table"].K.append(t["table"]))

    def test_damaged_file_is_indeterminate(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "bad.pdf"
            file.write_bytes(b"not a pdf")
            with self.assertRaises(acc.Indeterminate):
                acc.scan_pdf("bad.pdf", file)


if __name__ == "__main__":
    unittest.main()
