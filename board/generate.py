"""Writes src/generated.h before every build (PlatformIO runs it; it also runs
on its own).

The control table stays in lib/r45w.py and the interface in service/web/. This
turns both into C++ data, so the board never has a copy to keep in step. The
names given with `r45w alias` are included as they are at build time.

passwords.json is created on the first build and never committed: "setup" is for
the network the board opens to be told the wifi, "update" for flashing over wifi.

network.json is optional and never committed either. With "address" and
"gateway" the board takes a fixed address instead of asking the router for one;
"mask" is 255.255.255.0 unless given. "names" lists other names that point at
the board, such as a dynamic DNS one; the panel answers only to those, its
address and r45w.local:
    {"address": "192.168.1.240", "gateway": "192.168.1.1", "names": ["..."]}
"""

import gzip
import json
import os
import secrets
import subprocess
import sys

try:
    Import("env")                                    # noqa: F821  PlatformIO
    HERE = env["PROJECT_DIR"]                        # noqa: F821
except NameError:
    env, HERE = None, os.path.dirname(os.path.abspath(__file__))

sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import r45w                                          # noqa: E402

WEB = os.path.join(HERE, "..", "service", "web")
FILES = [  # path, file, content type, cache; the same list ddc-web.py serves
    ("/", "index.html", "text/html; charset=utf-8", "no-cache"),
    ("/index.html", "index.html", "text/html; charset=utf-8", "no-cache"),
    ("/app.css", "app.css", "text/css; charset=utf-8", "no-cache"),
    ("/app.js", "app.js", "text/javascript; charset=utf-8", "no-cache"),
    ("/manifest.webmanifest", "manifest.webmanifest", "application/manifest+json", "no-cache"),
    ("/icon.svg", "icon.svg", "image/svg+xml", "max-age=604800"),
    ("/icon-192.png", "icon-192.png", "image/png", "max-age=604800"),
    ("/icon-512.png", "icon-512.png", "image/png", "max-age=604800"),
    ("/fonts/geist.woff2", "fonts/geist.woff2", "font/woff2", "max-age=604800"),
    ("/fonts/geist-mono.woff2", "fonts/geist-mono.woff2", "font/woff2", "max-age=604800"),
]


def passwords():
    path = os.path.join(HERE, "passwords.json")
    if not os.path.exists(path):
        with open(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "w") as fh:
            json.dump({"setup": secrets.token_hex(4), "update": secrets.token_urlsafe(12)}, fh)
    with open(path) as fh:
        return json.load(fh)


def network():
    path = os.path.join(HERE, "network.json")
    net = {}
    if os.path.exists(path):
        with open(path) as fh:
            net = json.load(fh)
    names = [n.lower().rstrip(".") for n in net.get("names", [])]
    out = ["const char *const NAMES[] = {%s};" % ", ".join(map(c_str, names) or ["nullptr"]),
           f"const int NAME_COUNT = {len(names)};"]
    if "address" in net:
        ip = lambda key, default=None: ", ".join(net.get(key, default).split("."))
        out += [f"#define FIXED_ADDRESS {ip('address')}", f"#define FIXED_GATEWAY {ip('gateway')}",
                f"#define FIXED_MASK {ip('mask', '255.255.255.0')}"]
    return out


