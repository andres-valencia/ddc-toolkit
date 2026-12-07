#!/usr/bin/env python3
"""
ddc-web - web interface on top of lib/r45w.py.

There is not a single VCP code in this file: all monitor logic lives in the
core, and this is an HTTP layer. Adding a control is done in lib/r45w.py and it
shows up here and in the CLI on its own.

What this layer does solve, because it is specific to serving several clients:

  - The I2C bus is slow and does not tolerate concurrency, so requests are
    queued and applied from one worker thread, coalesced per control (out of
    three rapid clicks only the last one is applied).
  - POST answers in microseconds; the change is applied in the background.
  - State is cached and refreshed while someone is watching, so the interface
    also reflects whatever is changed with the monitor joystick.
  - Index-based reads (KVM, overclock...) cost a round trip each, so they are
    refreshed about once a minute instead of on every poll.

The interface itself is plain files in service/web/ (HTML, CSS, JS, fonts,
icons), served from a fixed list: nothing outside that list can be requested.
"""

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import r45w  # noqa: E402

HOST = os.environ.get("DDC_WEB_HOST", "0.0.0.0")
PORT = int(os.environ.get("DDC_WEB_PORT", "8081"))
POLL = 10
CLIENT_WINDOW = 60
EVERY_INDEXED = 6          # refresh cycles between index-based reads


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.values = {}
        self.applying = None
        self.error = None
        self.cycles = 0

    def refresh(self, force_indexed=False):
        with self.lock:
            self.cycles += 1
            with_indexed = force_indexed or self.cycles % EVERY_INDEXED == 0
        try:
            fresh = r45w.read(indexed=with_indexed)
        except r45w.MonitorError as e:
            with self.lock:
                self.error = str(e)
            return
        with self.lock:
            self.error = None
            if not with_indexed:
                # Keep whatever was last read by index instead of blanking it:
                # it rarely changes and re-reading it every 10 s is expensive.
                for k, v in fresh.items():
                    if v["value"] is None and self.values.get(k, {}).get("value") is not None:
                        fresh[k] = self.values[k]
            self.values = fresh

    def install(self, fresh):
        """Adopt a state that was already read, instead of reading again."""
        with self.lock:
            self.error = None
            for k, v in fresh.items():
                if v["value"] is None and self.values.get(k, {}).get("value") is not None:
                    fresh[k] = self.values[k]
            self.values = fresh

    def patch(self, key, value):
        """Record a value the monitor has already confirmed.

        ddcutil verifies an ordinary write itself, so re-reading the monitor to
        learn what we just told it is a round trip that buys nothing."""
        c = r45w.BY_KEY[key]
        with self.lock:
            self.values[key] = {"value": value, "text": r45w.text_of(c, value),
                                "max": c.get("max")}

    def refresh_index(self, key):
        c = r45w.BY_KEY[key]
        try:
            val = r45w.read_index(int(c["read"].split(":")[1], 16))
        except r45w.MonitorError:
            return
        with self.lock:
            self.values[key] = {"value": val, "text": r45w.text_of(c, val),
                                "max": c.get("max")}

    def snapshot(self):
        with self.lock:
            vals, err, applying = dict(self.values), self.error, self.applying
        with requests:
            flying = sorted(inflight)
        aliases = r45w.load_aliases()
        controls = []
        for c in r45w.CONTROLS:
            e = vals.get(c["key"], {})
            item = {k: c[k] for k in ("key", "name", "type", "group")}
            item.update(value=e.get("value"), text=e.get("text", "-"),
                        help=c.get("help"), writable=bool(c["write"]),
                        slow=bool(c.get("slow")))
            if c["type"] == "range":
                item["max"] = c.get("max", 100)
            elif c["type"] == "enum":
                item["options"] = [{"txt": o["txt"], "sub": o.get("sub"),
                                    "val": o["val"], "state": o.get("state", o["val"]),
                                    **({"sizes": o["sizes"]} if "sizes" in o else {})}
                                   for o in r45w.options_of(c, aliases)]
            elif c["type"] == "action":
                item["write_value"] = c["value"]
            controls.append(item)
        owners = r45w.load_kvm_owners()
        return {"controls": controls, "groups": r45w.GROUPS,
                "inputs": [{"code": code, "port": port, "alias": aliases.get(code)}
                           for code, port in r45w.PORTS.items()],
                "upstreams": [{"value": up, "port": port, "owner": owners.get(up)}
                              for up, port in sorted(r45w.UPSTREAMS.items(), reverse=True)],
                "inset": vals.get("_inset", {}).get("value"),
                "layout": vals.get("_layout", {}).get("text", "unknown"),
                "applying": applying, "inflight": flying, "error": err}


