# The keyboard and mouse follow the screen

A Logitech keyboard and mouse with Easy-Switch can be paired with three
machines, but you change machine by pressing a button on each device. With this
agent running on every machine, and the [wifi board](../board/README.md)
coordinating them, both move together:

- **The Calculator key** sends them to the other machine on screen.
- **The hot zone** does the same without a key: in PBP, hold the pointer for 2.5
  seconds where the two pictures meet, in the middle third of the height.
- **They follow the screen.** When the machine holding them leaves the screen,
  they go to the one that took its place. In full screen they go to the machine
  shown.
- **The panel** shows where each one is and has a button to move them.

Built and tested with an MX Keys and an MX Master 3, between Ubuntu (GNOME 50,
Wayland) and Windows 11 on Unifying receivers and a MacBook on Bluetooth. Other
Logitech devices with Easy-Switch should work, as long as they speak HID++ 2.0;
Bolt receivers are recognised but untested. Needs the wifi board: the web service
in `service/` does not coordinate agents.

## How it works

Only the machine holding a device can send it elsewhere, so each one needs its
own agent. Every second an agent tells the board which devices it holds, and the
board answers where they should be. When that changes, the agent holding them
sends them on.

The agent opens only Logitech's control channel (HID++), never the keyboard or
mouse input, so it does not read what you type. For the hot zone it asks the
system where the pointer is. It talks only to the board.

## Setting up the board

Pair both devices with the three machines, **with the same channel for the same
machine on both**. Then say which input is on which channel, in
`~/.config/r45w/aliases.json` on the computer you build the firmware on:

```json
{
  "easy_switch": {"0x31": 1, "0x0f": 2, "0x11": 3},
  "easy_switch_kvm": ["0x11"]
}
```

Add those keys to what the file already has. `0x31` is USB-C, `0x0f` DisplayPort,
`0x11` HDMI-1 and `0x12` HDMI-2. `easy_switch_kvm` lists the inputs whose machine
reaches its receiver through the monitor's USB hub: for those the board also
moves the KVM, so declare which machine is on each USB port with
[`r45w alias`](../README.md#naming-your-inputs). Then
[flash the board again](../board/README.md#flashing).

## Installing the agent

Every machine needs Python 3.9 or later and `r45w-agent.py`, and its own channel
number. Use the board's fixed address rather than `r45w.local`, which many
networks do not resolve.

| Setting | Option | Variable | Default |
|---|---|---|---|
| The board | `--board` | `R45W_BOARD` | `http://r45w.local` |
| This machine's channel, 1 to 3 | `--me` | `R45W_ME` | none, required |
| Seconds in the hot zone; `0` turns it off | `--hold` | `R45W_HOLD` | `2.5` |

### Linux

```bash
python3 -m venv ~/.local/share/r45w-agent/venv
~/.local/share/r45w-agent/venv/bin/pip install hidapi jeepney
mkdir -p ~/.config/r45w
printf 'R45W_BOARD=http://192.168.1.240\nR45W_ME=2\n' > ~/.config/r45w/agent.env
systemctl --user enable --now "$PWD/agent/r45w-agent.service"
```

The unit expects this repository in `~/silvestre-ddc`: change `ExecStart` if
yours is elsewhere.

**Access to the receiver** needs a udev rule. The `solaar` package installs one,
which is what was used here. Do not leave Solaar itself running: both would react
to the same keys.

**The hot zone needs GNOME.** Wayland lets no program read the pointer, so a small
Shell extension does it for the agent:

```bash
mkdir -p ~/.local/share/gnome-shell/extensions
ln -s "$PWD/agent/gnome-extension/r45w-pointer@ddc-toolkit" ~/.local/share/gnome-shell/extensions/
```

Log out and back in, then run `gnome-extensions enable r45w-pointer@ddc-toolkit`.
On other desktops everything but the hot zone works.

### macOS

macOS grants permissions to apps, and refuses the local network to a bare Python
started in the background. So a tiny app starts the agent. It needs the Xcode
command line tools (`xcode-select --install`):

```bash
mkdir -p ~/r45w-agent
cp agent/r45w-agent.py ~/r45w-agent/
python3 -m venv ~/r45w-agent/.venv
~/r45w-agent/.venv/bin/pip install hidapi

APP="$HOME/r45w-agent/R45W Agent.app"
mkdir -p "$APP/Contents/MacOS"
cp agent/macos/Info.plist "$APP/Contents/"
cc -o "$APP/Contents/MacOS/r45w-agent" agent/macos/launcher.c
codesign --force --sign - "$APP"

sed "s|HOME_DIR|$HOME|" agent/macos/com.r45w.agent.plist > ~/Library/LaunchAgents/com.r45w.agent.plist
```

Set the board's address and the channel in that last file, and start it:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.r45w.agent.plist
```

In **System Settings → Privacy & Security**, allow *R45W Agent* under **Input
Monitoring** (add it with **+** if it is not listed) and **Local Network**, then
restart it:

```bash
launchctl kickstart -k gui/$(id -u)/com.r45w.agent
```

Building the app again changes its signature, so macOS may ask for both
permissions again. Updating `r45w-agent.py` does not.

### Windows

No administrator rights are needed. Put `r45w-agent.py` in
`%USERPROFILE%\r45w-agent` and, in PowerShell:

```powershell
cd $env:USERPROFILE\r45w-agent
py -m venv .venv
.venv\Scripts\pip install hidapi

$dir = "$env:USERPROFILE\r45w-agent"
$link = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Startup'))\r45w-agent.lnk")
$link.TargetPath = "$env:SystemRoot\System32\conhost.exe"
$link.Arguments = "--headless cmd.exe /c `"`"$dir\.venv\Scripts\pythonw.exe`" -I r45w-agent.py run --me 3 --board http://192.168.1.240 2>>`"$dir\agent.log`"`""
$link.WorkingDirectory = $dir
$link.Save()
Start-Process $link.FullName
```

It starts with your session, with no window. Run it on Windows itself, not in
WSL, which cannot reach the receiver.

### With Logi Options+

Options+ can stay, but it also reacts to the Calculator key and opens the
calculator. Set that key to **Do nothing** there.

## Checking on it

**Settings → Keyboard and mouse agents**, in the panel, says which agents are
running. Each one also keeps a log: `journalctl --user -u r45w-agent` on Linux and
`~/r45w-agent/agent.log` on the other two.

With the Python of the agent's environment:

```bash
python r45w-agent.py status      # the devices this machine holds
python r45w-agent.py pointer     # what the hot zone sees, for five seconds
python r45w-agent.py toggle --board http://192.168.1.240
```

## Good to know

- **The devices' own buttons always work**, and they are the way back from a
  machine that is off. The board cannot tell off from asleep, so it sends them to
  any machine you put on screen: an asleep one should wake when you touch them.
- **A device left alone falls asleep** and cannot be moved until touched. If that
  happens, it follows a few seconds after you touch it.
- **In full screen the monitor ties the picture to the KVM, both ways.** Going full
  screen on an input bound to the KVM takes the USB hub with it, and switching the
  KVM changes the picture. The devices follow.
- **A change made with the monitor's joystick takes up to 10 seconds** to be
  noticed: the board reads the screen that often. From the panel it is immediate.
- **The hot zone fires once per visit.** The pointer has to leave and come back
  before it fires again, so one left parked at the seam does not send the devices
  back. Pressing a button starts the wait again. It is off in full screen and PIP.
- **A second display on the side of the seam** lets the pointer slide past the hot
  zone. Arrange that display on another side.
- **There is no login.** Like the rest of the panel, anyone on your network can
  move the devices.
