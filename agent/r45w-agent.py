#!/usr/bin/env python3
"""Moves a Logitech keyboard and mouse between machines along with the screen.

Runs on every machine the keyboard and mouse switch between (Linux, macOS,
Windows), with the Easy-Switch channel (1-3) that reaches that machine. Every
second it tells the board which channel each device it sees is on, and hears
where they should be; when that changes, the machine holding a device sends it
on, because only that machine can. The Calculator key asks the board to move
them to the other machine on screen, and so does holding the pointer for a
moment at the middle of the seam between the two (the hot zone).

Only the HID++ vendor collections are opened (usage page 0xFF00 and up), never
the keyboard or mouse input collections: keystrokes and pointer motion are not
read. No administrator rights are needed.

  r45w-agent.py run --board http://192.168.1.240 --me 2
  r45w-agent.py status
  r45w-agent.py toggle --board http://192.168.1.240
  r45w-agent.py pointer              # what the hot zone sees

Needs the hidapi package (pip install hidapi); on Linux also jeepney, and the
GNOME Shell extension in agent/gnome-extension for the hot zone. On macOS, grant
Input Monitoring to the Python that runs this.
"""

import argparse
import atexit
import json
import os
import signal
import struct
import sys
import time
import urllib.error
import urllib.request

if sys.platform.startswith("linux"):
    import hidraw as hid             # hidapi's own "hid" uses libusb there, which takes the receiver from the kernel
else:
    import hid

if sys.platform == "darwin":
    # hidapi opens devices exclusively on macOS, and Logi Options+ holds them too.
    import ctypes
    ctypes.CDLL(hid.__file__).hid_darwin_set_open_exclusive(0)

LOGITECH = 0x046D
RECEIVERS = {0xC52B, 0xC532, 0xC534, 0xC539, 0xC53A, 0xC53F, 0xC541, 0xC545, 0xC547, 0xC548}
SHORT, LONG = 0x10, 0x11
SW_ID = 0x0A
DIRECT = 0xFF                        # device index over Bluetooth
ROOT, NAME, CHANGE_HOST, REPROG = 0x0000, 0x0005, 0x1814, 0x1B04
CALCULATOR = 0x000A                  # control id of the Calculator key
DIVERT = 0x03                        # divert, and the bit saying the divert bit is meant

BEAT, SCAN, LOOK_AGAIN, REDIVERT = 1.0, 3.0, 10.0, 30.0
STALE = 10000                        # ms: an order older than this was missed, e.g. asleep


def log(*parts):
    print(time.strftime("%H:%M:%S"), *parts, file=sys.stderr, flush=True)


class HidppError(Exception):
    pass


# ------------------------------------------------------------------- links --

class Link:
    """One way to reach devices: a receiver (indices 1-6) or one Bluetooth
    device (index 0xFF, long reports only)."""

    def __init__(self, label, short_path, long_path, indices):
        self.label, self.indices = label, indices
        self.handles = {}
        for path in {p for p in (short_path, long_path) if p}:
            h = hid.device()
            h.open_path(path)
            h.set_nonblocking(1)
            self.handles[path] = h
        self.short = self.handles.get(short_path)
        self.long = self.handles.get(long_path) or self.short
        self.key = (short_path, long_path)

    def close(self):
        for h in self.handles.values():
            try:
                h.close()
            except Exception:
                pass

    def write(self, msg):
        out = self.short if msg[0] == SHORT else self.long
        if out.write(msg) < 0:
            raise OSError("write failed")

    def read(self):
        for h in self.handles.values():
            r = h.read(64)
            if r:
                return bytes(r)
        return None


def find_links(known):
    """Opens every receiver and Bluetooth device not already open in known."""
    receivers, direct = {}, {}
    for d in hid.enumerate(LOGITECH, 0):
        page, usage, path = d["usage_page"], d["usage"], d["path"]
        if d["product_id"] in RECEIVERS and page == 0xFF00 and usage in (1, 2):
            # One path for both on Linux; a path per collection on Windows and macOS.
            key = (d.get("serial_number"), d["interface_number"], d["product_id"])
            receivers.setdefault(key, {})[usage] = path
        elif page == 0xFF43 and usage == 0x0202:
            direct[path] = d.get("product_string") or "Bluetooth device"
    links = []
    for paths in receivers.values():
        s, l = paths.get(1), paths.get(2)
        if (s, l) not in known:
            try:
                links.append(Link("receiver", s, l, range(1, 7)))
            except OSError as e:
                log("cannot open a receiver:", e)
    for path, name in direct.items():
        if (None, path) not in known:
            try:
                links.append(Link(name, None, path, [DIRECT]))
            except OSError as e:
                log(f"cannot open {name}:", e)
    return links


