/* R45W panel.
 *
 * Screen tab: the drawing of the screen is the control. Drag a machine onto a
 * half, drag the seam to change the proportion, tap the seam to swap. Every
 * gesture has a tap-only and a keyboard equivalent, and nothing is sent until
 * it is committed: one gesture, one command.
 *
 * Settings tab: built from the core's groups and controls, so a control added
 * in lib/r45w.py appears here without touching this file. Continuous values are
 * tiles you drag anywhere on; the value is written once, on release.
 *
 * The panel is optimistic: a change paints at once, and the service reports
 * which writes are still in flight. Until a key leaves that list the local
 * guess stands; after that the monitor is the authority again, even if that
 * means snapping back because a write was refused.
 */
(function () {
  "use strict";

  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
  var root = document.documentElement, app = document.getElementById("app");
  var statusEl = document.getElementById("status"), idline = document.getElementById("idline");
  var live = document.getElementById("live");

  /* Site storage can be blocked or throw; it only ever holds conveniences. */
  function store(key, value) {
    try {
      if (value === undefined) return localStorage.getItem(key);
      localStorage.setItem(key, value);
    } catch (e) { /* the panel works the same without it */ }
    return null;
  }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function hex(n) { return ("0" + n.toString(16)).slice(-2); }
  function say(text) { live.textContent = ""; setTimeout(function () { live.textContent = text; }, 60); }

  var ICON = {
    swap: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 5h10.5M10 2l3 3-3 3M13.5 11H3M6 8l-3 3 3 3"/></svg>',
    kbd: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.4"><rect x="1.5" y="4" width="13" height="8" rx="1.5"/><path d="M4 7h.01M6.5 7h.01M9 7h.01M11.5 7h.01M5 9.5h6" stroke-linecap="round"/></svg>',
    mouse: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.4"><rect x="4.25" y="1.5" width="7.5" height="13" rx="3.75"/><path d="M8 4.25v2.25" stroke-linecap="round"/></svg>'
  };

  /* ---- theme ------------------------------------------------------------- */
  var themeBtn = document.getElementById("theme");
  var metaTheme = document.querySelector('meta[name="theme-color"]');
  function paintTheme() {
    var dark = root.dataset.mode !== "light";
    themeBtn.textContent = dark ? "Light" : "Dark";
    themeBtn.setAttribute("aria-label", dark ? "Switch to light theme" : "Switch to dark theme");
    metaTheme.content = getComputedStyle(document.body).backgroundColor;   /* the phone's address bar */
  }
  themeBtn.onclick = function () {
    if (root.dataset.mode === "light") delete root.dataset.mode; else root.dataset.mode = "light";
    store("r45w-theme", root.dataset.mode === "light" ? "light" : "dark");
    paintTheme();
  };
  paintTheme();

  /* ---- tabs ---------------------------------------------------------------- */
  var tabs = [document.getElementById("tab-screen"), document.getElementById("tab-settings")];
  var panels = [document.getElementById("p-screen"), document.getElementById("p-settings")];
  function select(i, remember) {
    tabs.forEach(function (b, j) { b.setAttribute("aria-selected", String(i === j)); b.tabIndex = i === j ? 0 : -1; });
    panels.forEach(function (p, j) { p.hidden = i !== j; });
    if (remember) store("r45w-tab", i ? "settings" : "screen");
  }
  tabs.forEach(function (b, i) {
    b.onclick = function () { select(i, true); };
    b.onkeydown = function (e) {
      var n = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
      if (!n) return;
      e.preventDefault();
      var j = (i + n + tabs.length) % tabs.length;
      select(j, true); tabs[j].focus();
    };
  });
  if (store("r45w-tab") === "settings") select(1, false);

  /* ---- state ----------------------------------------------------------------- */
  var S = null, C = {}, INPUTS = [], UPS = [];
  var wanted = {};          /* key -> function re-applying the local guess */
  var built = false, busy = false, failing = false, problem = "", problemTimer = 0;
  var paints = [];
  var devBtn = null;        /* moves the Logitech keyboard and mouse; only with the board */          /* settings controls repaint themselves */

  function input(code) { for (var i = 0; i < INPUTS.length; i++) if (INPUTS[i].code === code) return INPUTS[i]; return null; }
  function nm(code) { if (code == null) return "—"; var i = input(code); return i ? (i.alias || i.port) : "0x" + hex(code); }
  function portOf(code) { var i = input(code); return i && i.alias ? i.port : ""; }
  function layout() { return C.mode ? C.mode.value : null; }
  function two() { var l = layout(); return l === "pbp-1" || l === "pbp-4" || l === "pip"; }
  function L() { return C.left ? C.left.value : null; }
  function R() { return C.right ? C.right.value : null; }
  function sig() { return layout() + "|" + L() + "|" + R(); }
  function modeVal(stateName) {
    var o = ((C.mode && C.mode.options) || []).filter(function (x) { return x.state === stateName; })[0];
    return o ? o.val : null;
  }
  function active(c, o) { return c.value === o.val || c.value === o.state; }
  function keyboardOwner() {
    var k = C.kvm_switch;
    if (!k) return null;
    for (var i = 0; i < UPS.length; i++) if (UPS[i].value === k.value) return UPS[i].owner;
    return null;
  }

  /* The Logitech keyboard and mouse, moved between machines by their agents.
     Only the wifi board sends this; without it the keyboard mark follows the KVM. */
  function ES() { return S && S.easyswitch; }
  function holder(kind) {            /* the input of the machine holding it, as last reported */
    var e = ES(), ch = e && e[kind], c = ch >= 1 && e.channels[ch - 1];
    return c && c.input >= 0 ? c.input : null;
  }
  function takes(code) { var e = ES(); return !!e && e.channels.some(function (c) { return c.input === code; }); }
  function agentOn(code) { var e = ES(); return !!e && e.channels.some(function (c) { return c.input === code && c.alive; }); }
  function devTarget() {             /* as the board decides: the other machine on screen */
    var on = [];
    [L(), two() ? R() : null].forEach(function (c) { if (c != null && takes(c) && on.indexOf(c) < 0) on.push(c); });
    if (!on.length) return null;
    return on.length === 2 && holder("keyboard") === on[0] ? on[1] : on[0];
  }
  function devWhere() {
    var k = holder("keyboard"), m = holder("mouse");
    if (k == null && m == null) return "Not seen yet";
    if (k === m) return "Now on " + nm(k);
    return "Keyboard on " + (k == null ? "?" : nm(k)) + ", mouse on " + (m == null ? "?" : nm(m));
  }
  function moveDevices() {
    var to = devTarget();
    fetch("/api/easyswitch/toggle", {method: "POST"})
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "HTTP " + r.status); }); })
      .then(function () { say("Keyboard and mouse going to " + nm(to) + "."); poll(3000); })
      .catch(function (e) { showProblem("Not moved: " + e.message); });
  }

  /* local guesses: each sets an absolute expected value, so re-applying is safe */
  function gEnum(key, val) {
    return function () {
      var c = C[key]; if (!c) return;
      c.value = val; c.text = "";
      (c.options || []).forEach(function (o) { if (o.val === val) { c.value = o.state; c.text = o.txt; } });
      if (key === "mode" && c.value === "full" && C.right) C.right.value = null;
    };
  }
  function gRange(key, v) { return function () { if (C[key]) { C[key].value = v; C[key].text = String(v); } }; }
  function gSource(side, code) { return function () { if (C[side]) C[side].value = code; }; }
  function gPair(l, r) { return function () { if (C.left) C.left.value = l; if (C.right) C.right.value = r; }; }
  function gValue(key, v) { return function () { if (C[key]) C[key].value = v; }; }

  /* ---- talking to the service ------------------------------------------------ */
  function send(list) {
    var before = sig();
    list.forEach(function (x) { wanted[x.key] = x.guess || function () {}; wanted[x.key](); });
    busy = true;
    render(before !== sig());
    paintStatus();
    list.forEach(function (x) {
      fetch("/api/control/" + x.key + "/" + x.value, {method: "POST"})
        .then(function (r) {
          if (!r.ok) return r.json().then(function (j) { throw new Error(j.error || "HTTP " + r.status); });
        })
        .catch(function (e) { delete wanted[x.key]; showProblem("Not applied: " + e.message); });
    });
    poll(300);
  }
  function command(key, value, guess) { send([{key: key, value: value, guess: guess}]); }

  var timer = 0;
  function poll(delay) {
    clearTimeout(timer);
    timer = setTimeout(function () {
      if (document.hidden) return;          /* no reads on the bus for a hidden tab */
      fetch("/api/state", {cache: "no-store"})
        .then(function (r) { return r.json(); })
        .then(function (s) { failing = false; apply(s); })
        .catch(function () { failing = true; paintStatus(); })
        .then(function () { poll(busy ? 400 : 5000); });    /* served from cache: free */
    }, delay || 0);
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(0); });

  function apply(s) {
    var before = S ? sig() : null;
    S = s; C = {};
    s.controls.forEach(function (c) { C[c.key] = c; });
    INPUTS = s.inputs || []; UPS = s.upstreams || [];
    var flying = s.inflight || [];
    Object.keys(wanted).forEach(function (k) { if (flying.indexOf(k) < 0) delete wanted[k]; else wanted[k](); });
    busy = flying.length > 0;
    if (!built) { buildScreen(); buildSettings(); built = true; }
    render(before !== null && before !== sig());   /* also animates joystick changes */
    paintStatus();
  }

  function paintStatus() {
    var text = "", cls = "", key = (S && S.applying) || (busy && Object.keys(wanted)[0]);
    if (failing) { text = "No answer from the panel service."; cls = "error"; }
    else if (key) { text = "Applying " + (C[key] ? C[key].name : key) + "…"; cls = "busy"; }
    else if (S && S.error) { text = S.error; cls = "error"; }
    else if (problem) { text = problem; cls = "error"; }
    statusEl.textContent = text;
    idline.className = "idline" + (cls ? " " + cls : "");
  }
  function showProblem(text) {
    problem = text; paintStatus();
    clearTimeout(problemTimer);
    problemTimer = setTimeout(function () { problem = ""; paintStatus(); }, 6000);
  }

  /* Changes to the screen travel: each half is named after the machine it
     shows, so after a swap the browser sees the same machines trade places. */
  function nameVT(on) {
    var seen = {}, dup = false;
    panes.forEach(function (p) { var c = p.dataset.code; if (on && c && !p.hidden) { if (seen[c]) dup = true; seen[c] = 1; } });
    panes.forEach(function (p) {
      var c = p.dataset.code;
      p.style.viewTransitionName = (on && !dup && c && !p.hidden) ? "m" + c : "";
    });
  }
  function render(animate) {
    if (animate && built && document.startViewTransition && !reduce.matches && !document.hidden) {
      nameVT(true);
      var t = document.startViewTransition(function () { app.classList.add("vt-run"); paint(); nameVT(true); });
      t.finished.finally(function () { nameVT(false); app.classList.remove("vt-run"); });
    } else {
      paint();
    }
  }
  /* A 60 Hz source in either window drops the whole panel to 60 Hz, so the
     refresh rate stays in sight rather than folded away. */
  var modelEl = document.getElementById("model");
  function paint() {
    if (!built) return;
    modelEl.textContent = "Lenovo Legion R45w-30" + (C.refresh && C.refresh.value != null ? " · " + C.refresh.text : "");
    paintScreen();
    paints.forEach(function (f) { f(); });
  }

  /* ======================================================================
     Screen
     ====================================================================== */
  var STOPS = [
    {k: "rwide", pos: 33.333, t: "Right wide", w: [1, 2], aria: "Make the right machine wide. Swaps the sides."},
    {k: "pbp-1", pos: 50,     t: "Even",       w: [1, 1], aria: "Even split"},
    {k: "pbp-4", pos: 66.667, t: "Left wide",  w: [2, 1], aria: "Make the left machine wide"},
    {k: "full",  pos: 100,    t: "Full",       w: [1, 0], aria: "Full screen"},
    /* not on the seam: only its button gets there */
    {k: "pip",   pos: null,   t: "PIP",        w: null,   aria: "Picture in picture. The left machine fills the screen, the right one is the inset."}
  ];
  var scr, panes = [], seam, tag, stopBtns, chips, corners, cornerBtns = [];
  var armed = null, aim = null, pickSide = null, kpi = null;

  function glyph(w) {
    if (!w) { var q = el("span", "g pip"); q.appendChild(el("i")); q.appendChild(el("i")); return q; }
    var g = el("span", "g"), a = el("i"); a.style.flex = w[0]; g.appendChild(a);
    if (w[1]) { var b = el("i"); b.style.flex = w[1]; g.appendChild(b); }
    return g;
  }
  /* what each side is called in the current layout */
  function spot(side) { return layout() === "pip" ? (side === "left" ? "main picture" : "inset") : side + " half"; }
  function seamPos() { var l = layout(); return l === "full" ? 100 : l === "pbp-4" ? 66.667 : 50; }

  function place(side, code) {
    if (layout() === "full") side = "left";
    var cur = side === "left" ? L() : R(), other = side === "left" ? R() : L();
    if (cur === code) return;
    if (two() && other === code) {
      command("swap", C.swap.write_value, gPair(R(), L()));
      say(nm(code) + " moved to the " + spot(side) + ".");
      return;
    }
    command(side, code, gSource(side, code));
    say(nm(code) + (two() ? " on the " + spot(side) + "." : " on screen."));
  }
  function commitStop(k) {
    var l = layout();
    if (k === "rwide") {
      /* The monitor only ever widens the left, so the right machine gets the
         wide side by swapping too. Two commands, painted as one change. */
      if (!two() || l === "pip") { paint(); return; }
      var list = [];
      if (L() !== R()) list.push({key: "swap", value: C.swap.write_value, guess: gPair(R(), L())});
      var v4 = modeVal("pbp-4");
      if (l !== "pbp-4" && v4 != null) list.push({key: "mode", value: v4, guess: gEnum("mode", v4)});
      if (!list.length) { paint(); return; }
      send(list);
      say(nm(L()) + " now has the wide side.");
      return;
    }
    if (l === k) { paint(); return; }
    var v = modeVal(k);
    if (v == null) { paint(); return; }
    command("mode", v, gEnum("mode", v));
  }

  function buildScreen() {
    var P = panels[0]; P.textContent = "";
    scr = el("div", "screen"); scr.setAttribute("role", "group"); scr.setAttribute("aria-label", "Screen");
    panes = ["left", "right"].map(function (side) {
      var p = el("button", "pane"); p.type = "button"; p.dataset.side = side;
      p.appendChild(el("span", "who")); p.appendChild(el("span", "port")); p.appendChild(el("span", "hint"));
      p.onclick = function () {
        if (eatInset) { eatInset = false; return; }
        if (armed != null) { var c = armed; armed = null; aim = null; place(side, c); paint(); return; }
        pickSide = pickSide === side ? null : side; paint();
        if (pickSide) say("Choose a machine for the " + (two() ? spot(side) : "screen") + ".");
      };
      scr.appendChild(p);
      return p;
    });
    seam = el("button", "seam"); seam.type = "button";
    var knob = el("span", "knob"); knob.innerHTML = ICON.swap; seam.appendChild(knob);
    tag = el("span", "dragtag"); tag.hidden = true; tag.setAttribute("aria-hidden", "true");
    scr.appendChild(seam); scr.appendChild(tag);
    P.appendChild(scr);

    var stops = el("div", "stops"); stops.setAttribute("role", "group"); stops.setAttribute("aria-label", "Proportion");
    stopBtns = STOPS.map(function (s) {
      var b = el("button", "stop"); b.type = "button"; b.setAttribute("aria-label", s.aria);
      b.appendChild(glyph(s.w)); b.appendChild(el("span", null, s.t));
      b.onclick = function () { commitStop(s.k); };
      stops.appendChild(b);
      return b;
    });
    P.appendChild(stops);

    /* only in PIP: the tap and keyboard path for dragging the inset */
    corners = el("div", "corners"); corners.setAttribute("role", "group"); corners.setAttribute("aria-label", "Inset position");
    cornerBtns = ((C.inset && C.inset.options) || []).map(function (o) {
      var b = el("button", "stop", o.txt); b.type = "button"; b.dataset.val = o.val;
      b.setAttribute("aria-label", "Inset " + o.txt.toLowerCase());
      b.onclick = function () { moveInset(o.val); };
      corners.appendChild(b);
      return b;
    });
    P.appendChild(corners);

    var tray = el("div", "tray"); tray.setAttribute("role", "group"); tray.setAttribute("aria-label", "Machines");
    chips = INPUTS.map(function (i) {
      var b = el("button", "mchip"); b.type = "button"; b.dataset.code = i.code;
      b.appendChild(el("span", "n")); b.appendChild(el("span", "p"));
      var side = el("span", "side"), loc = el("span", "loc");
      loc.appendChild(el("i")); loc.appendChild(el("i")); side.appendChild(loc);
      var marks = el("span", "marks"), k = el("span", "kbd"), m = el("span", "ms");
      k.innerHTML = ICON.kbd; m.innerHTML = ICON.mouse;
      marks.appendChild(k); marks.appendChild(m); side.appendChild(marks);
      b.appendChild(side);
      wireChip(b, i.code);
      tray.appendChild(b);
      return b;
    });
    P.appendChild(tray);
    devBtn = null;
    if (ES()) {                        /* what the Calculator key does, from here */
      devBtn = el("button", "devbtn"); devBtn.type = "button";
      var ic = el("span", "ic"); ic.innerHTML = ICON.kbd + ICON.mouse;
      devBtn.appendChild(ic); devBtn.appendChild(el("span", "t")); devBtn.appendChild(el("span", "s"));
      devBtn.onclick = moveDevices;
      P.appendChild(devBtn);
    }
    wireSeam(); wireInset();
    app.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      if (ghost) endDrag(false);
      else if (pickSide != null) { pickSide = null; paint(); }
    });
  }

  /* the PIP inset: drag it anywhere. A position is down * 101 + across, each
     0-100; near an edge or the middle it snaps. */
  function snap(at, room) {
    var p = room > 1 ? at / room * 100 : 0;
    return p < 8 ? 0 : p > 92 ? 100 : Math.abs(p - 50) < 6 ? 50 : Math.round(p);
  }
  var idrag = null, eatInset = false;
  function moveInset(v) {
    if (!C.inset || C.inset.value === v) { paint(); return; }
    command("inset", v, gEnum("inset", v));
    say("Inset moved" + (C.inset.text ? " to the " + C.inset.text.toLowerCase() : "") + ".");
  }
  function wireInset() {
    var p = panes[1];
    function finish(commit) {
      var d = idrag; idrag = null; if (!d || !d.drag) return;
      var q = p.getBoundingClientRect(), r = scr.getBoundingClientRect();
      p.style.translate = ""; scr.classList.remove("insetdrag");
      eatInset = commit; setTimeout(function () { eatInset = false; }, 0);
      if (commit) moveInset(snap(q.top - r.top, r.height - q.height) * 101 + snap(q.left - r.left, r.width - q.width)); else paint();
    }
    p.addEventListener("pointerdown", function (e) {
      eatInset = false;
      if (e.button !== 0 || idrag || layout() !== "pip" || armed != null || !C.inset) return;
      idrag = {id: e.pointerId, x: e.clientX, y: e.clientY, drag: false};
      p.setPointerCapture(e.pointerId);
    });
    p.addEventListener("pointermove", function (e) {
      if (!idrag || e.pointerId !== idrag.id) return;
      var dx = e.clientX - idrag.x, dy = e.clientY - idrag.y;
      if (!idrag.drag) {
        if (Math.hypot(dx, dy) < 6) return;
        idrag.drag = true; scr.classList.add("insetdrag");
        var q = p.getBoundingClientRect(), r = scr.getBoundingClientRect();
        idrag.l = r.left - q.left; idrag.r = r.right - q.right; idrag.t = r.top - q.top; idrag.b = r.bottom - q.bottom;
      }
      p.style.translate = Math.max(idrag.l, Math.min(idrag.r, dx)) + "px " + Math.max(idrag.t, Math.min(idrag.b, dy)) + "px";
    });
    p.addEventListener("pointerup", function (e) { if (idrag && e.pointerId === idrag.id) finish(true); });
    p.addEventListener("pointercancel", function () { finish(false); });
  }

  /* the seam: drag to resize, tap to swap, arrows to preview then Enter */
  var sdrag = null, eatSeam = false;
  function nearest(p) {
    if (p > 84) return STOPS[3];
    var best = STOPS[0], bd = 1e9;
    for (var i = 0; i < 3; i++) { var d = Math.abs(STOPS[i].pos - p); if (d < bd) { bd = d; best = STOPS[i]; } }
    return best;
  }
  function preview(pct, stop) {
    scr.classList.add("dragging"); panes[1].hidden = false;
    scr.style.setProperty("--seam", pct);
    tag.hidden = false; tag.textContent = stop.t + (stop.k === "rwide" ? " · swaps" : "");
    stopBtns.forEach(function (b, i) { b.classList.toggle("near", STOPS[i] === stop); });
  }
  function endPreview() {
    scr.classList.remove("dragging"); tag.hidden = true;
    stopBtns.forEach(function (b) { b.classList.remove("near"); });
  }
  function wireSeam() {
    seam.addEventListener("pointerdown", function (e) {
      if (e.button !== 0 || sdrag || layout() === "pip") return;
      sdrag = {id: e.pointerId, x: e.clientX, drag: false, stop: null};
      seam.setPointerCapture(e.pointerId);
    });
    seam.addEventListener("pointermove", function (e) {
      if (!sdrag || e.pointerId !== sdrag.id) return;
      if (!sdrag.drag) { if (Math.abs(e.clientX - sdrag.x) < 5) return; sdrag.drag = true; }
      var r = scr.getBoundingClientRect();
      var pct = Math.max(24, Math.min(100, (e.clientX - r.left) / r.width * 100));
      sdrag.stop = nearest(pct);
      if (sdrag.stop.k === "rwide" && !two()) sdrag.stop = STOPS[1];
      preview(pct, sdrag.stop);
    });
    function finish(cancel) {
      var d = sdrag; sdrag = null; if (!d) return;
      endPreview();
      if (d.drag) { eatSeam = true; if (!cancel && d.stop) commitStop(d.stop.k); else paint(); }
    }
    seam.addEventListener("pointerup", function (e) { if (sdrag && e.pointerId === sdrag.id) finish(false); });
    seam.addEventListener("pointercancel", function () { finish(true); });
    seam.addEventListener("click", function () {
      if (eatSeam) { eatSeam = false; return; }
      if (kpi != null) return;
      if (two() && L() !== R()) { command("swap", C.swap.write_value, gPair(R(), L())); say(layout() === "pip" ? "Main picture and inset swapped." : "Sides swapped."); }
    });
    seam.addEventListener("keydown", function (e) {
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        if (layout() === "pip") return;
        var keys = STOPS.map(function (s) { return s.k; });
        var i = kpi != null ? kpi : Math.max(0, keys.indexOf(layout()));
        i = Math.max(two() ? 0 : 1, Math.min(3, i + (e.key === "ArrowRight" ? 1 : -1)));
        kpi = i; preview(STOPS[i].pos, STOPS[i]);
        say(STOPS[i].t + ". Enter applies, Escape cancels.");
      } else if ((e.key === "Enter" || e.key === " ") && kpi != null) {
        e.preventDefault(); var k = STOPS[kpi].k; kpi = null; endPreview(); commitStop(k);
      } else if (e.key === "Escape" && kpi != null) {
        kpi = null; endPreview(); paint();
      }
    });
    seam.addEventListener("blur", function () { if (kpi != null) { kpi = null; endPreview(); paint(); } });
  }

  /* machines: drag onto a half, or tap the machine then the half */
  var ghost = null, hover = null, dragCode = null;
  function wireChip(b, code) {
    var st = null, eat = false;
    b.addEventListener("pointerdown", function (e) {
      if (e.button !== 0 || st) return;
      st = {id: e.pointerId, x: e.clientX, y: e.clientY, drag: false};
      b.setPointerCapture(e.pointerId);
    });
    b.addEventListener("pointermove", function (e) {
      if (!st || e.pointerId !== st.id) return;
      if (!st.drag) { if (Math.hypot(e.clientX - st.x, e.clientY - st.y) < 6) return; st.drag = true; startDrag(b, code); }
      moveDrag(e.clientX, e.clientY);
    });
    b.addEventListener("pointerup", function (e) {
      if (!st || e.pointerId !== st.id) return;
      var was = st.drag; st = null;
      if (was) { eat = true; endDrag(true); }
    });
    b.addEventListener("pointercancel", function () { if (st && st.drag) endDrag(false); st = null; });
    b.addEventListener("click", function () {
      if (eat) { eat = false; return; }
      if (pickSide != null) { var s = pickSide; pickSide = null; place(s, code); paint(); return; }
      if (armed === code) { armed = null; aim = null; paint(); return; }
      armed = code; aim = null; paint();
      say(nm(code) + ". Tap where to show it, or use the arrow keys and Enter. Escape cancels.");
    });
    b.addEventListener("keydown", function (e) {
      if (armed !== code) return;
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        aim = !two() ? "left" : e.key === "ArrowLeft" ? "left" : "right";
        paint(); say(two() ? spot(aim) : "Screen");
      } else if ((e.key === "Enter" || e.key === " ") && aim) {
        e.preventDefault(); var a = aim; armed = null; aim = null; place(a, code); paint();
      } else if (e.key === "Escape") { armed = null; aim = null; paint(); }
    });
  }
  function startDrag(b, code) {
    armed = null; aim = null; pickSide = null; dragCode = code;
    ghost = b.cloneNode(true); ghost.className = "mchip ghost"; ghost.setAttribute("aria-hidden", "true");
    document.body.appendChild(ghost); b.classList.add("lifted"); scr.classList.add("dropping");
  }
  function moveDrag(x, y) {
    ghost.style.left = x + "px"; ghost.style.top = y + "px";
    hover = null;
    panes.forEach(function (p, i) {
      if (p.hidden) return;
      var q = p.getBoundingClientRect(), slack = i && layout() === "pip" ? 0 : 24;
      if (x >= q.left && x <= q.right && y >= q.top - slack && y <= q.bottom + slack) hover = i ? "right" : "left";
    });
    panes.forEach(function (p, i) { p.classList.toggle("aim", hover === (i ? "right" : "left")); });
  }
  function endDrag(ok) {
    var code = dragCode, h = hover;
    if (ghost) { ghost.remove(); ghost = null; }
    chips.forEach(function (x) { x.classList.remove("lifted"); });
    scr.classList.remove("dropping");
    panes.forEach(function (p) { p.classList.remove("aim"); });
    dragCode = null; hover = null;
    if (ok && h) place(h, code); else paint();
  }

  function paintDevices() {
    if (!devBtn) return;
    var to = devTarget(), there = to != null && holder("keyboard") === to && holder("mouse") === to;
    devBtn.disabled = to == null || there;
    devBtn.querySelector(".t").textContent = to == null ? "No machine on screen takes them"
      : there ? "Keyboard and mouse are here" : "Move keyboard and mouse to " + nm(to);
    devBtn.querySelector(".s").textContent = devWhere()
      + (to != null && !there && !agentOn(to) ? " · " + nm(to) + " is asleep or off" : "");
  }

  function paintScreen() {
    paintDevices();
    var l = layout(), full = l === "full", pip = l === "pip", dragging = scr.classList.contains("dragging");
    scr.classList.toggle("pip", pip);
    var box = (S && S.inset) || [0, 0, 1280, 360], at = C.inset && C.inset.value != null ? C.inset.value : 100;
    var iw = Math.max(32, box[2] / 51.2), ih = Math.max(56, box[3] / 14.4);
    var x = (100 - iw) * (at % 101) / 100, y = (100 - ih) * Math.floor(at / 101) / 100;
    var leftRoom = x >= 100 - iw - x;          /* the main name goes where there is more room */
    var geo = {iw: iw, ih: ih, ix: x, iy: y, pl: leftRoom ? 0 : x + iw, pr: leftRoom ? 100 - x : 0,
               kx: leftRoom ? x : x + iw, ky: y > 100 - ih - y ? y : y + ih};
    Object.keys(geo).forEach(function (k) { scr.style.setProperty("--" + k, geo[k] + "%"); });
    corners.hidden = !pip;
    cornerBtns.forEach(function (b) { b.setAttribute("aria-pressed", String(+b.dataset.val === at)); });
    if (!dragging) scr.style.setProperty("--seam", seamPos());
    scr.toggleAttribute("data-full", full);
    panes.forEach(function (p, i) {
      var side = i ? "right" : "left", c = i ? R() : L();
      var label = full ? "Screen" : pip ? (i ? "Inset" : "Main") : (i ? "Right half" : "Left half");
      p.hidden = i === 1 && full && !dragging;
      p.dataset.code = c == null ? "" : hex(c);
      p.querySelector(".who").textContent = nm(c);
      p.querySelector(".port").textContent = portOf(c);
      var hint = armed != null ? "Show " + nm(armed) + " here" : pickSide === side ? "Now choose a machine" : "";
      p.querySelector(".hint").textContent = hint;
      p.classList.toggle("target", armed != null);
      p.classList.toggle("aim", armed != null && aim === side);
      p.classList.toggle("picking", pickSide === side);
      p.setAttribute("aria-label", label + ": " + nm(c) + (hint ? ". " + hint : ""));
    });
    seam.hidden = pip && L() === R();
    seam.setAttribute("aria-label", pip ? "Swap the main picture and the inset." : full ? "Split the screen. Drag left, or use the arrow keys."
      : L() === R() ? "Both halves show " + nm(L()) + ". Drag or use the arrow keys to resize."
      : "Swap sides. Drag, or use the arrow keys, to change the proportion.");
    stopBtns.forEach(function (b, i) {
      var k = STOPS[i].k;
      b.setAttribute("aria-pressed", String(k === l));
      b.disabled = k === "rwide" && (!two() || pip);
    });
    var kb = ES() ? holder("keyboard") : keyboardOwner(), ms = ES() ? holder("mouse") : null;
    var has = function (code) {
      return kb === code && ms === code ? ", has the keyboard and mouse" : kb === code ? ", has the keyboard" : ms === code ? ", has the mouse" : "";
    };
    chips.forEach(function (b) {
      var code = +b.dataset.code;
      var where = L() === code ? (full ? "full" : "left") : (!full && R() === code ? "right" : null);
      var cells = b.querySelectorAll(".loc i");
      cells[0].parentNode.classList.toggle("pip", pip);
      cells[0].className = (where === "left" || where === "full") ? "on" : "";
      cells[1].className = (where === "right" || where === "full") ? "on" : "";
      b.querySelector(".n").textContent = nm(code);
      b.querySelector(".p").textContent = portOf(code);   /* nothing when it is already the name */
      b.classList.toggle("haskb", kb === code);
      b.classList.toggle("hasms", ms === code);
      b.classList.toggle("target", pickSide != null);
      b.setAttribute("aria-pressed", String(armed === code));
      b.setAttribute("aria-label", nm(code) + ", " + (where === "full" ? "full screen" : where ? "on the " + spot(where) : "off screen")
        + has(code) + ". Drag it onto the screen, or select it and then choose where.");
    });
  }

  /* ======================================================================
     Settings, built from the core's groups
     ====================================================================== */
  var SECTIONS = [
    {t: "Picture & sound", groups: ["sound", "image", "color"]},
    {t: "Monitor",         groups: ["kvm", "pip", "power", "advanced", "info"]}
  ];
  var FOLDED = {color: 1, advanced: 1, info: 1};
  var TITLES = {info: "About this monitor"};
  var HEADLINE = {brightness: "tall", volume: "tall", contrast: "wide"};
  var CHANNEL = {red: 1, green: 1, blue: 1};

  function level(c, kind) {
    var key = c.key, max = c.max || 100, id = "lv-" + key;
    var t = el("div", "level " + kind);
    var fill = el("span", "lvl"); fill.setAttribute("aria-hidden", "true");
    var lab = el("label", "lt", c.name); lab.htmlFor = id;
    var big = el("span", "big");
    var r = el("input"); r.type = "range"; r.id = id; r.min = 0; r.max = max;
    t.appendChild(fill); t.appendChild(lab); t.appendChild(big); t.appendChild(r);
    function show(v) {
      t.style.setProperty("--pct", v == null ? 0 : v / max * 100);
      big.textContent = v == null ? "—" : v;
      if (v != null) r.value = v;
    }
    /* written once, on release: every write is a round trip on a slow bus */
    function commit(v) { if (C[key] && v !== C[key].value) command(key, v, gRange(key, v)); }
    var st = null, vertical = kind.indexOf("tall") >= 0;
    t.addEventListener("pointerdown", function (e) {
      if (e.button !== 0 || st || !C[key] || C[key].value == null) return;
      st = {id: e.pointerId, x: e.clientX, y: e.clientY, v: +r.value, moved: false};
      t.setPointerCapture(e.pointerId);
    });
    t.addEventListener("pointermove", function (e) {
      if (!st || e.pointerId !== st.id) return;
      var box = t.getBoundingClientRect();
      var px = vertical ? st.y - e.clientY : e.clientX - st.x;
      if (!st.moved && Math.abs(px) < 4) return;
      st.moved = true; t.classList.add("live");
      show(Math.round(Math.max(0, Math.min(max, st.v + px / (vertical ? box.height : box.width) * max))));
    });
    t.addEventListener("pointerup", function (e) {
      if (!st || e.pointerId !== st.id) return;
      var s = st; st = null; t.classList.remove("live");
      if (s.moved) commit(+r.value); else r.focus({preventScroll: true});
    });
    t.addEventListener("pointercancel", function () { if (st) { st = null; t.classList.remove("live"); show(C[key] && C[key].value); } });
    r.addEventListener("input", function () { show(+r.value); });
    r.addEventListener("change", function () { commit(+r.value); });
    paints.push(function () { if (!t.classList.contains("live") && C[key]) show(C[key].value); });
    return t;
  }
  function enumRow(c) {
    var key = c.key, w = el("div", "set"), line = el("div", "line");
    line.appendChild(el("span", null, c.name));
    var val = el("span", "val"); line.appendChild(val); w.appendChild(line);
    var box = el("div", "chips"); box.setAttribute("role", "group"); box.setAttribute("aria-label", c.name);
    var bs = (c.options || []).map(function (o) {
      var b = el("button", "chip"); b.type = "button";
      b.appendChild(el("span", "t", o.txt));
      if (o.sub) b.appendChild(el("span", "s", o.sub));
      b.onclick = function () { if (!active(C[key], o)) command(key, o.val, gEnum(key, o.val)); };
      box.appendChild(b);
      return {b: b, o: o};
    });
    w.appendChild(box);
    paints.push(function () {
      var cur = C[key]; if (!cur) return;
      val.textContent = cur.text;
      bs.forEach(function (x) { x.b.setAttribute("aria-pressed", String(active(cur, x.o))); });
      if (key === "inset_size") paintSizes(cur, bs, val);
    });
    return w;
  }
  /* A size is a width; what it comes to depends on the shape. Wide ones that
     the panel's height cuts down to the same thing are shown once. */
  function paintSizes(cur, bs, val) {
    var shape = C.inset_shape, sizes = null, seen = {};
    ((shape && shape.options) || []).forEach(function (o) { if (active(shape, o)) sizes = o.sizes; });
    bs.forEach(function (x) {
      var t = sizes ? sizes[x.o.val].join(" × ") : x.o.txt;
      x.b.querySelector(".t").textContent = t;
      x.b.hidden = !!seen[t]; seen[t] = 1;
      if (active(cur, x.o)) val.textContent = t;
    });
  }
  function actionRow(c) {
    var key = c.key, w = el("div", "set"), line = el("div", "line");
    line.appendChild(el("span", null, c.name));
    var val = el("span", "val"); line.appendChild(val);
    var b = el("button", "act", c.name); b.type = "button";
    b.onclick = function () { command(key, C[key].write_value); };
    line.appendChild(b); w.appendChild(line);
    paints.push(function () { if (C[key]) val.textContent = C[key].text; });
    return w;
  }
  /* The KVM switch toggles; shown as the two places the peripherals can be,
     named after the machine on each port once that has been declared. */
  function keyboardRow(c) {
    var w = el("div", "set"), line = el("div", "line");
    line.appendChild(el("span", null, "Keyboard, mouse and webcam"));
    w.appendChild(line);
    var box = el("div", "chips"); box.setAttribute("role", "group"); box.setAttribute("aria-label", "Keyboard, mouse and webcam");
    var bs = UPS.map(function (u) {
      var b = el("button", "chip"); b.type = "button";
      var t = el("span", "t"), s = el("span", "s");
      b.appendChild(t); b.appendChild(s);
      b.onclick = function () {
        if (C.kvm_switch.value === u.value) return;
        command("kvm_switch", C.kvm_switch.write_value, gValue("kvm_switch", u.value));
        say("Keyboard and mouse on " + (u.owner != null ? nm(u.owner) : u.port) + ".");
      };
      box.appendChild(b);
      return {b: b, t: t, s: s, value: u.value};
    });
    w.appendChild(box);
    var note = el("p", "note-s"); w.appendChild(note);
    paints.push(function () {
      bs.forEach(function (x) {
        var u = UPS.filter(function (y) { return y.value === x.value; })[0] || {};
        x.t.textContent = u.owner != null ? nm(u.owner) : u.port;
        x.s.textContent = u.owner != null ? u.port + " port" : "upstream port";
        x.b.setAttribute("aria-pressed", String(C.kvm_switch && C.kvm_switch.value === x.value));
      });
      var named = UPS.some(function (u) { return u.owner != null; });
      note.innerHTML = "";
      if (named) note.textContent = "In full screen they follow the machine on screen, if it is one of these.";
      else note.innerHTML = "Name the machine on each port with <code>r45w alias usb-b &lt;machine&gt;</code>.";
    });
    return w;
  }
  function card(title) { var c = el("div", "card"); c.appendChild(el("h3", null, title)); c.body = c; return c; }
  function fold(title, leadKey) {
    var d = el("details", "card"), s = el("summary", null, title);
    if (leadKey) {
      var lead = el("span", "lead"); s.appendChild(lead);
      paints.push(function () { lead.textContent = C[leadKey] ? C[leadKey].text : ""; });
    }
    d.appendChild(s); d.body = el("div", "cbody"); d.appendChild(d.body);
    return d;
  }

  function buildSettings() {
    var P = panels[1]; P.textContent = "";
    var groups = S.groups.filter(function (g) { return g[0] !== "layout"; });
    var sections = SECTIONS.map(function (s) { return {t: s.t, groups: s.groups.slice()}; });
    groups.forEach(function (g) {      /* a group the panel has not heard of goes last, folded */
      var known = sections.some(function (s) { return s.groups.indexOf(g[0]) >= 0; });
      if (!known) { sections[sections.length - 1].groups.push(g[0]); FOLDED[g[0]] = 1; }
    });
    var wraps = [];
    sections.forEach(function (sec, si) {
      var W = el("div", "sec"); wraps.push(W); P.appendChild(W);     /* a column of its own when wide */
      W.appendChild(el("h2", "sec-h", sec.t));
      var inSection = S.controls.filter(function (c) { return sec.groups.indexOf(c.group) >= 0; });
      var head = si === 0 ? inSection.filter(function (c) { return HEADLINE[c.key] && c.type === "range" && c.writable; }) : [];
      if (head.length) {
        var lv = el("div", "levels");
        Object.keys(HEADLINE).forEach(function (k) {
          var c = head.filter(function (x) { return x.key === k; })[0];
          if (c) lv.appendChild(level(c, HEADLINE[k]));
        });
        W.appendChild(lv);
      }
      sec.groups.forEach(function (gk) {
        var g = groups.filter(function (x) { return x[0] === gk; })[0];
        if (!g) return;
        var list = S.controls.filter(function (c) { return c.group === gk && head.indexOf(c) < 0; });
        if (!list.length) return;
        var title = TITLES[gk] || g[1];
        var box = FOLDED[gk] ? fold(title, g[2]) : card(title);
        var facts = null;
        list.forEach(function (c) {
          if (c.key === "kvm_switch") box.body.appendChild(keyboardRow(c));
          else if (!c.writable || c.type === "info") {
            if (!facts) { facts = el("dl", "facts"); box.body.appendChild(facts); }
            var dt = el("dt", null, c.name), dd = el("dd");
            facts.appendChild(dt); facts.appendChild(dd);
            paints.push(function () { if (C[c.key]) dd.textContent = C[c.key].text; });
          }
          else if (c.type === "range") box.body.appendChild(level(c, CHANNEL[c.key] ? "compact " + c.key : "compact"));
          else if (c.type === "enum") box.body.appendChild(enumRow(c));
          else if (c.type === "action") box.body.appendChild(actionRow(c));
        });
        if (gk === "pip") {                  /* the monitor only takes these while in PIP */
          var only = el("p", "note-s", "Available while the screen is in PIP.");
          box.body.appendChild(only);
          paints.push(function () {
            var on = layout() === "pip"; only.hidden = on;
            box.querySelectorAll("button").forEach(function (b) { b.disabled = !on; });
          });
        }
        W.appendChild(box);
      });
    });
    if (ES()) wraps[wraps.length - 1].appendChild(agentsCard());
    if (S.board) wraps[wraps.length - 1].appendChild(boardCard());
  }

  /* Only the wifi board sends this; the web service on a computer does not. */
  function duration(sec) {
    var d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60);
    if (d) return d + " d " + h + " h";
    if (h) return h + " h " + m + " min";
    return m ? m + " min" : sec + " s";
  }
  function signal(dbm) { return dbm >= -60 ? "good" : dbm >= -70 ? "fair" : "weak"; }
  var BOARD = [
    ["Wi-Fi signal", function (b) { return b.signal + " dBm · " + signal(b.signal); }],
    ["Wi-Fi drops", function (b) { return (b.drops || "none") + " since start"; }],
    ["On for", function (b) { return duration(b.uptime); }],
    ["Started by", function (b) { return b.start; }],
    ["Monitor read", function () { return S.age == null ? "not yet" : Math.round(S.age / 1000) + " s ago"; }],
    ["Free memory", function (b) { return (b.memory / 1024).toFixed(1) + " KB"; }],
    ["Address", function (b) { return b.address + (b.fixed ? " · fixed" : " · from the router"); }],
    ["Firmware", function (b) { return b.version.replace(/\+$/, ", modified"); }]
  ];
  function boardCard() {
    var box = fold("About this board"), lead = el("span", "lead"), facts = el("dl", "facts board");
    box.querySelector("summary").appendChild(lead);
    box.body.appendChild(facts);
    BOARD.forEach(function (row) {
      var dd = el("dd");
      facts.appendChild(el("dt", null, row[0])); facts.appendChild(dd);
      paints.push(function () { if (S.board) dd.textContent = row[1](S.board); });
    });
    paints.push(function () { if (S.board) lead.textContent = "Wi-Fi " + signal(S.board.signal); });
    return box;
  }

  /* One row per machine set up for Easy-Switch: is its agent running. */
  function agentsCard() {
    var box = fold("Keyboard and mouse agents"), lead = el("span", "lead"), facts = el("dl", "facts board");
    box.querySelector("summary").appendChild(lead);
    box.body.appendChild(facts);
    box.body.appendChild(el("p", "note-s", "An agent on each machine moves the Logitech keyboard and mouse along with the screen. They still go to a machine on screen whose agent is not running: an asleep one wakes when you touch them; from one that is off, only their own buttons bring them back."));
    var rows = ES().channels.map(function (c, i) {
      var dd = el("dd");
      facts.appendChild(el("dt", null, c.input >= 0 ? nm(c.input) : "Channel " + (i + 1)));
      facts.appendChild(dd);
      return dd;
    });
    paints.push(function () {
      var e = ES(); if (!e) return;
      var n = 0;
      e.channels.forEach(function (c, i) {
        if (c.alive) n++;
        var what = [];
        if (e.keyboard === i + 1) what.push("keyboard");
        if (e.mouse === i + 1) what.push("mouse");
        rows[i].textContent = (c.alive ? "running" : "not running") + (what.length ? " · has the " + what.join(" and ") : "");
      });
      lead.textContent = n + " of " + e.channels.length + " running";
    });
    return box;
  }

  poll(0);
})();
