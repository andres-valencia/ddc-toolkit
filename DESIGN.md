---
version: alpha
name: r45w-panel
description: "A monitor remote you hold next to the monitor. Dark by default, one indigo accent that only ever means 'this one', and a drawing of the screen that is itself the control. Geist for words, Geist Mono for ports and numbers. Every value here is the one in service/web/app.css."

colors:
  # dark: the default theme
  canvas: "#08090A"
  surface: "#101113"
  surface-2: "#16171A"
  ink: "#F7F8F8"
  ink-muted: "#9298A1"
  hairline: "#23252A"
  hairline-strong: "#34343A"
  accent: "#828FFF"
  accent-fill: "#5E6AD2"
  on-accent: "#FFFFFF"
  accent-soft: "#1A1C33"
  error: "#FF8A8A"
  channel-red: "#FF6B6B"
  channel-green: "#4CC38A"
  channel-blue: "#6E8BFF"
  # light: an explicit choice, stored per device
  light-canvas: "#F5F6F6"
  light-surface: "#FFFFFF"
  light-surface-2: "#EFF0F1"
  light-ink: "#0F1011"
  light-ink-muted: "#5E636B"
  light-hairline: "#E1E3E6"
  light-hairline-strong: "#C9CCD1"
  light-accent: "#4F5BC4"
  light-accent-soft: "#ECEEFC"
  light-error: "#B42318"
  light-channel-red: "#D13438"
  light-channel-green: "#1A7F4B"
  light-channel-blue: "#3654C7"

typography:
  body:          {fontFamily: Geist,        fontSize: 0.9375rem, fontWeight: 400, lineHeight: 1.45}
  brand:         {fontFamily: Geist,        fontSize: 1rem,      fontWeight: 600, letterSpacing: 0.08em}
  tab:           {fontFamily: Geist,        fontSize: 0.875rem,  fontWeight: 600}
  machine-name:  {fontFamily: Geist,        fontSize: 1rem,      fontWeight: 600, lineHeight: 1.15}
  section-label: {fontFamily: Geist,        fontSize: 0.75rem,   fontWeight: 600, letterSpacing: 0.04em, textTransform: uppercase}
  tile-label:    {fontFamily: Geist,        fontSize: 0.75rem,   fontWeight: 600}
  level-value:   {fontFamily: Geist Mono,   fontSize: 1.75rem,   fontWeight: 500, fontVariantNumeric: tabular-nums}
  port:          {fontFamily: Geist Mono,   fontSize: 0.6875rem, fontWeight: 400}

rounded:
  screen: 0.4375rem
  control: 0.625rem
  tabs: 0.75rem
  tile: 0.875rem
  pill: 999px

spacing:
  gutter: 0.875rem
  gap-tight: 0.375rem
  gap: 0.625rem
  gap-loose: 0.75rem
  min-target: 2.75rem

components:
  screen:       {aspectRatio: "32/9", background: "{colors.canvas}", rounded: "{rounded.screen}"}
  pane:         {background: "{colors.surface-2}", text: "{typography.machine-name}"}
  pane-target:  {background: "{colors.accent-soft}", outline: "2px inset {colors.accent}"}
  seam-knob:    {size: 1.875rem, background: "{colors.ink}", foreground: "{colors.canvas}", ring: "3px {colors.canvas}"}
  stop:         {minHeight: 3.125rem, border: "1px {colors.hairline}", selected: "{colors.accent} on {colors.accent-soft}"}
  machine-chip: {minHeight: 3.625rem, border: "1px {colors.hairline}", lifted: "shadow, the only one in the system"}
  tab:          {minHeight: "{spacing.min-target}", selected: "{colors.surface-2} with {colors.hairline-strong}"}
  card:         {background: "{colors.surface}", border: "1px {colors.hairline}", rounded: "{rounded.control}"}
  chip:         {minHeight: "{spacing.min-target}", selected: "{colors.accent} on {colors.accent-soft}"}
  level-tile:   {fill: "22% of its level colour over {colors.surface}", levelLine: "3px {colors.accent}"}
  status-line:  {replaces: "the model name while the monitor works", colour: "{colors.accent}; {colors.error} for problems"}
---

# R45W panel

## Overview

The panel controls one ultrawide monitor shared between several machines. It is
used next to that monitor, often on a phone, often at night, so it is dark by
default and its main control is a drawing of the screen itself, at its real
32:9 proportion and its real split ratios.

Two tabs. **Screen** is what goes where: drag a machine onto a half, drag the
seam to change the proportion, tap the seam to swap. **Settings** is everything
else, grouped as *Picture & sound* and *Monitor*. On a wide screen the tabs give
way and both sit side by side.

The interface is built from the core's groups and controls (`lib/r45w.py`), so a
control added there appears in Settings without touching the interface.

## Colors

One neutral ramp, one accent, and colour for identity only where the colour *is*
the thing.

- **Accent** (`accent`, `accent-fill`, `accent-soft`) means one thing: *this one*.
  The selected proportion, the selected option, the half you are about to fill,
  the machine you picked up. Never decoration, never a heading colour.
- **Error** is for the status line only.
- **Channel colours** fill the red, green and blue gain tiles, because there the
  colour is the value being adjusted. Nowhere else.

Contrast, both themes, checked when each value was chosen: text at least 4.5:1
against what it sits on; slider level lines, control borders and the focus ring
at least 3:1.

## Typography

Geist for everything you read, Geist Mono for ports and numbers, so values line
up and a port reads as a port. Both are served by the panel itself
(`service/web/fonts/`), Latin subset, variable weight. `font-size-adjust:
from-font` keeps the system fallback the same visual size while they load.