# ------------------------------------------------------------------ pointer --
# The hot zone: holding the pointer at the middle of the seam between the two
# machines on screen moves the keyboard and mouse across, as the Calculator key
# does. Each system is asked where its pointer is and where the R45w lies among
# its screens; pointer motion itself is never read.

R45W_VENDOR, R45W_PRODUCT = 0x30AE, 0x67B1     # "LEN", from the monitor's EDID
EDGE = 3                                       # pixels in from the seam
RECT_AGAIN = 5.0                               # s: screens can be rearranged


class WindowsPointer:
    def __init__(self):
        import ctypes
        from ctypes import wintypes as w
        self.c = ctypes
        u = self.u = ctypes.WinDLL("user32")
        try:                                   # real pixels, not ones scaled for this process
            u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            u.SetProcessDPIAware()

        class MonitorInfo(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT),
                        ("dwFlags", w.DWORD), ("szDevice", w.WCHAR * 32)]

        class DisplayDevice(ctypes.Structure):
            _fields_ = [("cb", w.DWORD), ("DeviceName", w.WCHAR * 32), ("DeviceString", w.WCHAR * 128),
                        ("StateFlags", w.DWORD), ("DeviceID", w.WCHAR * 128), ("DeviceKey", w.WCHAR * 128)]

        self.MonitorInfo, self.DisplayDevice = MonitorInfo, DisplayDevice
        self.Each = ctypes.WINFUNCTYPE(w.BOOL, w.HMONITOR, w.HDC, ctypes.c_void_p, w.LPARAM)
        u.EnumDisplayMonitors.argtypes = [w.HDC, ctypes.c_void_p, self.Each, w.LPARAM]
        u.GetMonitorInfoW.argtypes = [w.HMONITOR, ctypes.c_void_p]
        u.EnumDisplayDevicesW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.c_void_p, w.DWORD]
        u.GetCursorPos.argtypes = [ctypes.POINTER(w.POINT)]
        u.GetAsyncKeyState.argtypes = [ctypes.c_int]
        u.GetAsyncKeyState.restype = ctypes.c_short
        self.point = w.POINT()
        self.rect, self.rect_at = None, 0.0

    def find(self):
        c, u, found = self.c, self.u, []
        wanted = "LEN%04X" % R45W_PRODUCT        # the monitor's id reads MONITOR\LEN67B1\{...}

        def each(hmon, hdc, clip, data):
            mi = self.MonitorInfo()
            mi.cbSize = c.sizeof(mi)
            if u.GetMonitorInfoW(hmon, c.byref(mi)):
                dd, i = self.DisplayDevice(), 0
                dd.cb = c.sizeof(dd)
                while u.EnumDisplayDevicesW(mi.szDevice, i, c.byref(dd), 0):
                    if wanted in dd.DeviceID.upper():
                        r = mi.rcMonitor
                        found.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
                        break
                    i += 1
            return True

        u.EnumDisplayMonitors(None, None, self.Each(each), 0)
        return found[0] if found else None

    def read(self):
        if time.time() - self.rect_at > RECT_AGAIN:
            self.rect, self.rect_at = self.find(), time.time()
        if not self.u.GetCursorPos(self.c.byref(self.point)):
            return None
        held = any(self.u.GetAsyncKeyState(vk) & 0x8000 for vk in (0x01, 0x02, 0x04))
        return self.point.x, self.point.y, held, self.rect


