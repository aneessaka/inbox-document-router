#!/usr/bin/env python3
"""
Dashboard smoke test — the operations UI, headless, in both themes.

Runs against an already-started service (SERVICE_BASE, default :8099) after
the corpus so there is real data to render. Every check waits for a condition
rather than sleeping.

Browser: Playwright if the package is importable; otherwise a Chromium that
Playwright, Edge or Chrome left on the machine, driven over the DevTools
protocol with the standard library only. With no browser at all the suite
SKIPS (exit 0) and says so — the gate does not fail for a missing browser.
"""
from __future__ import annotations

import base64
import glob
import json
import os
import socket
import struct
import subprocess
import sys
import time
import urllib.request

# Same guard as the other suites: a cp1252 console cannot print the dashes and
# arrows below, and a suite that dies on its banner reports 0/1 for the wrong reason.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

BASE = os.environ.get("SERVICE_BASE", "http://127.0.0.1:8099")
G, R, D, X ="\033[32m", "\033[31m", "\033[2m", "\033[0m"
passed = failed = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  {G}PASS{X}  {label}")
    else:
        failed += 1
        print(f"  {R}FAIL{X}  {label}")
    if detail:
        print(f"        {D}{detail}{X}")


def skip(reason: str) -> int:
    print("\n" + "─" * 92)
    print("  DASHBOARD UI TEST")
    print("─" * 92)
    print(f"  {D}SKIP  {reason}{X}")
    print(f"  {D}      pip install playwright && playwright install chromium  (or have Edge/Chrome present){X}\n")
    return 0


# ----------------------------------------------------------------- driver --
# One tiny interface both backends implement: goto, eval(js) -> value,
# emulate(dark, width, reduced_motion), errors() -> list, close().

class PlaywrightDriver:
    def __init__(self):
        from playwright.sync_api import sync_playwright  # noqa
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch()
        self.ctx = self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.page = self.ctx.new_page()
        self._errors: list[str] = []
        self.page.on("pageerror", lambda e: self._errors.append(str(e)))
        self.page.on("console", lambda m: self._errors.append(m.text) if m.type == "error" else None)

    def goto(self, url):
        self.page.goto(url, wait_until="domcontentloaded")

    def eval(self, js):
        return self.page.evaluate(js)

    def emulate(self, dark=False, width=1280, reduced_motion=False):
        self.page.set_viewport_size({"width": width, "height": 900})
        self.page.emulate_media(color_scheme="dark" if dark else "light",
                                reduced_motion="reduce" if reduced_motion else "no-preference")

    def errors(self):
        return list(self._errors)

    def close(self):
        self.browser.close()
        self._pw.stop()


