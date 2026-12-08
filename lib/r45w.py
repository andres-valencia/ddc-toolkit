#!/usr/bin/env python3
"""
r45w - core library for controlling the Lenovo Legion R45w-30 over DDC/CI.

This module knows nothing about HTTP or user interfaces: it exposes the monitor
as a table of controls, plus read() and write(). Both the CLI (bin/r45w) and the
web service (service/ddc-web.py) are built on it.

Everything here was measured against a real monitor. See REGISTERS.md.

HOW VALUES ARE ENCODED
----------------------
The monitor uses three different encodings, and mixing them up produces very
convincing false negatives:

  byte   value goes in the low byte      (brightness, contrast, source...)
  high   value goes in the HIGH byte     (gamma: 0x7800 means 2.2)
  word   value spans both bytes          (0x60 = <right><left>)

ddcutil DISCARDS the high byte when formatting non-continuous features, so every
read here uses -v and parses sh=/sl= from the raw dump.

THE INDEX + VALUE MECHANISM
---------------------------
Several features (KVM, overclock, True Split...) have no register of their own:
you write an index to 0xF8, then read or write its value in 0xF7. 0xF8 cannot be
read back, so its writes need --noverify, and the latch must settle before
reading 0xF7 - otherwise you read the PREVIOUS index's value.

WARNING: never write 0xF6, it locks the monitor. Recover with `setvcp 0xF6 x00`.
"""

import http.client
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request

DISPLAY = os.environ.get("DDC_DISPLAY", "1")
LOCK = os.environ.get(
    "DDC_LOCK", f"{os.environ.get('XDG_RUNTIME_DIR', '/tmp')}/r45w.lock")

CONFIG = os.environ.get("R45W_CONFIG") or os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "r45w", "aliases.json")

# The monitor's own input names. These are the generic, always-correct labels;
# anything specific to one setup belongs in the alias file, never here.
PORTS = {0x0F: "DisplayPort", 0x31: "USB-C", 0x11: "HDMI-1", 0x12: "HDMI-2"}


# The KVM's upstream USB ports, keyed the way 0xED reports them.
UPSTREAMS = {0x10: "USB-B", 0x00: "USB-C"}
_UPSTREAM_KEYS = {"usb-b": 0x10, "usb-c": 0x00}


def _read_config():
    try:
        with open(CONFIG) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_config(data):
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    tmp = CONFIG + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, CONFIG)          # atomic: never leaves half a file behind


def _code_key(k):
    try:
        return int(k, 0)
    except (ValueError, TypeError):
        return None


def load_aliases():
    """User-defined names for the inputs, e.g. {0x31: "MacBook"}.

    The file also holds other settings, so keys that are not input codes are
    skipped rather than treated as an error."""
    return {c: str(v) for k, v in _read_config().items()
            if (c := _code_key(k)) is not None}


def save_aliases(aliases):
    data = {k: v for k, v in _read_config().items() if _code_key(k) is None}
    data.update({f"0x{k:02x}": v for k, v in sorted(aliases.items())})
    _write_config(data)


def load_kvm_owners():
    """Which input sits on each upstream USB port, e.g. {0x10: 0x0F}.

    The monitor's own bindings (indices 0x0107/0x0207) are a setting and do not
    say where the USB cable goes, so this is declared once by the user
    (r45w alias usb-b <input>), like input names."""
    raw = _read_config().get("kvm")
    owners = {}
    for name, code in (raw.items() if isinstance(raw, dict) else ()):
        up, c = _UPSTREAM_KEYS.get(str(name).lower()), _code_key(str(code))
        if up is not None and c in PORTS:
            owners[up] = c
    return owners


def save_kvm_owners(owners):
    data = _read_config()
    names = {v: k for k, v in _UPSTREAM_KEYS.items()}
    data["kvm"] = {names[up]: f"0x{c:02x}" for up, c in sorted(owners.items())}
    if not data["kvm"]:
        del data["kvm"]
    _write_config(data)


