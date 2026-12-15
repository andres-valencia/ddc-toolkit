# The panel on a wifi board

A small board wired to a spare HDMI input of the monitor runs the whole panel by
itself, so the monitor can be controlled with every computer off. Same interface
and same API as `service/ddc-web.py`.

Built and tested with a NodeMCU v2 (ESP8266) on HDMI-2 of a Lenovo Legion
R45w-30. The monitor answers DDC/CI on an input that carries no video and is not
on screen, which is what makes this possible.

## Parts

- NodeMCU v2 or another ESP8266 board with USB and a 5 V pin
- Bidirectional I2C level shifter, 3.3 V to 5 V (the common BSS138 module). Not
  the TXB0108 or TXS0108E, which do badly on I2C
- Two 2.2 kΩ resistors (1.8 to 4.7 kΩ will do)
- An HDMI cable to cut, or an HDMI plug with terminals
- USB power ([where from](#where-to-power-it-from)) and a multimeter

## Wiring

| NodeMCU | Level shifter | | HDMI pin |
|---|---|---|---|
| D1 | LV1 | HV1 | 15 SCL |
| D2 | LV2 | HV2 | 16 SDA |
| 3V3 | LV | | |
| Vin | | HV | 18 +5 V |
| GND | GND | GND | 17 ground |

One resistor goes from HV1 to HV and the other from HV2 to HV. Every other wire
in the cable stays unconnected and insulated, each on its own.

**Find the wires by continuity, never by colour.** In the cable used here the red
one was SCL, not 5 V. Looking into the plug with the wide side up:

```
 1   3   5   7   9   11  13 [15] [17] 19
   2   4   6   8   10  12  14 [16] [18]
```

Pin 18 sits deeper than the rest on purpose: it is the last to make contact.

Before plugging it into the monitor:

1. With nothing powered, there is no continuity between Vin and GND, 3V3 and GND,
   or Vin and 3V3.
2. On USB power alone, HV, HV1 and HV2 measure the same, close to 5 V, and LV,
   LV1 and LV2 measure 3.3 V. Vin gave 4.7 V here, behind the board's diode, and
   the monitor was happy with it.

## Flashing

Needs [PlatformIO](https://platformio.org). The first time goes over USB:

```bash
cd board
pio run -e usb -t upload
```

Then, from a phone, join the `r45w` network the board opens. Its password is
`setup` in `passwords.json`, which the first build creates and git ignores.
Choose a 2.4 GHz wifi there. If the page does not open by itself, it is at
`http://192.168.4.1`. The board keeps the wifi password; it is never in the code.

The panel is then at `http://r45w.local`, but that name depends on group
messages that many routers do not deliver reliably. The board asks for them
again every minute, and it still failed here. A fixed address does not fail, and
needs nothing from the router. Write it in `board/network.json`, which git
ignores, and flash again:

```json
{"address": "192.168.1.240", "gateway": "192.168.1.1"}
```

Pick an address the router does not hand out: the end of the range is usually
free. Without that file the board asks the router for an address, as before. If
you move it to another network with a fixed address set, it joins the wifi but
cannot be reached: flash it over USB without the file.

For a name that works everywhere, point a free dynamic DNS name, such as one from
DuckDNS, at that fixed address once. The board needs no account or key, because
the address never changes, but it must know the name: add it to the same file and
flash again.

```json
{"address": "192.168.1.240", "gateway": "192.168.1.1", "names": ["<name>.duckdns.org"]}
```

Opening the panel by name then needs internet; the address still works without
it.

Later updates go over wifi:

```bash
pio run -e wifi -t upload --upload-port <address>
```

`generate.py` runs before every build and turns the control table in
`lib/r45w.py`, the interface in `service/web/` and your input names into data for
the firmware. So after adding a control or changing a name with `r45w alias`,
flash it again.

## Using it along with a computer

**Only one device may talk to the monitor at a time.** It prepares its answers in
one place for all its inputs, so two devices asking at once get each other's
answers, or garbage. With `ddcutil` polling over DisplayPort, up to 39% of the
board's reads were wrong; with the board alone, none of 209.

So point the computer at the board, and the `r45w` command and the web service go
through it instead of the video cable:

```bash
r45w board 192.168.1.240     # its address or name; --clear goes back to the cable
```

There is no fallback: if the board is off, `r45w` says so. `tools/ddc-snap` and
plain `ddcutil` still use the cable, so close the panel before using them.

With the board in place the web service is optional. It is still useful for
reaching the panel over a tailnet, which the board cannot join.

## Moving a Logitech keyboard and mouse

The board can also keep an Easy-Switch keyboard and mouse on the machine you are
looking at, with a small agent on each machine. Setup is in
[`agent/README.md`](../agent/README.md).

## Checking on it

**Settings → About this board** shows the wifi signal and how often the wifi
dropped, how long the board has been on and what started it, when it last read
the monitor, its free memory, its address and the commit it was built from. A
start by "Power on" is expected after a KVM switch when the board runs from the
monitor's USB; "A crash" or "A freeze" is not.

## Where to power it from

**A wall charger** keeps it always on, so it can also turn the monitor back on.

**One of the monitor's own USB ports** saves the charger. Those ports belong to
the KVM, so switching the peripherals cuts their power for a moment and the board
restarts: the switch still goes through, and the panel comes back in a few
seconds. They do not need a computer: with both of the KVM's machines off, the
board kept working. Not tested: the monitor off.
If the ports lose power then, the board goes off with them and the monitor has to
be turned on with its button.

## Security

Like the web service, the panel has no login: anyone on your wifi can use it. It
refuses changes sent by other web pages open in your browser, and flashing over
wifi needs the `update` password in `passwords.json`.

It also answers only to its address, `r45w.local` and the names in
`network.json`. Otherwise a web page could point a name of its own at the board
and pass as the panel's own page (DNS rebinding).
