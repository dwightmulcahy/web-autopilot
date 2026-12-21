"""Run inside the hardened container: a headed, sandboxed browser behind the egress guard."""
import sys

from web_autopilot.core import BrowserConfig, BrowserSession, EgressDenied, EgressPolicy

with BrowserSession(BrowserConfig(data_dir="/tmp/smoke", profile="smoke", headless=False, verify_sandbox=True,
                                  egress=EgressPolicy())) as s:
    status = s.sandbox_status()
    s.page.set_content("<h1 style='font-family: Liberation Sans'>ok</h1>")
    fonts = s.page.evaluate("document.fonts.check('16px \"Liberation Sans\"')")
    try:
        s.open("http://127.0.0.1:8080/health")
        sys.exit("egress guard let the browser reach the app's own port")
    except EgressDenied as e:
        guard = str(e)
    print(f"display={s._xvfb is not None} sandbox={status} fonts={fonts} egress_blocked={guard!r}")
    if not (s._xvfb and status["sandboxed"] and fonts):
        sys.exit(1)