class MacPointer:
    def __init__(self):
        import ctypes as c

        class Point(c.Structure):
            _fields_ = [("x", c.c_double), ("y", c.c_double)]

        class Size(c.Structure):
            _fields_ = [("w", c.c_double), ("h", c.c_double)]

        class Rect(c.Structure):
            _fields_ = [("origin", Point), ("size", Size)]

        g = self.g = c.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        g.CGEventCreate.restype, g.CGEventCreate.argtypes = c.c_void_p, [c.c_void_p]
        g.CGEventGetLocation.restype, g.CGEventGetLocation.argtypes = Point, [c.c_void_p]
        g.CFRelease.argtypes = [c.c_void_p]
        g.CGGetActiveDisplayList.argtypes = [c.c_uint32, c.POINTER(c.c_uint32), c.POINTER(c.c_uint32)]
        g.CGDisplayBounds.restype, g.CGDisplayBounds.argtypes = Rect, [c.c_uint32]
        for f in ("CGDisplayVendorNumber", "CGDisplayModelNumber", "CGDisplayIsBuiltin"):
            getattr(g, f).restype, getattr(g, f).argtypes = c.c_uint32, [c.c_uint32]
        g.CGEventSourceButtonState.restype = c.c_bool
        g.CGEventSourceButtonState.argtypes = [c.c_int32, c.c_uint32]
        self.c = c
        self.rect, self.rect_at = None, 0.0

    def find(self):
        g, c = self.g, self.c
        ids, n = (c.c_uint32 * 16)(), c.c_uint32()
        if g.CGGetActiveDisplayList(16, ids, c.byref(n)):
            return None
        shown = [d for d in ids[:n.value] if g.CGDisplayVendorNumber(d) == R45W_VENDOR and not g.CGDisplayIsBuiltin(d)]
        exact = [d for d in shown if g.CGDisplayModelNumber(d) == R45W_PRODUCT]
        for d in exact or shown:
            b = g.CGDisplayBounds(d)
            return b.origin.x, b.origin.y, b.size.w, b.size.h
        return None

    def read(self):
        if time.time() - self.rect_at > RECT_AGAIN:
            self.rect, self.rect_at = self.find(), time.time()
        ev = self.g.CGEventCreate(None)
        if not ev:
            return None
        p = self.g.CGEventGetLocation(ev)
        self.g.CFRelease(ev)
        held = any(self.g.CGEventSourceButtonState(0, b) for b in (0, 1, 2))
        return p.x, p.y, held, self.rect


class GnomePointer:
    """Wayland lets no program read the pointer; a small GNOME Shell extension
    (agent/gnome-extension) answers for it over D-Bus."""

    def __init__(self):
        import glob
        from jeepney import DBusAddress
        from jeepney.io.blocking import open_dbus_connection
        self.connector = None
        for path in glob.glob("/sys/class/drm/card*-*/edid"):
            with open(path, "rb") as f:
                e = f.read(12)
            if len(e) == 12 and (e[8] << 8 | e[9]) == R45W_VENDOR and (e[10] | e[11] << 8) == R45W_PRODUCT:
                self.connector = path.split("/")[-2].split("-", 1)[1]      # card1-DP-4 -> DP-4
        self.conn = open_dbus_connection(bus="SESSION")
        self.addr = DBusAddress("/org/r45w/Pointer", bus_name="org.r45w.Pointer", interface="org.r45w.Pointer")

    def read(self):
        from jeepney import new_method_call
        from jeepney.wrappers import unwrap_msg
        reply = self.conn.send_and_get_reply(new_method_call(self.addr, "Get", "s", (self.connector or "",)), timeout=0.5)
        x, y, mods, mx, my, mw, mh = unwrap_msg(reply)
        held = bool(mods & 0x700)                          # Clutter's BUTTON1-3 masks
        return x, y, held, (mx, my, mw, mh) if mw > 0 else None


def make_pointer():
    if sys.platform == "win32":
        return WindowsPointer()
    if sys.platform == "darwin":
        return MacPointer()
    return GnomePointer()