Sizes are in rem, and the page opts into the phone's own text size with
`<meta name="text-scale">`.

## Layout

A single column on a phone. Above 40rem of the panel's own width (a container
query, not a viewport one) the tabs disappear and Screen and Settings become two
columns, Screen the wider. Above 64rem, a computer screen, the drawing runs
across the top like the monitor itself, with the layouts and machines beside it,
and Settings fills three columns underneath: *Picture & sound* in the first,
*Monitor* flowing through the other two. At 1600x1000 it all fits without
scrolling. The panel stops widening at 160rem, the width of one PBP half.

Screen, top to bottom: the drawing, the five layouts, the machines. Nothing
else. Settings opens with the level tiles people reach for most (brightness and
volume tall and side by side, contrast wide), then cards per group. Colour,
Advanced and About this monitor are folded.

## Elevation & Depth

Depth means one thing: **this can be moved**. Only a machine you are dragging
casts a shadow. Everything else is flat, separated by surface tone and 1px
hairlines.

## Shapes

Gentle, not round: 0.4375rem on the screen, 0.625rem on controls, 0.875rem on
level tiles. The only full pill is the label that follows the seam while you
drag it.

## Components

- **Screen.** Two panes at the live proportion. Each shows the machine's name and
  its port in mono. The seam carries a round knob with the swap arrows. In full
  screen the seam becomes a grip on the right edge to pull the split back out.
- **Proportions.** Right wide, Even, Left wide, Full and PIP, each drawn. The
  monitor can only widen the left, so *Right wide* swaps first. It says so while
  you drag ("· swaps").
- **PIP inset.** Drag it anywhere; near an edge or the middle it snaps. Six
  buttons, shown only in PIP, are the tap and keyboard path. Its shape and size
  are in Settings, disabled outside PIP because the monitor ignores them there.
- **Machines.** One chip per input. A two-cell glyph shows where it is; a
  keyboard mark shows which machine has the peripherals. With the wifi board's
  Easy-Switch agents, a keyboard mark and a mouse mark follow the Logitech
  devices themselves, each on its own.
- **Keyboard and mouse.** Under the machines, one button does what the
  Calculator key does: it names the machine it moves them to, and below, where
  they are now. Disabled, it says why.
- **Level tile.** The whole tile is the slider. Drag anywhere; the fill rises
  like a level; the value is written once, on release. A native range input sits
  underneath for keyboard and screen readers.
- **Chips.** One per option of an enum. Option notes stay ("keeps charging").
- **Top line.** R45W, the model and the refresh rate, which stays in sight
  because a 60 Hz source drops the whole panel to 60 Hz. While the monitor works,
  that line is replaced by what it is doing ("Applying Layout…"), announced to
  screen readers. No banners.

## Do's and Don'ts

### Do

- Send one command per committed gesture: on release, on Enter, on tap. A drag in
  progress, or arrow keys moving a preview, sends nothing.
- Give every drag a tap-only path and a keyboard path.
- Paint a change at once, and keep showing it until the service says the write
  left its queue. Then trust the monitor, even if it snaps back.
- Let motion show what the monitor did: halves are named after the machine they
  show, so a swap is two machines trading places.
- Keep every target at least 2.75rem (44px) tall.
- Keep the screen drawing to scale: 32:9, 50/50, 2/3 + 1/3.

### Don't

- Don't cycle. Never a control where each tap or arrow press moves to the next
  source: every step would blank the monitor for seconds.
- Don't use radio groups whose arrow keys change the selection for anything that
  writes to the monitor, for the same reason.
- Don't add a second accent hue, or use the accent as decoration.
- Don't put help paragraphs under controls. The README explains; the panel acts.
- Don't hardcode VCP codes or lists of controls in the interface.
- Don't load anything from another host.
- Don't follow the OS theme. Dark unless the person chose light on this device.

## Responsive Behavior

Phone first, at 375px and up, with the safe-area insets respected on every
edge. The two- and three-column layouts are driven by the panel's own width, so
they also apply when the panel sits in a narrow window on a large screen, or the
reverse.

`prefers-reduced-motion` turns off the split animation, the level easing, the
folding animation and the view transitions; every change then happens at once.

## Iteration Guide

1. **A new control** goes in `CONTROLS` in `lib/r45w.py` and appears in its
   group. Touch `app.js` only if it deserves a headline tile (`HEADLINE`) or a
   new section (`SECTIONS`).
2. **A new colour** gets a token in both theme blocks of `app.css` and here, and
   its contrast checked in both themes before it ships.
3. **Selected states must out-rank component styles.** They are written as
   `.app .chip[aria-pressed="true"]` for that reason, and the button reset uses
   `:where()` so it out-ranks nothing. Twice the cascade quietly undid a selected
   state or a type size while this was built.
4. Look at a change at 375px and at a wide width, in both themes, once with
   reduced motion.

## Known Gaps

- **Which machine is on each KVM port** has to be declared once
  (`r45w alias usb-b <machine>`); the monitor's own bindings are a setting and do
  not say where the USB cable goes. Until then the panel names the ports instead
  of the machines.
- **Installing as an app.** The manifest asks for a standalone window, but
  browsers grant a full install only over HTTPS. Over plain HTTP it is a
  home-screen shortcut.
- **PIP's inset is not always to scale.** It is drawn where it is and in its
  shape, but never smaller than can be read and tapped.
- **Fonts** cover Latin and Latin-1. Other scripts fall back to the system face.
