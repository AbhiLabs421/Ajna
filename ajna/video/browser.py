"""Draw and compress the video in the Chrome or Edge that is already installed.

Every frame is drawn for its own moment and handed to the encoder, so a slow
computer makes the video later, never jerkier. The page talks only to a server
on this machine, behind an address nobody else knows, and loads nothing from
the internet.
"""

import http.server
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from . import mp4
from .page import PAGE

SILENCE = 60            # seconds without a word from the page before giving up


class BrowserError(ValueError):
    pass


def find():
    """The path of a Chromium browser, or None."""
    if os.environ.get("AJNA_BROWSER"):
        return os.environ["AJNA_BROWSER"]
    names = ("google-chrome", "google-chrome-stable", "chrome", "microsoft-edge", "msedge", "brave-browser",
             "chromium", "chromium-browser")
    paths = []
    if sys.platform == "win32":
        for base in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            root = os.environ.get(base)
            if root:
                paths += [os.path.join(root, *p.split("/")) for p in (
                    "Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe",
                    "BraveSoftware/Brave-Browser/Application/brave.exe")]
        paths.sort(key=lambda p: "chrome.exe" not in p)
    elif sys.platform == "darwin":
        paths = ["/Applications/%s.app/Contents/MacOS/%s" % (n, n) for n in (
            "Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium")]
    for path in paths:
        if os.path.isfile(path):
            return path
    for name in names:
        if shutil.which(name):
            return shutil.which(name)
    return None


def run(job, files, out=None, progress=None):
    """Give `job` to the page. Returns {"meta": ..., "stills": [png, ...]}.

    `files` maps the names the page may ask for to paths on disk.
    """
    exe = find()
    if not exe:
        raise BrowserError("making a video needs Chrome or Edge, and neither was found. Install one, or set "
                           "AJNA_BROWSER to its path")
    key, got, over = "/" + secrets.token_urlsafe(18) + "/", {"stills": []}, threading.Event()
    seen = [time.time()]
    part = out + ".part" if out else None

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self, code, body=b"", kind="application/octet-stream"):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def do_GET(self):
            seen[0] = time.time()
            name = self.path[len(key):] if self.path.startswith(key) else None
            if name == "":
                return self.answer(200, PAGE.encode(), "text/html; charset=utf-8")
            if name == "job":
                return self.answer(200, json.dumps(job).encode(), "application/json")
            path = part if name == "check.mp4" else files.get(name)
            if not path:
                return self.answer(404)
            with open(path, "rb") as fh:
                self.answer(200, fh.read(), "video/mp4" if name == "check.mp4" else "application/octet-stream")

        def do_POST(self):
            seen[0] = time.time()
            if not self.path.startswith(key):
                return self.answer(404)
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            name, code = self.path[len(key):], 200
            try:
                if name == "progress" and progress:
                    progress(*json.loads(body.decode()))
                elif name == "still":
                    got["stills"].append(body)
                elif name == "meta":
                    got["meta"] = json.loads(body.decode())
                elif name == "blob":
                    mp4.write(part, got["meta"], body)
                elif name == "error":
                    got["error"] = body.decode("utf-8", "replace")
            except Exception as exc:
                got["error"], code = str(exc), 500
            self.answer(code)
            if name in ("done", "error") or "error" in got:
                over.set()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = tempfile.mkdtemp(prefix="ajna-browser-")
    proc = None
    try:
        proc = subprocess.Popen(
            [exe, "--headless=new", "--user-data-dir=" + profile, "--no-first-run", "--no-default-browser-check",
             "--disable-extensions", "--disable-background-networking", "--disable-sync", "--mute-audio",
             "--enable-unsafe-swiftshader", "http://127.0.0.1:%d%s" % (server.server_address[1], key)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        while not over.wait(0.2):
            if time.time() - seen[0] > SILENCE:
                raise BrowserError("the browser stopped answering, so no video was made")
            if proc.poll() is not None and time.time() - seen[0] > 5:
                raise BrowserError("the browser closed before the video was finished")
        if got.get("error"):
            raise BrowserError("the browser could not make the video: " + got["error"][:300])
        if out:
            os.replace(part, out)
        return got
    except OSError as exc:
        raise BrowserError("could not start %s: %s" % (exe, exc))
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
        server.shutdown()
        server.server_close()
        if part and os.path.exists(part):
            os.remove(part)
        for _ in range(10):                     # the browser lets go of its files a moment later
            shutil.rmtree(profile, True)
            if not os.path.exists(profile):
                break
            time.sleep(0.2)