class HotZone:
    """The last few pixels of this machine's screen at the seam, in the middle
    third of its height. Held there for `hold` seconds, with no button down,
    it fires once; it fires again only after the pointer leaves and comes back,
    so a pointer left parked there does not send the devices back on return."""

    def __init__(self, hold):
        self.hold, self.pointer = hold, None
        self.armed, self.since, self.failing, self.tried = False, None, None, 0.0

    def read(self):
        if self.pointer is None:
            if time.time() - self.tried < 30:
                return None
            self.tried = time.time()
            try:
                self.pointer = make_pointer()
            except Exception as e:
                self.fail(f"cannot read the pointer ({e})")
                return None
        try:
            p = self.pointer.read()
        except Exception as e:
            self.fail(f"cannot read the pointer ({e})")
            self.pointer = None                # start afresh: the session may have restarted
            return None
        if self.failing:
            log("hot zone: reading the pointer again")
            self.failing = None
        return p

    def fail(self, why):
        if why != self.failing:
            log("hot zone:", why)
        self.failing = why

    def tick(self, side, mouse_here):
        if not side or not mouse_here:
            self.armed, self.since = False, None
            return False
        p = self.read()
        if not p:
            self.since = None
            return False
        x, y, held, r = p
        if not (r and self.inside(x, y, side, r)):
            self.armed, self.since = True, None
            return False
        if not self.armed or held:
            self.since = None
            return False
        if self.since is None:
            self.since = time.time()
        if time.time() - self.since < self.hold:
            return False
        self.armed, self.since = False, None
        return True

    @staticmethod
    def inside(x, y, side, r):
        left, top, w, h = r
        if not top + h / 3 <= y < top + 2 * h / 3:
            return False
        if side == "left":
            return left + w - EDGE <= x <= left + w
        return left <= x < left + EDGE


# ----------------------------------------------------------------- devices --

class Device:
    def __init__(self, link, index):
        self.link, self.index = link, index
        self.features, self.kind, self.name, self.channel = {}, None, None, None
        self.sent = False
        self.diverted_at = 0.0

    def __repr__(self):
        return self.name or f"device {self.index}"


