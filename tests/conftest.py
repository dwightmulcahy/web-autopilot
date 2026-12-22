import os
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest

from web_autopilot.core import BrowserConfig, BrowserSession, EgressPolicy

LOGIN = """<title>Log in</title><p>{msg}</p><form method=post action=/login>
<label>Username <input name=username></label><label>Password <input name=password type=password></label>
<button type=submit>Log in</button></form>"""
CODE = """<title>Verify</title><form method=post action=/code id=f>
<label>Verification code <input name=code autocomplete=one-time-code maxlength=6></label>
<button type=submit>Verify</button></form>"""
BOXES = """<title>Verify</title><form method=post action=/code id=f><div id=otp>""" + "<input maxlength=1>" * 6 + """</div>
<input type=hidden name=code></form><script>
const b=[...document.querySelectorAll('#otp input')];
b.forEach((e,i)=>e.oninput=()=>{ if(b[i+1]) b[i+1].focus();
 if(b.every(x=>x.value)){ f.code.value=b.map(x=>x.value).join(''); f.submit(); }});</script>"""
HOME = "<title>Home</title><main style='height:3000px'><a href=/logout>Log out</a></main>"


class Site(BaseHTTPRequestHandler):
    def reply(self, body, status=200, headers=(), content_type="text/html"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        self.server.paths.append(self.path)
        signed_in = "sid=1" in self.headers.get("Cookie", "")
        if self.path == "/login":
            self.reply(HOME if signed_in else LOGIN.format(msg=""))
        elif self.path == "/code":
            self.reply(BOXES if self.server.boxes else CODE)
        elif self.path == "/403":
            self.reply("no", 403)
        elif self.path == "/challenge":
            self.reply("<h1>Please verify you are human</h1>")
        elif self.path.split("?")[0] in self.server.json:
            self.reply(self.server.json[self.path.split("?")[0]], content_type="application/json")
        else:
            self.reply(self.server.pages.get(self.path.split("?")[0], HOME))

    def do_POST(self):
        form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        self.server.posts.append((self.path, {k: v[0] for k, v in form.items()}))
        cookie = [("Set-Cookie", "sid=1; Path=/; Max-Age=9999"), ("Location", "/home")]
        if self.path == "/login":
            if form.get("password") != ["s3cret Pass!"]:
                self.reply(LOGIN.format(msg="The password you entered is incorrect."))
            elif self.server.needs_code:
                self.reply("", 303, [("Location", "/choose" if self.server.choose else "/code")])
            else:
                self.reply("", 303, cookie)
        elif self.path != "/code":
            self.reply("", 303, [("Location", "/done")])
        elif form.get("code") == ["482913"]:
            self.reply("", 303, cookie)
        else:
            self.reply("", 303, [("Location", "/code")])

    def log_message(self, *a):
        pass


@pytest.fixture
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    server.boxes = server.needs_code = server.choose = False
    server.posts, server.paths = [], []
    server.json = {}
    server.pages = {"/choose": "<h1>Verify it's you</h1><a href=/code>Text me</a>"}
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


AS_ROOT = sys.platform != "win32" and os.geteuid() == 0
if AS_ROOT and os.environ.get("AUTOPILOT_REQUIRE_SANDBOX"):
    raise RuntimeError("AUTOPILOT_REQUIRE_SANDBOX is set but tests run as root, so the sandboxed browser test can't run")


@pytest.fixture
def config(tmp_path):
    return BrowserConfig(data_dir=tmp_path, profile="test", headless=True, timeout=10,
                         egress=EgressPolicy(test_hosts=("127.0.0.1", "localhost")), sandbox=not AS_ROOT,
                         executable_path=os.environ.get("AUTOPILOT_TEST_BROWSER"))


@pytest.fixture
def session(config):
    with BrowserSession(config, sleep=lambda s: None) as s:
        yield s


@pytest.fixture(autouse=True)
def close_databases(monkeypatch):
    """Close every SQLite connection a test opened, so none is left to the garbage collector."""
    made = []
    real = sqlite3.connect

    def tracking(*args, **kwargs):
        con = real(*args, **kwargs)
        made.append(con)
        return con
    monkeypatch.setattr(sqlite3, "connect", tracking)
    yield
    for con in made:
        try:
            con.close()
        except sqlite3.ProgrammingError:    # opened by the app in another thread, and closed there
            pass


FORM = """<title>Shop</title><form method=post action=/buy>
<label>Search <input name=q></label>
<label>Size <select name=size><option>S</option><option>M</option><option value=l>Large</option></select></label>
<label><input type=checkbox name=gift> Gift</label>
<label>Password <input type=password name=pw></label>
<button type=button id=find onclick="document.getElementById('out').innerText='Found ' + this.form.q.value">Find</button>
<button type=submit>Buy now</button>
</form><p id=out></p><div class=item>One</div><div class=item>Two</div>
<a href="/next">Next page</a> <a href="{other}/home">Elsewhere</a>
<div style='height:2000px'></div><p id=bottom>Bottom</p>"""


@pytest.fixture
def shop(site):
    site.pages["/shop"] = FORM.format(other=site.url.replace("127.0.0.1", "localhost"))
    site.pages["/next"] = "<h1>Next</h1><p>Page two</p>"
    site.pages["/done"] = "<h1>Thanks for your order</h1>"
    return site


# A page with elements at fixed places, so tests can click them through the live view by position.
RECORD_PAGE = """<title>Rec</title><style>body{margin:0} .p{position:absolute;left:20px}</style>
<input id=q name=q aria-label=Search class=p style="top:20px;width:300px;height:30px">
<button id=go class=p style="top:80px;width:120px;height:40px" onclick="out.textContent='Found ' + q.value">Find</button>
<input type=password name=pw aria-label=Password class=p style="top:140px;width:300px;height:30px">
<a href=/next class=p style="top:200px;font-size:24px">Next page</a>
<p id=out class=p style="top:260px"></p>"""
POSITIONS = {"q": (100, 35), "go": (60, 100), "pw": (100, 155), "next": (60, 213)}


@pytest.fixture
def recsite(site):
    site.pages["/rec"] = RECORD_PAGE
    site.pages["/next"] = "<h1>Next</h1><p>Page two</p>"
    return site
