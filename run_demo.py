#!/usr/bin/env python3
"""
Cold start to proven, on Windows, macOS or Linux.

    python run_demo.py                      remittance vertical, live mode
    python run_demo.py --vertical freight   a different vertical, same engine
    python run_demo.py --mode shadow        full pipeline, nothing delivered
    python run_demo.py --serve-only         just start the service, run no tests
    python run_demo.py --exit-after-tests   run the suites, stop, exit (CI / agents)
    python run_demo.py --serve-only --bind 0.0.0.0
                                            reachable from a container / another
                                            machine — requires INGESTION_API_KEY

By default the service keeps running so you can open the dashboard; press Ctrl+C
to stop it. Pass --exit-after-tests when something is driving this
non-interactively and must not block.

This is the cross-platform twin of run_demo.sh — same steps, no bash needed.
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

# Windows consoles and piped output default to cp1252, which cannot encode the
# box-drawing and arrow characters below. Degrade the glyphs instead of dying.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

ROOT = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable


def say(msg: str) -> None:
    print(f"\n\033[36m▸ {msg}\033[0m", flush=True)


def run(args: list[str], env: dict | None = None, check: bool = True) -> int:
    proc = subprocess.run(args, cwd=ROOT, env=env)
    if check and proc.returncode != 0:
        print(f"\n\033[31mstep failed: {' '.join(args)}\033[0m")
        sys.exit(proc.returncode)
    return proc.returncode


def check_deps() -> None:
    missing = []
    for mod, pkg in [("fastapi", "fastapi"), ("uvicorn", "uvicorn"),
                     ("sqlalchemy", "sqlalchemy"), ("yaml", "PyYAML"),
                     ("pdfplumber", "pdfplumber"), ("httpx", "httpx"),
                     ("reportlab", "reportlab"), ("multipart", "python-multipart")]:
        try:
            __import__(mod)
        except ImportError:
            missing.append(pkg)
    if missing:
        print("\n\033[31mMissing packages:\033[0m " + ", ".join(missing))
        print(f"\nInstall them with:\n    {PY} -m pip install -r requirements.txt\n")
        sys.exit(1)


def wait_for_health(port: int, timeout: int = 45) -> dict | None:
    import json
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                return json.loads(r.read())
        except (urllib.error.URLError, ConnectionError, OSError):
            time.sleep(1)
    return None


def port_in_use(port: int) -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vertical", default=os.environ.get("VERTICAL", "remittance"))
    ap.add_argument("--mode", default="live", choices=["corpus", "shadow", "pilot", "live"])
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8099)))
    ap.add_argument("--bind", default="127.0.0.1",
                    help="interface uvicorn listens on (default 127.0.0.1). Use 0.0.0.0 "
                         "so n8n in Docker can reach the service at "
                         "http://host.docker.internal:<port>; anything other than "
                         "127.0.0.1 requires INGESTION_API_KEY in the environment")
    ap.add_argument("--serve-only", action="store_true",
                    help="start the service without running the test suites")
    ap.add_argument("--keep-data", action="store_true",
                    help="do not wipe the database first")
    ap.add_argument("--exit-after-tests", action="store_true",
                    help="stop the service and exit once the suites finish, "
                         "instead of leaving the dashboard up (use in CI or from an agent)")
    args = ap.parse_args()

    check_deps()

    vdir = os.path.join(ROOT, "config", "verticals", args.vertical)
    if not os.path.isdir(vdir):
        available = sorted(os.listdir(os.path.join(ROOT, "config", "verticals")))
        print(f"\n\033[31mNo vertical named {args.vertical!r}.\033[0m Available: {available}")
        return 1

    # Loopback is the only interface that is safe without a key: every other
    # bind makes /ingest and /api reachable by whatever shares the network, and
    # an unauthenticated /ingest can release a document into any account.
    if args.bind != "127.0.0.1" and not os.environ.get("INGESTION_API_KEY", "").strip():
        print(f"\n\033[31mRefusing to bind {args.bind} without INGESTION_API_KEY.\033[0m\n"
              "  Binding anything other than 127.0.0.1 exposes /ingest, /api and /admin\n"
              "  to the network, and without a key they accept any caller. Set the key\n"
              "  in this shell first (the same value n8n will send as x-api-key):\n"
              "    PowerShell   $env:INGESTION_API_KEY = '<your key>'\n"
              "    bash         export INGESTION_API_KEY='<your key>'\n"
              "  then run this command again.")
        return 1

    if port_in_use(args.port):
        print(f"\n\033[31mPort {args.port} is already in use.\033[0m "
              f"Stop the other instance, or pass --port 8100.")
        return 1

    # The stage is set the way a real deployment sets it — in the environment,
    # not as a request parameter. A request can only ever narrow it.
    env = {**os.environ, "VERTICAL": args.vertical, "ROLLOUT_MODE": args.mode,
           "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    # The demo's stand-in client API lives inside this same service.
    env.setdefault("APP_API_BASE", f"http://127.0.0.1:{args.port}/mock-app")
    env.setdefault("APP_API_TOKEN", "demo-token")

    if not args.keep_data:
        say("clearing state (database + quarantined files)")
        db = os.path.join(ROOT, "data", "ingestion.db")
        if os.path.exists(db):
            os.remove(db)
        shutil.rmtree(os.path.join(ROOT, "data", "quarantine"), ignore_errors=True)

    gen = os.path.join(ROOT, "corpus", args.vertical, "generate.py")
    if os.path.exists(gen):
        say(f"rebuilding the {args.vertical} corpus")
        run([PY, gen], env=env)

    say(f"starting the service on {args.bind}:{args.port} (vertical: {args.vertical})")
    log_path = os.path.join(ROOT, "data", "service.log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    log = open(log_path, "w", encoding="utf-8", errors="replace")
    creation = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    service = subprocess.Popen(
        [PY, "-m", "uvicorn", "app.main:app", "--host", args.bind,
         "--port", str(args.port), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=creation)

    health = wait_for_health(args.port)
    if not health:
        service.terminate()
        print(f"\n\033[31mThe service did not come up.\033[0m See {log_path}")
        print(open(log_path, encoding="utf-8", errors="replace").read()[-2000:])
        return 1
    print(f"  {health}")

    failures = 0
    try:
        if not args.serve_only:
            failures += run([PY, os.path.join("tests", "run_corpus.py"),
                             "--mode", args.mode], env=env,
                            check=not args.exit_after_tests)
            failures += run([PY, os.path.join("tests", "prove_reliability.py")],
                            env=env, check=False)
            failures += run([PY, os.path.join("tests", "test_findings.py")],
                            env=env, check=False)
            failures += run([PY, os.path.join("tests", "test_ui.py")],
                            env=env, check=False)

        print(f"\n\033[36m▸ dashboard: http://127.0.0.1:{args.port}\033[0m")
        if args.bind != "127.0.0.1":
            print(f"  from a Docker container: http://host.docker.internal:{args.port}")
        print(f"  service log: {log_path}")

        if args.exit_after_tests:
            print("  --exit-after-tests: stopping the service\n")
        else:
            print("  press Ctrl+C to stop the service\n")
            service.wait()
    except KeyboardInterrupt:
        print("\nstopping the service…")
    finally:
        if service.poll() is None:
            if os.name == "nt":
                service.send_signal(signal.CTRL_BREAK_EVENT)
                time.sleep(1)
            service.terminate()
            try:
                service.wait(timeout=10)
            except subprocess.TimeoutExpired:
                service.kill()
        log.close()
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
