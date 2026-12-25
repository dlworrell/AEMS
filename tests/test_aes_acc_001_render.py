"""AES-ACC-001 browser checks: each test breaks one thing on a sound page."""

import datetime as dt
import functools
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import aes_acc_001_render as render  # noqa: E402

READY = importlib.util.find_spec("playwright") is not None and shutil.which("google-chrome") is not None

PAGE = """<!doctype html><html lang="en"><head><title>Rocket parts</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><style>
body{font:18px/1.6 sans-serif;color:#222;background:#fff;max-width:36rem;margin:auto}
a:focus-visible,button:focus-visible{outline:3px solid #005}
button{font-size:1rem;padding:.6rem 1rem}
</style></head><body><main><h1>Rocket parts</h1>
<p>Every fin is cut from birch ply, sanded by hand, and sealed. See the <a href="#f">fin drawings</a> for sizes.</p>
<p><button>Save</button> <button>Print</button></p></main></body></html>"""

TWO = ("<script>const [a,b]=document.querySelectorAll('button');let on=1;a.onkeydown=b.onkeydown=(e)=>{"
       "if(e.key==='Escape')ESC;if(on&&e.key==='Tab'){e.preventDefault();(e.target===a?b:a).focus()}}</script></body>")


@unittest.skipUnless(READY, "Playwright and Chrome are not installed")
class RenderTests(unittest.TestCase):
    def scan(self, *pages: str) -> dict:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for number, page in enumerate(pages):
                (root / f"p{number}.html").write_text(page, encoding="utf-8")
            return render.scan(root, root, [], root / "none.json", dt.date(2026, 12, 24))

    def test_each_failure_is_reported_alone(self) -> None:
        style = "</style>"
        cases = {
            "sound page": ("Rocket parts", "Rocket parts"),
            "contrast": (style, "p{color:#999}" + style, ("contrast", "floor")),
            "contrast through opacity": (style, "p{opacity:.45}" + style, ("contrast", "floor")),
            "opacity on dark": (style, "p{background:#000;color:#fff;opacity:.5}a{color:#fff}" + style, ("contrast", "floor")),
            "opacity on an outer box": ("<p>Every", '<p style="opacity:.5"><span style="background:#000;color:#fff">Cut.</span></p><p>Every', ("contrast", "floor")),
            "opacity that stays readable": (style, "p{background:#000;color:#fff;opacity:.9}a{color:#fff}" + style),
            "body opacity over its own background": (style, "body{background:#000;color:#fff;opacity:.5}a{color:#fff}a:focus-visible,button:focus-visible{outline-color:#fff}button{color:#fff;background:#000}" + style),
            "body opacity over the page's background": (style, "html{background:#fff}" + "body{background:#000;color:#fff;opacity:.5}a{color:#fff}a:focus-visible,button:focus-visible{outline-color:#fff}button{color:#fff;background:#000}" + style, ("contrast", "floor")),
            "body opacity that is too faint": (style, "body{background:#000;color:#fff;opacity:.4}a{color:#fff}a:focus-visible,button:focus-visible{outline-color:#fff}button{color:#fff;background:#000}" + style, ("contrast", "floor")),
            "no focus": ("outline:3px solid #005", "outline:none", ("focus-visible", "floor")),
            "trap": ("<button>Save</button>", "<button onkeydown=\"event.key==='Tab'&&event.preventDefault()\">Save</button>", ("keyboard-trap", "floor")),
            "stop that Escape leaves": ("<button>Save</button>", "<button onkeydown=\"if(event.key==='Escape')this.out=1;event.key==='Tab'&&!this.out&&event.preventDefault()\">Save</button>"),
            "trap of two": ("</body>", TWO.replace("ESC", "0"), ("keyboard-trap", "floor")),
            "loop that Escape leaves": ("</body>", TWO.replace("ESC", "on=0")),
            "faint field": ("<button>Save", '<input aria-label="Part" value="Fin" style="color:#aaa;background:#fff"> <button>Save', ("contrast", "floor")),
            "faint hint": ("<button>Save", '<input aria-label="Part" placeholder="Fin" class="h"><style>.h::placeholder{color:#bbb}</style> <button>Save', ("contrast", "floor")),
            "name hidden by a style sheet": ("<button>Save</button>", '<style>.x{display:none}</style><button><span class="x">Save</span>&nbsp;</button>', ("control-name", "floor")),
            "sideways scrolling": (style, "main{min-width:600px}" + style, ("reflow", "catalyst")),
            "clipped when zoomed": (style, "h1{white-space:nowrap;overflow:hidden;width:30vw;font-size:40px}" + style, ("enlarge", "floor"), ("text-enlarge", "catalyst")),
            "text doubled, rem": (style, "h1{font-size:2rem;height:60px;overflow:hidden;margin:0}" + style, ("text-enlarge", "catalyst")),
            "text doubled, px": (style, "h1{font-size:32px;height:60px;overflow:hidden;margin:0}" + style, ("text-enlarge", "catalyst")),
            "clipped when spaced": ("<h1>", '<h1 style="white-space:nowrap;overflow:hidden;width:max-content;max-width:240px;font-size:36px">', ("text-spacing", "catalyst"), ("text-enlarge", "catalyst")),
            "small targets": (style, "button{padding:0;font-size:10px;height:12px;width:14px;margin:0;border:0;color:#000;background:#fff;overflow:visible}" + style, ("target-size", "catalyst")),
            "motion": (style, "@keyframes s{to{rotate:1turn}}h1{animation:s 2s infinite}" + style, ("motion", "catalyst")),
            "justified": (style, "p{text-align:justify}" + style, ("reading-comfort", "comfort")),
            "script adds a nameless button": ("</main>", "</main><script>document.querySelector('main').append(document.createElement('button'))</script>", ("control-name", "floor")),
        }
        for old, *_ in cases.values():
            self.assertIn(old, PAGE)
        report = self.scan(*(PAGE.replace(old, new) for old, new, *_ in cases.values()))
        self.assertEqual(report["problems"], [])
        for number, (name, (_, _, *expected)) in enumerate(cases.items()):
            with self.subTest(name):
                got = {(f["check"], f["level"]) for f in report["findings"] if f["path"] == f"p{number}.html"}
                self.assertEqual(got, set(expected))

    def test_text_over_a_picture_is_left_to_a_person(self) -> None:
        report = self.scan(PAGE.replace("</style>", "main{background:linear-gradient(#fff,#eee)}</style>"))
        self.assertEqual(report["findings"], [])
        self.assertIn("judge the contrast", " ".join(report["still_needs_a_person"]["html"]))

    def test_a_failed_check_leaves_nothing_open(self) -> None:
        from playwright.sync_api import sync_playwright

        with tempfile.TemporaryDirectory() as folder, sync_playwright() as playwright:
            (Path(folder) / "p.html").write_text(PAGE, encoding="utf-8")
            server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(render.QuietHandler, directory=folder))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            browser = playwright.chromium.launch(channel="chrome")
            try:
                for name, target in (("missing.html", render.CONTRAST), ("p.html", "() => { throw new Error('broken check') }")):
                    with self.subTest(name), mock.patch.object(render, "CONTRAST", target):
                        with self.assertRaises(Exception):
                            render.check_page(browser, f"http://127.0.0.1:{server.server_port}", name)
                        self.assertEqual(browser.contexts, [])
            finally:
                browser.close()
                server.shutdown()
                server.server_close()

    def test_other_hosts_are_blocked(self) -> None:
        with ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as other:
            other.timeout = 1
            reached = []
            other.handle_error = lambda *_: None
            other.process_request = lambda request, _: (reached.append(1), other.shutdown_request(request))
            threading.Thread(target=other.serve_forever, daemon=True).start()
            url = f"127.0.0.1:{other.server_port}"
            report = self.scan(PAGE.replace("</main>", f"</main><script>fetch('http://{url}/').catch(()=>0);new WebSocket('ws://{url}/')</script>"))
            other.shutdown()
        self.assertEqual((report["outcome"], reached), ("pass", []))

    def test_no_pages_is_not_a_pass(self) -> None:
        self.assertEqual(self.scan()["outcome"], "indeterminate")


if __name__ == "__main__":
    unittest.main()