state = State()
requests = threading.Condition()
pending = {}
inflight = set()           # queued or being applied; guarded by `requests`
last_client = 0.0


def worker():
    global pending
    # A quick read first so the interface paints straight away, then the full
    # one: the index reads are five round trips and take ~20 s.
    state.refresh()
    state.refresh(force_indexed=True)
    while True:
        with requests:
            if not pending:
                requests.wait(timeout=POLL)
            work, pending = pending, {}
        if not work:
            if time.time() - last_client < CLIENT_WINDOW:
                state.refresh()
            continue
        # Layout first: if a mode change and a source change arrive together,
        # the source must be applied on the new layout.
        for key in sorted(work, key=lambda k: 0 if k == "mode" else 1):
            c = r45w.BY_KEY[key]
            with state.lock:
                state.applying = key
            try:
                err = r45w.write(key, work[key], previous=state.values or None)
                if err:
                    # In this order: a good read clears the error.
                    state.refresh()
                    with state.lock:
                        state.error = err
                elif c.get("slow"):
                    # wait_until_stable ends holding a settled read; asking the
                    # monitor again for the same thing is a third round trip.
                    settled = r45w.wait_until_stable()
                    if settled:
                        state.install(settled)
                    else:
                        state.refresh()
                    # Only the KVM enable flag lives behind the index; the
                    # peripheral side is a plain register and came with the read.
                    if c["read"].startswith("kvm:"):
                        state.refresh_index(key)
                else:
                    # ddcutil verified this write itself. There is nothing left
                    # to find out, so do not spend a read finding it out.
                    state.patch(key, work[key])
            finally:
                with state.lock:
                    state.applying = None
                with requests:
                    inflight.discard(key)




WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
# path -> (file, content type, cache). The page, styles and script revalidate
# on every load so an update shows at once; fonts and icons rarely change.
STATIC = {
    "/":                       ("index.html",             "text/html; charset=utf-8", "no-cache"),
    "/index.html":             ("index.html",             "text/html; charset=utf-8", "no-cache"),
    "/app.css":                ("app.css",                "text/css; charset=utf-8", "no-cache"),
    "/app.js":                 ("app.js",                 "text/javascript; charset=utf-8", "no-cache"),
    "/manifest.webmanifest":   ("manifest.webmanifest",   "application/manifest+json", "no-cache"),
    "/icon.svg":               ("icon.svg",               "image/svg+xml", "max-age=604800"),
    "/icon-192.png":           ("icon-192.png",           "image/png", "max-age=604800"),
    "/icon-512.png":           ("icon-512.png",           "image/png", "max-age=604800"),
    "/fonts/geist.woff2":      ("fonts/geist.woff2",      "font/woff2", "max-age=604800"),
    "/fonts/geist-mono.woff2": ("fonts/geist-mono.woff2", "font/woff2", "max-age=604800"),
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, body, kind="application/json; charset=utf-8", cache="no-store"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        global last_client
        path = self.path.partition("?")[0]
        if path in STATIC:
            name, kind, cache = STATIC[path]
            try:
                with open(os.path.join(WEB, name), "rb") as fh:
                    self._send(200, fh.read(), kind, cache)
            except OSError:
                self._send(404, json.dumps({"error": "missing file: " + name}))
        elif path == "/api/state":
            last_client = time.time()
            self._send(200, json.dumps(state.snapshot()))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        parts = self.path.partition("?")[0].strip("/").split("/")
        if len(parts) != 4 or parts[:2] != ["api", "control"]:
            return self._send(404, json.dumps({"error": "not found"}))
        key, text = parts[2], parts[3]
        c = r45w.BY_KEY.get(key)
        if not c:
            return self._send(400, json.dumps({"error": "unknown control"}))
        if not c["write"]:
            return self._send(400, json.dumps({"error": "read-only control"}))
        try:
            value = int(text, 0)
        except ValueError:
            return self._send(400, json.dumps({"error": "value is not a number"}))
        # Whitelist straight from the core: this is reachable from every device
        # on the tailnet.
        if value not in r45w.valid_values(c):
            return self._send(400, json.dumps({"error": "value not allowed"}))

        with requests:
            pending[key] = value
            inflight.add(key)
            requests.notify()
        self._send(202, json.dumps({"queued": key, "value": value}))

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=worker, daemon=True).start()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"ddc-web listening on http://{HOST}:{PORT}", flush=True)
    srv.serve_forever()