def upstream_label(up, aliases=None, owners=None):
    """'USB-B upstream', or 'Silvestre (USB-B)' once its owner is declared."""
    owners = load_kvm_owners() if owners is None else owners
    port = UPSTREAMS.get(up)
    if port is None:
        return f"0x{up:04x}"
    if up in owners:
        aliases = load_aliases() if aliases is None else aliases
        code = owners[up]
        return f"{aliases.get(code) or PORTS[code]} ({port})"
    return f"{port} upstream"


def port_label(code, aliases=None):
    """'USB-C' on its own, or 'MacBook (USB-C)' when an alias is set."""
    aliases = load_aliases() if aliases is None else aliases
    port = PORTS.get(code, f"0x{code:02x}")
    alias = aliases.get(code)
    return f"{alias} ({port})" if alias else port


def _input_options(aliases=None):
    aliases = load_aliases() if aliases is None else aliases
    return [{"txt": aliases.get(h) or PORTS[h],
             "sub": PORTS[h] if aliases.get(h) else None, "val": h}
            for h in (0x0F, 0x31, 0x11, 0x12)]


# ---------------------------------------------------------------- controls --
#
# read:   "<VCP>:<field>"  field = sl | sh | val   ·  "kvm:<index>"  ·  None
# write:  "<VCP>:<enc>"    enc   = byte | high | word ·  "kvm:<index>" · None
#         "window:<field>" one half of 0x60  ·  "layout:word" 0xF5, or 0xA5 for PIP
#         "inset:<what>"   0x95-0x98, see _place_inset
# slow:   the write recomposes the picture; wait for the state to settle
#
PIP = 0x0100     # written to 0xA5, not to 0xF5
PANEL_W, PANEL_H = 5120, 1440
SPOT = 101       # an inset position is down * SPOT + across, each 0-100
# What is sold as 21:9 is really 64:27: 2560x1080, and half of it 1280x540.
SHAPES = [(32, 9), (64, 27), (16, 9), (4, 3), (1, 1)]
WIDTHS = [1280, 1600, 1920, 2560]