def find_chromium() -> str | None:
    cands = []
    cache = os.path.join(os.environ.get("LOCALAPPDATA", ""), "ms-playwright")
    cands += sorted(glob.glob(os.path.join(cache, "chromium-*", "chrome-win*", "chrome.exe")), reverse=True)
    cands += sorted(glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux/chrome")), reverse=True)
    cands += [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    return next((c for c in cands if os.path.exists(c)), None)


class CdpDriver:
    """Headless Chromium over the DevTools protocol, no third-party package."""

    def __init__(self, exe: str):
        self.port = 9455
        self.profile = os.path.join(os.environ.get("TEMP", "/tmp"), "idr-ui-test-profile")
        self.proc = subprocess.Popen(
            [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
             f"--remote-debugging-port={self.port}", f"--user-data-dir={self.profile}",
             "--window-size=1280,900", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        page = self._wait_for(lambda: next(t for t in json.load(urllib.request.urlopen(
            f"http://127.0.0.1:{self.port}/json")) if t["type"] == "page"), 20)
        host, rest = page["webSocketDebuggerUrl"][5:].split("/", 1)
        h, p = host.split(":")
        self.sock = socket.create_connection((h, int(p)))
        self.sock.sendall((f"GET /{rest} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            self.buf += self.sock.recv(4096)
        self.buf = self.buf.split(b"\r\n\r\n", 1)[1]
        self.mid = 0
        self._errors: list[str] = []
        self.call("Runtime.enable")
        self.call("Page.enable")

    @staticmethod
    def _wait_for(fn, timeout):
        deadline = time.time() + timeout
        while True:
            try:
                return fn()
            except Exception:
                if time.time() > deadline:
                    raise
                time.sleep(0.2)

    def _send(self, obj):
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        n = len(data)
        hdr = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else
                               bytes([0xFE]) + struct.pack(">H", n) if n < 65536 else
                               bytes([0xFF]) + struct.pack(">Q", n))
        self.sock.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _recv(self):
        while len(self.buf) < 2:
            self.buf += self.sock.recv(65536)
        n = self.buf[1] & 0x7F
        off = 2
        if n == 126:
            while len(self.buf) < 4:
                self.buf += self.sock.recv(65536)
            n = struct.unpack(">H", self.buf[2:4])[0]
            off = 4
        elif n == 127:
            while len(self.buf) < 10:
                self.buf += self.sock.recv(65536)
            n = struct.unpack(">Q", self.buf[2:10])[0]
            off = 10
        while len(self.buf) < off + n:
            self.buf += self.sock.recv(65536)
        frame, self.buf = self.buf[off:off + n], self.buf[off + n:]
        return json.loads(frame)

    def call(self, method, **params):
        self.mid += 1
        self._send({"id": self.mid, "method": method, "params": params})
        while True:
            m = self._recv()
            if m.get("method") == "Runtime.exceptionThrown":
                ed = m["params"]["exceptionDetails"]
                self._errors.append((ed.get("text") or "") + " " +
                                    str(ed.get("exception", {}).get("description", ""))[:200])
            elif m.get("method") == "Runtime.consoleAPICalled" and m["params"]["type"] == "error":
                self._errors.append(" ".join(str(a.get("value")) for a in m["params"]["args"]))
            if m.get("id") == self.mid:
                return m.get("result", {})

    def goto(self, url):
        self.call("Page.navigate", url=url)

    def eval(self, js):
        r = self.call("Runtime.evaluate", expression=js, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise RuntimeError(str(r["exceptionDetails"].get("exception", {}).get("description", "eval failed"))[:300])
        return r.get("result", {}).get("value")

    def emulate(self, dark=False, width=1280, reduced_motion=False):
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=width < 700)
        self.call("Emulation.setEmulatedMedia", features=[
            {"name": "prefers-color-scheme", "value": "dark" if dark else "light"},
            {"name": "prefers-reduced-motion", "value": "reduce" if reduced_motion else "no-preference"}])

    def errors(self):
        return list(self._errors)

    def close(self):
        try:
            self.sock.close()
        finally:
            self.proc.kill()


def wait_for(drv, js: str, timeout: float = 15.0, what: str = ""):
    """Poll a JS expression until it is truthy; return its value."""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = drv.eval(js)
        except RuntimeError as exc:
            last = None
            err = str(exc)
        if last:
            return last
        time.sleep(0.1)
    raise TimeoutError(f"timed out waiting for {what or js[:80]!r} (last value {last!r})")


# ------------------------------------------------------------------ tests --
def run_theme(drv, dark: bool) -> None:
    theme = "dark" if dark else "light"
    print("\n" + "─" * 92)
    print(f"  {theme.upper()} THEME")
    print("─" * 92)
    drv.emulate(dark=dark, width=1280)
    drv.goto(BASE + "/")
    wait_for(drv, "document.getElementById('tiles') && document.querySelectorAll('#tiles .tile').length >= 4", what="stat tiles")
    bg = drv.eval("getComputedStyle(document.body).backgroundColor")
    check(f"page renders in the {theme} theme", bool(bg) and (bg != "rgb(243, 244, 246)") == dark, f"body background {bg}")

    def tab(name):
        drv.eval(f"document.querySelector('nav.tabs button[data-t=\"{name}\"]').click()")

    # Review queue: real content — rail, form, meters
    tab("queue")
    wait_for(drv, "!!document.getElementById('ws') && document.querySelectorAll('#qlist .row').length > 0", what="queue rows")
    n = drv.eval("document.querySelectorAll('#qlist .row').length")
    check("Review queue lists the open items", n > 0, f"{n} rows")
    # pick a held item that has a document so the form and the meters exist
    drv.eval("(()=>{const x=Q.rows.find(r=>r.kind==='low_confidence_identifier')||Q.rows.find(r=>r.document); select(x.id,false);})()")
    wait_for(drv, "!!document.querySelector('#journey .jr')", what="journey rail in the queue pane")
    parts = drv.eval("JSON.stringify({steps: document.querySelectorAll('#journey .js').length, stop: !!document.querySelector('#journey .js.stop'), "
                     "form: !!document.querySelector('#qdetail .form'), release: !!document.getElementById('qrelease'), "
                     "meters: document.querySelectorAll('#journey .meter').length, ticks: document.querySelectorAll('#journey .meter .tick').length})")
    parts = json.loads(parts)
    check("selected item shows the seven-step rail with a stopping step", parts["steps"] == 7 and parts["stop"], str(parts))
    check("selected item shows the release form", parts["form"] and parts["release"])
    check("selected item draws confidence / score meters with the threshold tick", parts["meters"] >= 1 and parts["ticks"] == parts["meters"], f"{parts['meters']} meters")

    # Activity: rows + slide-over + journey
    tab("activity")
    wait_for(drv, "document.querySelectorAll('#alist tr.row-link').length > 0", what="activity rows")
    rows = drv.eval("document.querySelectorAll('#alist tr.row-link').length")
    strips = drv.eval("document.querySelectorAll('#alist .fs').length")
    check("Activity lists emails with a file strip per row", rows > 0 and strips == rows, f"{rows} rows, {strips} strips")
    drv.eval("document.querySelector('#alist tr.row-link').click()")
    wait_for(drv, "overOpen() && document.querySelectorAll('#over-body .jr').length > 0", what="slide-over with journey")
    over = json.loads(drv.eval("JSON.stringify({rails: document.querySelectorAll('#over-body .jr').length, open: document.querySelectorAll('#over-body details[open]').length, audit: document.querySelectorAll('#over-body .tl > div').length, w: document.getElementById('over').getBoundingClientRect().width})"))
    check("email slide-over renders the journey rail and the audit trail", over["rails"] >= 1 and over["open"] >= 1 and over["audit"] >= 1, str(over))
    drv.eval("closeOver()")
    wait_for(drv, "!overOpen()", what="slide-over closed")

    # Routing
    tab("routing")
    wait_for(drv, "document.querySelectorAll('#view tbody tr[data-id]').length > 0", what="routing rows")
    rt = json.loads(drv.eval("JSON.stringify({rows: document.querySelectorAll('#view tbody tr[data-id]').length, count: document.querySelector('.rt-bar .count').textContent, add: !!document.getElementById('radd')})"))
    check("Routing renders the table, the count and the add form", rt["rows"] > 0 and "active" in rt["count"] and rt["add"], rt["count"])

    # Rules + tester
    tab("rules")
    wait_for(drv, "document.querySelectorAll('.rsec').length >= 7", what="rules sections")
    ru = json.loads(drv.eval("JSON.stringify({sections: document.querySelectorAll('.rsec').length, cards: document.querySelectorAll('.dtcard').length, strategies: document.querySelectorAll('.strat:not(.hdr)').length, stages: document.querySelectorAll('.stage-step.now').length})"))
    check("Rules renders every section from the loaded config", ru["sections"] >= 7 and ru["cards"] > 0 and ru["strategies"] > 0 and ru["stages"] == 1, str(ru))
    drv.eval("document.getElementById('tsample').click(); document.getElementById('tform').requestSubmit()")
    wait_for(drv, "!!document.querySelector('#tresult .verdict')", what="tester verdict")
    verdict = drv.eval("document.querySelector('#tresult .verdict').textContent")
    rail = drv.eval("document.querySelectorAll('#tresult .jr .js').length")
    check("rules tester returns a verdict and a rail for the sample file", bool(verdict.strip()) and rail == 7, verdict.strip().split("\n")[0])

    # 400px: no horizontal page scroll on any tab
    drv.emulate(dark=dark, width=400)
    widths = {}
    for name in ("queue", "activity", "routing", "rules"):
        tab(name)
        wait_for(drv, "!document.querySelector('#view .skels')", what=f"{name} loaded at 400px")
        widths[name] = json.loads(drv.eval("JSON.stringify([document.documentElement.scrollWidth, document.documentElement.clientWidth])"))
    check("no horizontal page scroll at 400px on any tab", all(w[0] <= w[1] for w in widths.values()), str(widths))
    drv.emulate(dark=dark, width=1280)

    errs = drv.errors()
    check(f"zero console errors in the {theme} theme", not errs, "; ".join(errs)[:300])


def main() -> int:
    # service must be up
    try:
        urllib.request.urlopen(BASE + "/health", timeout=5).read()
    except Exception as exc:
        print(f"\n{R}service not reachable at {BASE}: {exc}{X}")
        return 1
    drv = None
    try:
        try:
            drv = PlaywrightDriver()
            kind = "Playwright Chromium"
        except Exception:
            exe = find_chromium()
            if not exe:
                return skip("no browser available — the Playwright package is not installed and no Chromium/Edge/Chrome was found")
            drv = CdpDriver(exe)
            kind = f"DevTools-driven {os.path.basename(exe)} (Playwright package not installed)"
    except Exception as exc:
        return skip(f"browser could not start: {exc}")

    print("\n" + "=" * 92)
    print(f"  DASHBOARD UI — headless, both themes — {kind}")
    print("=" * 92)
    t0 = time.time()
    try:
        run_theme(drv, dark=False)
        run_theme(drv, dark=True)
    except Exception as exc:
        check("suite completed", False, f"{type(exc).__name__}: {exc}")
    finally:
        drv.close()
    print("\n" + "=" * 92)
    print(f"  {passed} passed, {failed} failed  ·  {time.time() - t0:.1f}s")
    print("=" * 92 + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