class Agent:
    def __init__(self, board=None, me=None, hold=0):
        self.board, self.me = board, me
        self.zone = HotZone(hold) if hold > 0 else None
        self.side, self.last_zone = "", 0.0
        self.links, self.devices = [], {}     # devices: (link key, index) -> Device
        self.order, self.pressed, self.board_ok = None, False, None
        self.last_scan = self.last_look = self.last_beat = 0.0
        self.unsent = []                       # messages read while waiting for a reply
        # Devices fall asleep when left alone and stop answering until touched.
        # One asleep here when an order came is sent on once it wakes: kind -> channel.
        self.owed = {}
        self.asleep = set()                   # kinds that stopped answering here without being sent

    # --- HID++ ---

    def request(self, dev, feature_index, function, params=b"", reply=True, timeout=1.5):
        fn = (function << 4) | SW_ID
        params = bytes(params)
        if dev.index != DIRECT and len(params) <= 3 and dev.link.short:
            msg = bytes([SHORT, dev.index, feature_index, fn]) + params.ljust(3, b"\0")
        else:
            msg = bytes([LONG, dev.index, feature_index, fn]) + params.ljust(16, b"\0")
        dev.link.write(msg)
        if not reply:
            return None
        end = time.time() + timeout
        while time.time() < end:
            r = dev.link.read()
            if not r:
                time.sleep(0.003)
                continue
            if len(r) < 7 or r[1] != dev.index:
                self.unsent.append((dev.link, r))
                continue
            if r[2] == 0x8F and r[3] == feature_index and r[4] == fn:
                raise HidppError(f"error 0x{r[5]:02X}")
            if r[2] == 0xFF and r[3] == feature_index and r[4] == fn:
                raise HidppError(f"error 0x{r[5]:02X}")
            if r[2] == feature_index and r[3] == fn:
                return r[4:]
            self.unsent.append((dev.link, r))
        raise HidppError("no reply")

    def feature(self, dev, feature_id):
        if feature_id not in dev.features:
            r = self.request(dev, 0x00, 0, struct.pack("!H", feature_id))
            dev.features[feature_id] = r[0] or None
        return dev.features[feature_id]

    def identify(self, dev):
        idx = self.feature(dev, NAME)
        if idx:
            n = self.request(dev, idx, 0)[0]
            name = b""
            while len(name) < n:
                name += self.request(dev, idx, 1, bytes([len(name)]))[: n - len(name)]
            dev.name = name.decode(errors="replace")
            kind = self.request(dev, idx, 2)[0]
            dev.kind = "keyboard" if kind in (0, 2) else "mouse" if kind in (3, 4, 5) else None
        ch = self.feature(dev, CHANGE_HOST)
        if ch:
            dev.channel = self.request(dev, ch, 0)[1] + 1

    def divert(self, dev, on=True):
        try:
            idx = self.feature(dev, REPROG)
            if not idx:
                return
            self.request(dev, idx, 3, struct.pack("!HBH", CALCULATOR, DIVERT if on else 0x02, 0))
            dev.diverted_at = time.time()
        except (HidppError, OSError) as e:       # it may leave at any moment
            log(f"{dev}: cannot divert Calculator ({e})")

    def send_to(self, dev, channel):
        ch = self.feature(dev, CHANGE_HOST)
        if ch:
            self.request(dev, ch, 1, bytes([channel - 1]), reply=False)
            dev.sent = True
            log(f"{dev}: sent to channel {channel}")

    # --- presence ---

    def drop_link(self, link):
        link.close()
        self.links = [l for l in self.links if l is not link]
        for k in [k for k, d in self.devices.items() if d.link is link]:
            dev = self.devices.pop(k)
            if dev.kind and not dev.sent:        # over Bluetooth, falling asleep looks like this
                self.asleep.add(dev.kind)

    def scan(self):
        if time.time() - self.last_look > LOOK_AGAIN or not self.links or self.owed:
            self.links += find_links({l.key for l in self.links})
            self.last_look = time.time()
        for link in list(self.links):
            for i in link.indices:
                key = (link.key, i)
                dev = self.devices.get(key) or Device(link, i)
                try:
                    self.request(dev, 0x00, 1, b"\0\0\x5A", timeout=0.5)
                except HidppError:
                    if key in self.devices:
                        gone = self.devices.pop(key)
                        log(f"{gone}: left")
                        if gone.kind and not gone.sent:
                            self.asleep.add(gone.kind)
                    if link.indices == [DIRECT]:      # a Bluetooth device that left: open it afresh later
                        self.drop_link(link)
                    continue
                except OSError:
                    log(f"{link.label}: gone")
                    self.drop_link(link)
                    break
                if key not in self.devices:
                    try:
                        self.identify(dev)
                    except (HidppError, OSError) as e:
                        log(f"device {i} on {link.label}: cannot identify ({e})")
                        continue
                    self.devices[key] = dev
                    self.asleep.discard(dev.kind)
                    log(f"{dev}: here, on channel {dev.channel}")
                    want = self.owed.pop(dev.kind, None)
                    if want and dev.channel != want:
                        try:
                            self.send_to(dev, want)
                        except (HidppError, OSError) as e:
                            log(f"{dev}: cannot send ({e})")
                        continue                 # on its way out: nothing more to set up
                if dev.kind == "keyboard" and self.board and time.time() - dev.diverted_at > REDIVERT:
                    self.divert(dev)
        self.last_scan = time.time()

    def held(self, kind):
        return [d for d in self.devices.values() if d.kind == kind]

    # --- keys ---

    def handle_events(self):
        events, self.unsent = self.unsent, []
        for link in self.links:
            try:
                for _ in range(32):
                    r = link.read()
                    if not r:
                        break
                    events.append((link, r))
            except OSError:
                continue
        for link, r in events:
            dev = self.devices.get((link.key, r[1]))
            if not dev or len(r) < 12 or r[3] != 0x00 or r[2] != dev.features.get(REPROG):
                continue
            cids = struct.unpack("!4H", r[4:12])
            down = CALCULATOR in cids
            if down and not self.pressed:
                self.toggle()
            self.pressed = down

    # --- board ---

    def call(self, path, timeout=2):
        req = urllib.request.Request(self.board.rstrip("/") + path, data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def toggle(self):
        try:
            r = self.call("/api/easyswitch/toggle")
            log(f"toggle: to channel {r.get('want')}")
        except urllib.error.HTTPError as e:
            log("toggle refused:", json.load(e).get("error", e.code))
        except (OSError, ValueError) as e:
            log("board not answering:", e)

    def beat(self):
        kb, mouse = self.held("keyboard"), self.held("mouse")
        query = f"?me={self.me}&keyboard={kb[0].channel if kb else 0}&mouse={mouse[0].channel if mouse else 0}"
        try:
            r = self.call("/api/easyswitch/beat" + query)
        except (OSError, ValueError) as e:
            if self.board_ok is not False:       # say it once, not every second
                log("board not answering:", e)
            self.board_ok = False
            return
        finally:
            self.last_beat = time.time()
        if self.board_ok is False:
            log("board answering again")
        self.board_ok = True
        # The board knows where each one was last reported. Somewhere else: not ours to send.
        # Unknown to it (-1, e.g. after it restarted): this agent's own memory decides.
        for kind in ("keyboard", "mouse"):
            if r.get(kind) not in (None, -1, self.me):
                self.owed.pop(kind, None)
                self.asleep.discard(kind)
        self.side = r.get("side") or ""
        order, want = r.get("order"), r.get("want")
        if self.order is None or order == self.order:
            self.order = order               # the first one only tells where we are
            return
        self.order = order
        self.owed = {}
        if not want or want < 1 or r.get("age", 0) > STALE:
            return
        here = {dev.kind for dev in self.devices.values()}
        for kind in ("keyboard", "mouse"):
            ours = r.get(kind) == self.me or (r.get(kind) in (None, -1) and kind in self.asleep)
            if kind not in here and ours and want != self.me:
                self.owed[kind] = want
                log(f"{kind} asleep here: it goes to channel {want} once it wakes")
        for dev in list(self.devices.values()):
            if dev.kind and dev.channel != want:
                try:
                    self.send_to(dev, want)
                except (HidppError, OSError) as e:
                    log(f"{dev}: cannot send ({e})")

    def run(self):
        atexit.register(self.restore)
        # Service managers stop it with SIGTERM, which skips atexit unless handled.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        log(f"agent for channel {self.me}, board {self.board}"
            + (f", hot zone {self.zone.hold:g} s" if self.zone else ", no hot zone"))
        while True:
            now = time.time()
            if now - self.last_scan > SCAN:
                self.scan()
            if now - self.last_beat > BEAT:
                self.beat()
            self.handle_events()
            if self.zone and now - self.last_zone > 0.1:
                self.last_zone = now
                if self.zone.tick(self.side, bool(self.held("mouse"))):
                    log("hot zone held")
                    self.toggle()
            time.sleep(0.02)

    def restore(self):
        """On a clean stop, give the Calculator key back."""
        for dev in self.held("keyboard"):
            try:
                self.divert(dev, on=False)
            except (HidppError, OSError):
                pass


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("command", choices=["run", "status", "toggle", "pointer"])
    p.add_argument("--board", default=os.environ.get("R45W_BOARD", "http://r45w.local"))
    me, hold = os.environ.get("R45W_ME"), os.environ.get("R45W_HOLD")
    p.add_argument("--hold", type=float, default=float(hold) if hold else 2.5,
                   help="seconds the pointer must stay at the middle of the seam to switch; 0 turns the hot zone off (or R45W_HOLD)")
    p.add_argument("--me", type=int, choices=[1, 2, 3], default=int(me) if me else None,
                   help="this machine's Easy-Switch channel (or R45W_ME)")
    a = p.parse_args()
    if a.command == "status":
        agent = Agent()
        agent.scan()
        if not agent.devices:
            print("No Logitech device with Easy-Switch is connected to this machine.")
        for d in agent.devices.values():
            print(f"{d.name}: {d.kind or 'other'}, on channel {d.channel}, via {d.link.label}")
    elif a.command == "pointer":              # what the hot zone sees, for five seconds
        pointer = make_pointer()
        for _ in range(10):
            x, y, held, r = pointer.read()
            print(f"pointer {x:g},{y:g}" + (" button down" if held else "")
                  + (f"  R45w at {r[0]:g},{r[1]:g} size {r[2]:g}x{r[3]:g}" if r else "  R45w not found"))
            time.sleep(0.5)
    elif a.command == "toggle":
        Agent(a.board).toggle()
    else:
        if not a.me:
            p.error("run needs --me: this machine's Easy-Switch channel, 1-3")
        try:
            Agent(a.board, a.me, a.hold).run()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