def _inset_size(shape, width):
    a, b = divmod(shape, 100)
    w = min(width, PANEL_H * a // b)
    return [w, max(360, w * b // a)]



CONTROLS = [
    # --- layout ---
    {"key": "mode", "name": "Layout", "group": "layout",
     "type": "enum", "read": "derived:layout", "write": "layout:word", "slow": True,
     "help": "Screen layout, in 0xF5. PIP is the exception: it is entered through "
             "0xA5. The left window fills the panel and the right one is the inset.",
     "options": [
         {"txt": "Full screen", "sub": "single source", "val": 0x0000, "state": "full"},
         {"txt": "PBP 50/50", "sub": "equal halves", "val": 0x0101, "state": "pbp-1"},
         {"txt": "PBP 2/3 + 1/3", "sub": "wider left", "val": 0x0401, "state": "pbp-4"},
         {"txt": "PIP", "sub": "small inset", "val": PIP, "state": "pip"},
     ]},
    {"key": "left", "name": "Left window", "group": "layout",
     "type": "enum", "read": "0x60:sl", "write": "window:sl", "slow": True,
     "help": "Source shown in the left (primary) window. In full screen, the "
             "only window.",
     "options": _input_options},
    {"key": "right", "name": "Right window", "group": "layout",
     "type": "enum", "read": "0x60:sh", "write": "window:sh", "slow": True,
     "help": "Source shown in the right (secondary) window. Only meaningful in PBP.",
     "options": _input_options},
    {"key": "swap", "name": "Swap windows", "group": "layout",
     "type": "action", "read": "0xF4:sl", "write": "0xF2:byte", "value": 0x01,
     "slow": True, "active_if": 1,
     "labels": {0: "not swapped", 1: "swapped"},
     "help": "Swaps the two windows. Audio follows them. The monitor ignores "
             "this when both windows show the same source."},
    {"key": "inset", "name": "PIP position", "group": "layout",
     "type": "enum", "read": "derived:inset", "write": "inset:spot", "slow": True,
     "help": "Where the PIP inset sits. Only in PIP. By name, or as two numbers, "
             "e.g. 30,80: how far across and down, 0-100, with 100 touching the edge.",
     "valid": range(SPOT * SPOT),
     "options": [
         {"txt": "Top left", "val": 0}, {"txt": "Top center", "val": 50},
         {"txt": "Top right", "val": 100},
         {"txt": "Bottom left", "val": 100 * SPOT},
         {"txt": "Bottom center", "val": 100 * SPOT + 50},
         {"txt": "Bottom right", "val": 100 * SPOT + 100},
     ]},
    {"key": "inset_shape", "name": "Shape", "group": "pip",
     "type": "enum", "read": "derived:inset_shape", "write": "inset:shape", "slow": True,
     "help": "Aspect ratio of the PIP inset. Only in PIP.",
     "options": [{"txt": "21:9" if a == 64 else f"{a}:{b}", "val": a * 100 + b,
                  "sizes": {w: _inset_size(a * 100 + b, w) for w in WIDTHS}}
                 for a, b in SHAPES]},
    {"key": "inset_size", "name": "Size", "group": "pip",
     "type": "enum", "read": "derived:inset_size", "write": "inset:size", "slow": True,
     "help": "Width of the PIP inset in pixels of the panel; the height follows from "
             "its shape. 1280 is the monitor's minimum. Only in PIP.",
     "options": [{"txt": str(w), "val": w} for w in WIDTHS]},
    {"key": "power", "name": "Screen", "group": "power",
     "type": "enum", "read": "0xD6:sl", "write": "0xD6:byte", "slow": True,
     "help": "The monitor keeps answering DDC/CI while off, so it can be turned "
             "back on by command without touching the physical button.",
     "options": [
         {"txt": "On", "val": 0x01},
         {"txt": "Standby", "sub": "USB-C keeps charging", "val": 0x04},
         {"txt": "Off", "sub": "stops charging", "val": 0x05},
     ]},

    # --- kvm ---
    {"key": "kvm_switch", "name": "Switch peripherals", "group": "kvm",
     "type": "action", "read": "0xED:val", "write": "kvm:0x08", "value": 0x01,
     "slow": True, "active_if": 0x00,
     "labels": {0x00: "on the USB-C upstream", 0x10: "on the USB-B upstream"},
     "help": "Moves keyboard, mouse and webcam between the two upstream USB "
             "ports. Only two video inputs are bound to the KVM."},
    {"key": "kvm", "name": "KVM", "group": "kvm",
     "type": "enum", "read": "kvm:0x07", "write": "kvm:0x07", "slow": True,
     "help": "Enable or disable the KVM. Note: even when disabled, in full "
             "screen the peripherals still follow the video input.",
     "options": [{"txt": "Enabled", "val": 1}, {"txt": "Disabled", "val": 0}]},

    # --- image ---
    {"key": "brightness", "name": "Brightness", "group": "image",
     "type": "range", "read": "0x10:val", "write": "0x10:byte", "max": 100},
    {"key": "contrast", "name": "Contrast", "group": "image",
     "type": "range", "read": "0x12:val", "write": "0x12:byte", "max": 100},
    {"key": "volume", "name": "Volume", "group": "sound",
     "type": "range", "read": "0x62:val", "write": "0x62:byte", "max": 100,
     "help": "Works even though the monitor does NOT declare it in its "
             "capabilities string."},
    {"key": "picture_mode", "name": "Picture mode", "group": "image",
     "type": "enum", "read": "0xF9:val", "write": "0xF9:byte",
     "help": "The monitor's own presets. Names read from its OSD.",
     "options": [
         {"txt": "Standard", "val": 0x0A}, {"txt": "FPS 1", "val": 0x01},
         {"txt": "FPS 2", "val": 0x02}, {"txt": "Racing", "val": 0x03},
         {"txt": "RTS", "val": 0x04}, {"txt": "Game 1", "val": 0x05},
         {"txt": "Game 2", "val": 0x06},
     ]},
    {"key": "sharpness", "name": "Sharpness", "group": "image",
     "type": "range", "read": "0x87:val", "write": "0x87:byte", "max": 4},

    # --- color ---
    {"key": "color_preset", "name": "Color preset", "group": "color",
     "type": "enum", "read": "0x14:val", "write": "0x14:byte",
     "options": [
         {"txt": "sRGB", "val": 0x01}, {"txt": "6500 K", "val": 0x05},
         {"txt": "7500 K", "val": 0x06}, {"txt": "9300 K", "val": 0x08},
         {"txt": "User 1", "val": 0x0B},
     ]},
    {"key": "gamma", "name": "Gamma", "group": "color",
     "type": "enum", "read": "0x72:sh", "write": "0x72:high",
     "help": "WARNING: the value lives in the HIGH byte. Writing 0x78 does "
             "nothing; it has to be 0x7800.",
     "options": [
         {"txt": "1.8", "val": 0x50}, {"txt": "2.0", "val": 0x64},
         {"txt": "2.2", "sub": "native", "val": 0x78},
         {"txt": "2.4", "val": 0x8C}, {"txt": "2.6", "val": 0xA0},
     ]},
    {"key": "red", "name": "Red gain", "group": "color",
     "type": "range", "read": "0x16:val", "write": "0x16:byte", "max": 100,
     "help": "Touching any gain switches the color preset to 'User 1'."},
    {"key": "green", "name": "Green gain", "group": "color",
     "type": "range", "read": "0x18:val", "write": "0x18:byte", "max": 100},
    {"key": "blue", "name": "Blue gain", "group": "color",
     "type": "range", "read": "0x1A:val", "write": "0x1A:byte", "max": 100},

    # --- advanced ---
    {"key": "overdrive", "name": "Over Drive", "group": "advanced",
     "type": "enum", "read": "0xE0:val", "write": "0xE0:byte",
     "help": "Panel response time. Its effect is ONLY visible in motion, never "
             "on a still image.",
     "options": [
         {"txt": "Off", "val": 0x00}, {"txt": "Level 3", "val": 0x03},
         {"txt": "Level 4", "val": 0x04}, {"txt": "Level 5", "val": 0x05},
         {"txt": "Level 6", "val": 0x06},
     ]},
    {"key": "hdr", "name": "HDR", "group": "advanced",
     "type": "enum", "read": "0xEF:val", "write": "0xEF:byte",
     "options": [
         {"txt": "Off", "val": 0x00}, {"txt": "Mode 1", "val": 0x01},
         {"txt": "Mode 6", "val": 0x06}, {"txt": "Mode 7", "val": 0x07},
         {"txt": "Mode 8", "val": 0x08}, {"txt": "Mode 9", "val": 0x09},
     ]},
    {"key": "scaling", "name": "Scaling", "group": "advanced",
     "type": "enum", "read": "0x86:val", "write": "0x86:byte",
     "options": [
         {"txt": "Aspect ratio", "sub": "no distortion", "val": 0x02},
         {"txt": "Fill vertically", "sub": "distorts", "val": 0x05},
     ]},
    {"key": "usb_charging", "name": "USB charging", "group": "advanced",
     "type": "enum", "read": "0xEC:val", "write": "0xEC:byte",
     "options": [{"txt": "Enabled", "val": 0x01}, {"txt": "Disabled", "val": 0x00}]},

    # --- read only ---
    {"key": "refresh", "name": "Refresh rate", "group": "info",
     "type": "info", "read": "0xAE:val", "write": None,
     "help": "Timing of the SECONDARY window. A 60 Hz source there drags the "
             "whole panel down to 60 Hz, including the other window."},
    {"key": "peripherals", "name": "Peripherals on", "group": "info",
     "type": "info", "read": "0xED:val", "write": None,
     "help": "KVM state. Writing this register does NOT switch anything and "
             "leaves the monitor out of sync - use kvm_switch instead.",
     "labels": {0x00: "USB-C upstream", 0x10: "USB-B upstream"}},
    {"key": "charge_power", "name": "Charging power", "group": "info",
     "type": "info", "read": "kvm:0x04", "write": None, "unit": "W"},
    {"key": "overclock", "name": "Overclock", "group": "info",
     "type": "info", "read": "kvm:0x1A", "write": None,
     "help": "Read only: the monitor ignores writes to this index.",
     "labels": {0: "Disabled", 1: "Enabled"}},
    {"key": "true_split", "name": "True Split", "group": "info",
     "type": "info", "read": "kvm:0x15", "write": None,
     "help": "Read only: the monitor ignores writes to this index.",
     "labels": {0: "Disabled", 1: "Enabled"}},
    {"key": "usb_mode", "name": "USB mode", "group": "info",
     "type": "info", "read": "kvm:0x0D", "write": None,
     "labels": {1: "USB 2.0", 2: "USB 3.2"}},
    {"key": "firmware", "name": "Firmware", "group": "info",
     "type": "info", "read": "0xC9:val", "write": None, "hex": True},
]
BY_KEY = {c["key"]: c for c in CONTROLS}

# (key, title, control whose value stands for the group when collapsed)
GROUPS = [
    ("layout",   "Layout",      None),
    ("kvm",      "Peripherals", "kvm_switch"),
    ("sound",    "Sound",       "volume"),
    ("image",    "Picture",     "picture_mode"),
    ("pip",      "PIP inset",   None),
    ("power",    "Power",       "power"),
    ("color",    "Colour",      "color_preset"),
    ("advanced", "Advanced",    None),
    ("info",     "Monitor",     None),
]

# Registers read in a single call. kvm: ones are separate: each needs its index
# latched first.
BULK = sorted({c["read"].split(":")[0] for c in CONTROLS
               if c["read"] and not c["read"].startswith(("kvm:", "derived:"))}
              | {"0xF4", "0xF5", "0x60"})

LAYOUTS = {"full": "full screen", "pip": "PIP",
           "pbp-1": "PBP 50/50", "pbp-4": "PBP 2/3 + 1/3"}

_RAW = re.compile(r"opcode=0x(\w+).*?sh=0x(\w+), sl=0x(\w+), max_val=(\d+)")


class MonitorError(Exception):
    pass


def options_of(c, aliases=None):
    """Options may be a callable, so input lists pick up alias changes."""
    opts = c.get("options")
    return opts(aliases) if callable(opts) else (opts or [])


# After a layout change the video driver re-reads the monitor's EDID over the same
# wires. Ask the monitor anything meanwhile and the driver can fail, fall back to
# a generic EDID and leave the desktop at 1920x1080. So: hold the lock, in silence.
QUIET = 4


def _ddcutil(args, timeout=60, extra=(), quiet=0):
    cmd = ["ddcutil", "--syslog", "NEVER", *extra, "-d", DISPLAY, *args]
    if quiet:
        cmd = ["sh", "-c", f'"$@"; rc=$?; sleep {quiet}; exit $rc', "sh"] + cmd
    try:
        return subprocess.run(["flock", LOCK] + cmd, capture_output=True,
                              text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None


# ------------------------------------------------------------------- board --
#
# board/ holds firmware for a small wifi board wired to a spare HDMI input. The
# monitor builds its answers in one place for all its inputs, so two devices
# asking at once get each other's, or garbage. With a board declared
# (r45w board <address>), everything here goes through it instead of ddcutil.

def board():
    return os.environ.get("R45W_BOARD") or _read_config().get("board")


def save_board(address):
    data = _read_config()
    data.pop("board", None)
    if address:
        data["board"] = address
    _write_config(data)


_found = {}          # name -> address, for as long as it answers


def _locate(name):
    """The address behind a .local name, asking for the answer to come straight
    back. The system's resolver waits for one sent to the whole network, which
    plenty of routers stop delivering after a few minutes."""
    if not name.endswith(".local"):
        return name
    if name not in _found:
        query = (b"\0\0\0\0\0\1\0\0\0\0\0\0"
                 + b"".join(bytes([len(p)]) + p.encode() for p in name.split("."))
                 + b"\0\0\1\x80\1")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(1)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            for _ in range(2):
                s.sendto(query, ("224.0.0.251", 5353))
                try:
                    reply = s.recv(1500)
                except socket.timeout:
                    continue
                # an A record: type, class, 4 bytes of TTL, length 4, address
                m = re.search(rb"\x00\x01[\x00\x80]\x01.{4}\x00\x04(.{4})", reply, re.S)
                if m:
                    _found[name] = socket.inet_ntoa(m.group(1))
                    break
            else:
                raise OSError("not found on this network")
    return _found[name]


def _ask_board(path, method="GET"):
    for last in (False, False, True):
        try:
            req = urllib.request.Request(f"http://{_locate(board())}{path}", method=method)
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.load(r)
        except (OSError, ValueError, http.client.HTTPException) as e:
            _found.clear()           # it may have a new address
            if last or isinstance(e, urllib.error.HTTPError):
                raise MonitorError(f"the board at {board()} is not answering ({e})")
            time.sleep(0.5)


def _read_board(aliases, fresh=True):
    """The board answers from memory. `fresh` asks it to look at the monitor again
    and waits for that; changes being applied go first and do not count as delay."""
    start = idle = time.time()
    s = _ask_board("/api/state" + ("?fresh=1" if fresh else ""))
    while s["age"] is None or fresh and (
            s["inflight"] or s["age"] / 1000 > max(1.5, time.time() - start)):
        if s["inflight"]:
            idle = time.time()
        if time.time() - idle > 12 or time.time() - start > 90:
            raise MonitorError(s["error"] or "the board cannot read the monitor")
        time.sleep(0.3)
        s = _ask_board("/api/state")
    values = {c["key"]: c["value"] for c in s["controls"]}
    state = {c["key"]: {"value": values.get(c["key"]), "max": c.get("max"),
                        "text": text_of(c, values.get(c["key"]), aliases)}
             for c in CONTROLS if c["read"]}
    state["_layout"] = {"value": {"full": 0, "pip": 1}.get(values["mode"], 2), "text": s["layout"]}
    state["_inset"] = {"value": s["inset"], "text": ""}
    if s["inset"]:
        state["inset_size"]["text"] = "{2}x{3}".format(*s["inset"])
    return state


def _write_board(key, value):
    try:
        _ask_board(f"/api/control/{key}/{value}", "POST")
        start = time.time()
        while time.time() - start < 60:
            time.sleep(0.2)
            s = _ask_board("/api/state")
            if key not in s["inflight"]:
                return s["error"]
    except MonitorError as e:
        return str(e)
    return "the board is still applying the change"


def _parse(out):
    res = {}
    for m in _RAW.finditer(out):
        code = m.group(1).upper()
        sh, sl, mx = int(m.group(2), 16), int(m.group(3), 16), int(m.group(4))
        res[code] = {"val": sh << 8 | sl, "sh": sh, "sl": sl, "max": mx}
    return res


def _read_indexed(index, tries=3):
    """Index into 0xF8, value in 0xF7.

    Requires TWO matching reads: read too soon after latching the index and
    0xF7 returns the previous index's value, which looks like real data.
    """
    prev = None
    for _ in range(tries):
        _ddcutil(["setvcp", "0xF8", f"x{index:02x}"], extra=("--noverify",))
        time.sleep(0.4)
        r = _ddcutil(["-v", "getvcp", "0xF7"])
        if r is None:
            return None
        d = _parse(r.stdout).get("F7")
        v = d["val"] if d else None
        if v is not None and v == prev:
            return v
        prev = v
        time.sleep(0.4)
    return prev


def _read_inset():
    """[x, y, width, height] of the PIP inset, on the 5120x1440 panel."""
    r = _ddcutil(["-v", "getvcp", "0x95", "0x96", "0x97", "0x98"])
    raw = _parse(r.stdout) if r else {}
    if not all(k in raw for k in ("95", "96", "97", "98")):
        return None
    x, y, right, bottom = (raw[k]["val"] for k in ("95", "96", "97", "98"))
    return [x, y, right - x, bottom - y]


def _describe_inset(box):
    """Position, shape and size as the controls know them; None if set by hand
    to something they do not offer."""
    x, y, w, h = box
    across = round(100 * x / (PANEL_W - w)) if w < PANEL_W else 0
    down = round(100 * y / (PANEL_H - h)) if h < PANEL_H else 0
    out = {"inset": down * SPOT + across, "inset_shape": None, "inset_size": None}
    for a, b in SHAPES:
        if abs(w * b / (h * a) - 1) < 0.03:
            out["inset_shape"] = a * 100 + b
            out["inset_size"] = next((v for v in WIDTHS if abs(
                _inset_size(a * 100 + b, v)[0] - w) < 16), None)
    return out


def _place_inset(box, size, spot):
    """0x95/0x96 move the inset whole. 0x97/0x98 put its right and bottom edges
    somewhere, which is the only way to resize it. Every step has to leave a
    legal inset, so each axis grows after moving and shrinks before. One write
    per call: several in one get lost."""
    down, across = divmod(spot, SPOT)
    goal = [(PANEL_W - size[0]) * across // 100, (PANEL_H - size[1]) * down // 100]
    for _ in range(2):
        for axis, move, edge in ((0, "0x95", "0x97"), (1, "0x96", "0x98")):
            at, was, to, want = box[axis], box[axis + 2], goal[axis], size[axis]
            steps = [(move, to)] if at != to else []
            if want > was:
                steps.append((edge, to + want))
            elif want < was:
                steps.insert(0, (edge, at + want))
            for reg, v in steps:
                _ddcutil(["setvcp", reg, str(v)], extra=("--noverify",))
        box = _read_inset() or box
        if all(abs(g - b) < 16 for g, b in zip(goal + list(size), box)):
            return None
    return f"the monitor left the inset at {box[2]}x{box[3]}"


def read(indexed=True, aliases=None):
    """Current state: {key: {value, text, max}}.

    indexed=False skips the index-based reads (KVM, overclock...), which cost a
    round trip each. The web service uses that for its frequent refresh.
    """
    aliases = load_aliases() if aliases is None else aliases
    if board():
        return _read_board(aliases)
    r = _ddcutil(["-v", "getvcp"] + BULK)
    if r is None:
        raise MonitorError("monitor not responding (powered off or unplugged?)")
    raw = _parse(r.stdout)
    if "60" not in raw or "F4" not in raw:
        raise MonitorError("incomplete read from the monitor")

    mode = raw["F4"]["sh"]
    derived = {"layout": "full" if mode == 0 else "pip" if mode == 1
               else f"pbp-{raw['F5']['sh']}"}
    box = _read_inset() if mode == 1 else None
    if box:
        derived.update(_describe_inset(box))

    state = {}
    for c in CONTROLS:
        if not c["read"]:
            continue
        reg, _, field = c["read"].partition(":")
        if reg == "derived":
            val = derived.get(field)
        elif reg == "kvm":
            val = _read_indexed(int(field, 16)) if indexed else None
        else:
            d = raw.get(reg[2:].upper())
            val = d[field] if d else None
            # The right window only means something in multi-window mode.
            if c["key"] == "right" and mode == 0:
                val = None
        state[c["key"]] = {"value": val, "text": text_of(c, val, aliases),
                           "max": c.get("max")}
    state["_layout"] = {"value": mode, "text": LAYOUTS.get(derived["layout"], "?")}
    state["_inset"] = {"value": box, "text": ""}
    if box:
        state["inset_size"]["text"] = f"{box[2]}x{box[3]}"
    return state


def text_of(c, val, aliases=None):
    if val is None:
        return "-"
    raw = f"0x{val:04x}" if isinstance(val, int) else str(val)
    if c["key"] in ("kvm_switch", "peripherals"):
        label = upstream_label(val, aliases)
        return f"on {label}" if c["key"] == "kvm_switch" else label
    if "labels" in c:
        return c["labels"].get(val, raw)
    if c["type"] == "enum":
        if c["key"] in ("left", "right"):
            return port_label(val, aliases)
        for o in options_of(c, aliases):
            # `mode` is read as a derived string ("pbp-1"), not as the value
            # written to it, so its options carry both.
            if val in (o["val"], o.get("state")):
                return o["txt"]
        if c["key"] == "inset":
            return f"{val % SPOT}% across, {val // SPOT}% down"
        return raw
    if c.get("hex"):
        return raw
    if c["key"] == "refresh":
        return f"{val / 100:.0f} Hz"
    if c.get("unit"):
        return f"{val} {c['unit']}"
    return str(val)


def valid_values(c):
    if "valid" in c:
        return c["valid"]
    if c["type"] == "enum":
        return [o["val"] for o in options_of(c)]
    if c["type"] == "action":
        return [c["value"]]
    if c["type"] == "range":
        return list(range(0, c.get("max", 100) + 1))
    return []


def _enter_pip():
    """0xA5 = 0x0100. Now and then the monitor ignores it, so look, and send it
    once more before giving up."""
    for _ in range(2):
        _ddcutil(["setvcp", "0xA5", f"x{PIP:04x}"], extra=("--noverify",),
                 quiet=QUIET)
        limit = time.time() + 12
        while time.time() < limit:
            time.sleep(0.5)
            r = _ddcutil(["-v", "getvcp", "0xF4"])
            d = _parse(r.stdout).get("F4") if r else None
            if d and d["sh"] == 1:
                return None
    return "the monitor did not enter PIP"


def write(key, value, previous=None):
    """Apply a control. `value` is an int. Returns None, or an error message."""
    c = BY_KEY.get(key)
    if c is None:
        return f"unknown control: {key}"
    if not c["write"]:
        return f"'{c['name']}' is read only"
    if value not in valid_values(c):
        return f"value not allowed for '{c['name']}': {value}"

    if board():
        return _write_board(key, value)

    target, _, enc = c["write"].partition(":")

    if target == "window":
        # Both windows share 0x60: rebuild the 16-bit value, preserving the
        # other one.
        st = previous or read(indexed=False)
        other = st["right" if enc == "sl" else "left"]["value"] or 0
        word = (other << 8 | value) if enc == "sl" else (value << 8 | other)
        _ddcutil(["setvcp", "0x60", f"x{word:04x}"], extra=("--noverify",))
        return None

    if target == "inset":
        st = previous or read(indexed=False)
        if st["mode"]["value"] != "pip":
            return "the inset can only be changed in PIP"
        box = _read_inset()
        if not box:
            return "the monitor did not say where the inset is"
        now = _describe_inset(box)
        shape = value if enc == "shape" else now["inset_shape"]
        width = value if enc == "size" else now["inset_size"]
        size = box[2:] if enc == "spot" else _inset_size(shape or 1609, width or 1280)
        return _place_inset(box, size, value if enc == "spot" else now["inset"])

    if target == "layout":
        if value == PIP:
            return _enter_pip()
        target = "0xF5"

    if target == "kvm":
        # Index then value, unverified: 0xF8 cannot be read back and an
        # interleaved read unlatches it.
        _ddcutil(["setvcp", "0xF8", enc], extra=("--noverify",))
        time.sleep(0.15)
        _ddcutil(["setvcp", "0xF7", f"x{value:02x}"], extra=("--noverify",))
        return None

    text = {"byte": f"x{value:02x}", "high": f"x{value:02x}00",
            "word": f"x{value:04x}"}[enc]
    r = _ddcutil(["setvcp", target, text],
                 extra=("--noverify",) if c.get("slow") else (),
                 quiet=QUIET if key == "mode" else 0)
    if r is not None and not c.get("slow"):
        # On slow controls the monitor is recomposing and cannot answer the
        # read-back, so it reports a failure that means nothing.
        bad = [l for l in r.stderr.splitlines()
               if "Verification failed" in l or "DDCRC" in l]
        if bad:
            return f"monitor rejected '{c['name']}': {bad[0].strip()}"
    return None


def read_index(index):
    """Re-read one index-based value. After changing the KVM there is no reason
    to pay for all five of them."""
    if board():
        key = next(c["key"] for c in CONTROLS if c["read"] == f"kvm:0x{index:02X}")
        return read()[key]["value"]
    return _read_indexed(index)


def wait_until_stable(limit=25, indexed=False):
    """Two identical consecutive reads. A layout change takes up to ~10 s and
    the monitor stops answering DDC while it recomposes: waiting a fixed time
    yields mid-transition reads, which look a lot like 'no effect'."""
    if board():                      # it has already waited for that
        try:
            return _read_board(load_aliases(), fresh=False)
        except MonitorError:
            return None
    start, prev = time.time(), None
    while time.time() - start < limit:
        try:
            v = read(indexed=indexed)
        except MonitorError:
            v = None
        if v is not None and v == prev:
            return v
        prev = v
        # A read already takes ~1.4 s, which is most of the spacing the two
        # matching reads need; a full extra second on top only adds latency.
        time.sleep(0.3)
    return prev