def version():
    """The commit the firmware was built from, marked if the tree had changes."""
    try:
        out = subprocess.run(["git", "describe", "--always", "--dirty=+", "--abbrev=7"],
                             cwd=HERE, capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or "unknown"
    except OSError:
        return "unknown"


def easy_switch():
    """The machine behind each Easy-Switch channel of the Logitech keyboard and
    mouse, as an input code, from "easy_switch" in the r45w config, e.g.
    {"0x31": 1, "0x0f": 2, "0x11": 3}. Inputs listed in "easy_switch_kvm" reach
    them through a receiver on the monitor's USB hub, so the KVM must point
    there too: their upstream port comes from the KVM owners."""
    data = r45w._read_config()
    raw = data.get("easy_switch") if isinstance(data.get("easy_switch"), dict) else {}
    via_kvm = {r45w._code_key(str(k)) for k in data.get("easy_switch_kvm") or []}
    owners = r45w.load_kvm_owners()
    inputs, ups = [], []
    for channel in (1, 2, 3):
        code = next((r45w._code_key(k) for k, v in raw.items() if v == channel), None)
        code = code if code in r45w.PORTS else None
        up = next((u for u, c in owners.items() if c == code), None) if code in via_kvm else None
        inputs.append("NONE" if code is None else str(code))
        ups.append("NONE" if up is None else str(up))
    return ["const int EASY_INPUT[3] = {%s};" % ", ".join(inputs),
            "const int EASY_UPSTREAM[3] = {%s};" % ", ".join(ups)]


def c_str(s):
    return json.dumps(s)             # ASCII, and JSON escapes are valid C here


def inner(s):
    """Text ready to drop between quotes in a JSON reply, as a C string."""
    return c_str(json.dumps(s)[1:-1])


def mode_code(state):
    """The layout as one number: full 0, PIP 1, PBP 0x200 + its 0xF5 high byte."""
    return {"full": 0, "pip": 1}.get(state) if state in ("full", "pip") \
        else 0x200 | int(state.split("-")[1])


def labels(c, aliases):
    if c["key"] == "mode":
        return [(mode_code(o["state"]), o["txt"]) for o in c["options"]]
    if c["key"] in ("kvm_switch", "peripherals"):
        known = r45w.UPSTREAMS
    elif c["key"] in ("left", "right"):
        known = r45w.PORTS
    elif "labels" in c:
        known = c["labels"]
    else:
        known = [o["val"] for o in r45w.options_of(c, aliases)]
    return [(v, r45w.text_of(c, v, aliases)) for v in known]


def fallback(c):
    if c["key"] == "inset":
        return "T_SPOT"
    if c["key"] == "refresh":
        return "T_HERTZ"
    if c.get("unit"):
        return "T_WATTS"
    if c["type"] == "range":
        return "T_NUMBER"
    return "T_HEX"


def generate():
    aliases, owners, pw = r45w.load_aliases(), r45w.load_kvm_owners(), passwords()
    out = ["// Written by generate.py. Do not edit.", "#pragma once",
           f"#define SETUP_PASSWORD {c_str(pw['setup'])}",
           f"#define UPDATE_PASSWORD {c_str(pw['update'])}",
           f"#define VERSION {c_str(version())}",
           *network(),
           *easy_switch(),
           f"const int PIP = {r45w.PIP}, PANEL_W = {r45w.PANEL_W}, PANEL_H = {r45w.PANEL_H};",
           f"const int SPOT = {r45w.SPOT}, QUIET = {r45w.QUIET * 1000};",
           "const int SHAPES[][2] = {%s};" % ", ".join("{%d, %d}" % s for s in r45w.SHAPES),
           "const int WIDTHS[] = {%s};" % ", ".join(map(str, r45w.WIDTHS))]

    rows = []
    for i, c in enumerate(r45w.CONTROLS):
        item = {k: c[k] for k in ("key", "name", "type", "group")}
        item.update(help=c.get("help"), writable=bool(c["write"]), slow=bool(c.get("slow")))
        if c["type"] == "range":
            item["max"] = c.get("max", 100)
        elif c["type"] == "enum":
            item["options"] = [{"txt": o["txt"], "sub": o.get("sub"), "val": o["val"],
                                "state": o.get("state", o["val"]),
                                **({"sizes": o["sizes"]} if "sizes" in o else {})}
                               for o in r45w.options_of(c, aliases)]
        elif c["type"] == "action":
            item["write_value"] = c["value"]
        text = json.dumps(item, separators=(",", ":"))[:-1] + ',"value":'
        out.append(f"const char J{i}[] PROGMEM = {c_str(text)};")

        names = labels(c, aliases)
        out.append(f"const Label L{i}[] = {{%s}};" % ", ".join(
            [f"{{{v}, {inner(t)}}}" for v, t in names] or ["{NONE, \"\"}"]))

        # A contiguous range from 0 needs no list.
        valid = sorted(r45w.valid_values(c)) if c["write"] else []
        dense = len(valid) > 2 and valid == list(range(len(valid)))
        out.append(f"const uint16_t V{i}[] = {{%s}};" % (
            ", ".join(map(str, valid)) if valid and not dense else "0"))

        src, _, field = c["read"].partition(":")
        if src == "kvm":
            read = f"R_INDEX, {field}, F_VAL"
        elif src == "derived":
            read = f"R_{field.upper()}, 0, F_VAL"
        else:
            read = f"R_REGISTER, {src}, F_{field.upper()}"
        dst, _, enc = (c["write"] or "none:").partition(":")
        if dst == "kvm":
            write = f"W_INDEX, {enc}"
        elif dst == "layout":
            write = "W_LAYOUT, 0xF5"
        elif dst in ("window", "inset"):
            write = f"W_{dst.upper()}_{enc.upper()}, 0"
        elif dst == "none":
            write = "W_NONE, 0"
        else:
            write = f"W_{enc.upper()}, {dst}"
        rows.append(f"  {{{c_str(c['key'])}, {c_str(c['name'])}, J{i}, {read}, {write}, "
                    f"{'true' if c.get('slow') else 'false'}, L{i}, {len(names)}, {fallback(c)}, "
                    f"{'nullptr' if dense else f'V{i}'}, {len(valid)}}},")
    out += ["const Control CONTROLS[] = {", *rows, "};",
            f"const int COUNT = {len(rows)};", "enum {"]
    out += [f"  C_{c['key'].upper()} = {i}," for i, c in enumerate(r45w.CONTROLS)] + ["};"]

    # 0xF4 and 0x60 first: without them there is no state worth reading on for.
    first = ["0xF4", "0x60", "0xF5"]
    bulk = first + [r for r in r45w.BULK if r.upper().replace("X", "x") not in first]
    out += ["const uint8_t BULK[] = {%s};" % ", ".join(bulk), f"const int BULK_COUNT = {len(bulk)};"]

    tail = {"groups": r45w.GROUPS,
            "inputs": [{"code": k, "port": p, "alias": aliases.get(k)} for k, p in r45w.PORTS.items()],
            "upstreams": [{"value": u, "port": p, "owner": owners.get(u)}
                          for u, p in sorted(r45w.UPSTREAMS.items(), reverse=True)]}
    out.append("const char TAIL[] PROGMEM = %s;" %
               c_str("]," + json.dumps(tail, separators=(",", ":"))[1:-1]))
    out.append("const Label LAYOUTS[] = {%s};" % ", ".join(
        f"{{{mode_code(k)}, {inner(t)}}}" for k, t in r45w.LAYOUTS.items()))

    done, files = {}, []
    for path, name, kind, cache in FILES:
        if name not in done:
            with open(os.path.join(WEB, name), "rb") as fh:
                data = fh.read()
            zipped = not name.endswith((".png", ".woff2"))
            if zipped:
                data = gzip.compress(data, 9, mtime=0)
            done[name] = (f"FILE{len(done)}", len(data), zipped)
            out.append(f"const uint8_t {done[name][0]}[] PROGMEM = {{{','.join(map(str, data))}}};")
        var, size, zipped = done[name]
        files.append(f"  {{{c_str(path)}, {c_str(kind)}, {c_str(cache)}, {var}, {size}, "
                     f"{'true' if zipped else 'false'}}},")
    out += ["const Asset FILES[] = {", *files, "};", ""]

    path, text = os.path.join(HERE, "src", "generated.h"), "\n".join(out)
    if not os.path.exists(path) or open(path).read() != text:
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
            fh.write(text)
    return pw


_pw = generate()
if env is not None and env["PIOENV"] == "wifi":
    # Right before uploading: the platform resets these flags after this script.
    env.AddPreAction("upload", lambda *a, **k: env.Append(UPLOADERFLAGS=["--auth=" + _pw["update"]]))
