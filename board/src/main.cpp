// The R45W panel on a NodeMCU wired to a spare HDMI input of the monitor, so no
// computer has to be on. Same interface and same API as service/ddc-web.py.
//
// The control table, the interface and the passwords come from generate.py. The
// behaviour here follows lib/r45w.py: the reasons behind the odd steps are
// explained there and in REGISTERS.md.
//
// Only loop() talks to the monitor. Every wait goes through rest(), which keeps
// serving pages; the page handlers only read the cached state and queue changes.
#include <Arduino.h>
#include <ArduinoOTA.h>
#include <ESP8266WebServer.h>
#include <ESP8266WiFi.h>
#include <ESP8266mDNS.h>
#include <WiFiManager.h>
#include <Wire.h>
#include <lwip/igmp.h>
#include <lwip/netif.h>

const int NONE = -1;

enum Read : uint8_t { R_REGISTER, R_INDEX, R_LAYOUT, R_INSET, R_INSET_SHAPE, R_INSET_SIZE };
enum Field : uint8_t { F_VAL, F_SH, F_SL };
enum Write : uint8_t { W_NONE, W_BYTE, W_HIGH, W_WORD, W_INDEX, W_LAYOUT, W_WINDOW_SL, W_WINDOW_SH,
                       W_INSET_SPOT, W_INSET_SHAPE, W_INSET_SIZE };
enum Text : uint8_t { T_HEX, T_NUMBER, T_HERTZ, T_WATTS, T_SPOT };

struct Label { int value; const char *text; };
struct Control {
  const char *key, *name;
  PGM_P json;                 // everything about it that never changes
  Read read; uint8_t from; Field field;
  Write write; uint8_t to;
  bool slow;                  // recomposes the picture: wait for it to settle
  const Label *labels; uint8_t labelCount; Text otherwise;
  const uint16_t *valid; uint16_t validCount;   // no list: 0 to validCount - 1
};
struct Asset { const char *path, *type, *cache; const uint8_t *data; size_t size; bool zipped; };

#include "generated.h"

const char NAME[] = "r45w";
const uint8_t DDC = 0x37, SDA_PIN = 4, SCL_PIN = 5;     // D2, D1
const unsigned long POLL = 10000, CLIENT_WINDOW = 60000;

struct State { int v[COUNT]; int box[4]; };             // box: x, y, width, height
State now;
int pending[COUNT];
int applying = NONE;
const char *problem = nullptr;                          // what went wrong...
int problemWith = NONE;                                 // ...and with which control
unsigned long clientAt = 0, polledAt = 0, readAt = 0;
bool clientSeen = false, readEver = false, wantFresh = false;

ESP8266WebServer server(80);

// ------------------------------------------------------------ board health --

int wifiDrops = 0;
WiFiEventHandler onDrop;                                // kept, or it stops counting

// millis() wraps after 49 days; this does not, as long as it is called more
// often than that.
uint64_t upMs() {
  static uint32_t last = 0, wraps = 0;
  const uint32_t ms = millis();
  if (ms < last) wraps++;
  last = ms;
  return (uint64_t)wraps << 32 | ms;
}

const char *startReason() {
  switch (ESP.getResetInfoPtr()->reason) {
    case REASON_DEFAULT_RST:      return "Power on";
    case REASON_EXT_SYS_RST:      return "Reset button";
    case REASON_SOFT_RESTART:     return "Update or wifi setup";
    case REASON_EXCEPTION_RST:    return "A crash";
    case REASON_SOFT_WDT_RST:
    case REASON_WDT_RST:          return "A freeze";
    case REASON_DEEP_SLEEP_AWAKE: return "Wake from sleep";
    default:                      return "Unknown";
  }
}

String boardJson() {
  String j = "{\"signal\":" + String(WiFi.RSSI());
  j += ",\"uptime\":" + String((uint32_t)(upMs() / 1000));
  j += ",\"start\":\"" + String(startReason()) + "\"";
  j += ",\"drops\":" + String(wifiDrops);
  j += ",\"memory\":" + String(ESP.getFreeHeap());
  j += ",\"address\":\"" + WiFi.localIP().toString() + "\"";
#ifdef FIXED_ADDRESS
  j += ",\"fixed\":true";
#else
  j += ",\"fixed\":false";
#endif
  return j + ",\"version\":\"" VERSION "\"}";
}

// Many routers forget after a few minutes that the board wants the messages
// r45w.local depends on, and never ask again. So keep telling them.
void stayFindable() {
  static unsigned long at = 0;
  if (millis() - at < 60000) return;
  at = millis();
  for (netif *n = netif_list; n; n = n->next)
    if (netif_is_up(n) && n->flags & NETIF_FLAG_IGMP) igmp_report_groups(n);
  MDNS.announce();
}

void rest(unsigned long ms) {
  const unsigned long start = millis();
  do {
    server.handleClient();
    if (applying == NONE) ArduinoOTA.handle();          // never cut a change in half
    else MDNS.update();
    stayFindable();
    upMs();
    delay(1);
  } while (millis() - start < ms);
}

bool anyPending() {
  for (int p : pending) if (p != NONE) return true;
  return false;
}

// ------------------------------------------------------- keyboard and mouse --
// The Logitech keyboard and mouse change machine through Easy-Switch channels
// 1-3, and only the machine holding a device can send it elsewhere. So a small
// agent runs on each machine (agent/r45w-agent.py): every second it says here
// which channel each device it sees is on, and it sends its devices on when the
// order changes. The board decides where they go: along with the screen when
// the machine holding them leaves it, and on request to the other machine on
// screen. Only machines on screen are chosen, even with their agent silent: an
// asleep one wakes when they arrive and are touched. One that is off shows no
// picture, and its devices stay there until someone presses their buttons.

const unsigned long ALIVE = 5000, MOVE_WAIT = 4000, SETTLED = 10000;
unsigned long beatAt[3];
bool beaten[3] = {false, false, false};
int want = NONE;                                        // channel, 1-3
int seen[2] = {NONE, NONE};                             // keyboard, mouse: last channel reported
unsigned long seenAt[2];
uint32_t order = 0;                                     // changes with every order; set at start
unsigned long orderedAt = 0;
bool ordered = false;
int kvmAfter = NONE;                                    // upstream port to select once they moved
long screenSig = NONE;

bool alive(int ch) { return ch >= 1 && ch <= 3 && beaten[ch - 1] && millis() - beatAt[ch - 1] < ALIVE; }
bool moving() { return ordered && millis() - orderedAt < SETTLED; }

int channelOf(int input) {
  for (int i = 0; i < 3; i++) if (input != NONE && EASY_INPUT[i] == input) return i + 1;
  return NONE;
}

// A device asleep, or on a machine whose agent is silent, is reported by no
// one: then the last order is the best guess, not the last report.
bool fresh(int k) { return seen[k] != NONE && millis() - seenAt[k] < ALIVE; }
int known(int k) { return fresh(k) ? seen[k] : want; }

// Where they are now: the order while they move, else where the keyboard is.
int where() { return moving() ? want : known(0) != NONE ? known(0) : known(1); }

void sendDevices(int ch) {
  want = ch;
  order++;
  orderedAt = millis();
  ordered = true;
  // Their receiver hangs off the monitor's USB hub: the hub must go there too.
  // Last, once they have moved, since a KVM switch may restart this board.
  const int up = EASY_UPSTREAM[ch - 1];
  kvmAfter = up != NONE && now.v[C_KVM_SWITCH] != up ? up : NONE;
}

// The machines on screen that take the devices, left first.
int onScreen(int out[2]) {
  const int mode = now.v[C_MODE];
  if (mode == NONE) return 0;
  const int inputs[2] = {now.v[C_LEFT], mode == 0 ? NONE : now.v[C_RIGHT]};
  int n = 0;
  for (int in : inputs) {
    const int ch = channelOf(in);
    if (ch != NONE && (n == 0 || out[0] != ch)) out[n++] = ch;
  }
  return n;
}

// To the other machine on screen; with one on screen, to that one.
int toggleDevices() {
  int on[2];
  const int n = onScreen(on);
  if (!n) return NONE;
  const int to = n == 2 && where() == on[0] ? on[1] : on[0];
  if (to != where() || known(0) != to || known(1) != to) sendDevices(to);
  return to;
}

// The machine shown on each half, left first; NONE where there is none.
void shown(int out[2]) {
  out[0] = channelOf(now.v[C_LEFT]);
  out[1] = now.v[C_MODE] == 0 ? NONE : channelOf(now.v[C_RIGHT]);
}

// When the screen changes and the machine holding them leaves it, they go to
// the machine that took its place, else to another one on screen. In full
// screen they go to the machine shown, as the KVM does. Only on a change:
// someone may have moved them by hand since, and devices already off screen
// stay where they are unless the screen goes full.
int shownBefore[2] = {NONE, NONE};
bool bootFollow = false;

void followScreen() {
  if (now.v[C_MODE] == NONE) return;
  const long sig = (long)now.v[C_MODE] << 16 | (now.v[C_LEFT] & 0xFF) << 8 | (now.v[C_RIGHT] & 0xFF);
  if (sig == screenSig) return;
  const bool first = screenSig == NONE;
  screenSig = sig;
  const int before[2] = {shownBefore[0], shownBefore[1]};
  shown(shownBefore);
  if (first) { bootFollow = now.v[C_MODE] == 0; return; }
  const int at = where();
  if (at == NONE || at == shownBefore[0] || at == shownBefore[1]) return;
  const int half = before[0] == at ? 0 : before[1] == at ? 1 : NONE;
  if (half == NONE && now.v[C_MODE] != 0) return;
  const int next[3] = {half == NONE ? NONE : shownBefore[half], shownBefore[0], shownBefore[1]};
  for (int ch : next)
    if (ch != NONE) { sendDevices(ch); return; }
}

// In full screen a KVM switch also changes the picture, and it restarts this
// board, so the change is never seen as one. Once started in full screen, then,
// the first fresh report of where they are sends them to the machine shown.
void followAfterStart() {
  if (!bootFollow) return;
  if (ordered || now.v[C_MODE] != 0 || millis() > 30000) { bootFollow = false; return; }
  const int at = fresh(0) ? seen[0] : fresh(1) ? seen[1] : NONE;
  if (at == NONE) return;
  bootFollow = false;
  const int ch = channelOf(now.v[C_LEFT]);
  if (ch != NONE && ch != at) sendDevices(ch);
}

// The half a machine fills, for its agent's hot zone at the seam: only in PBP,
// with a different machine on each side.
const char *sideOf(int ch) {
  if (now.v[C_MODE] == NONE || now.v[C_MODE] < 0x200) return "";
  const int l = channelOf(now.v[C_LEFT]), r = channelOf(now.v[C_RIGHT]);
  if (l == r) return "";
  return l == ch ? "left" : r == ch ? "right" : "";
}

void moveKvm() {
  if (kvmAfter == NONE) return;
  if ((seen[0] != want || seen[1] != want) && millis() - orderedAt < MOVE_WAIT) return;
  pending[C_KVM_SWITCH] = kvmAfter;
  kvmAfter = NONE;
}

String easySwitchJson() {
  String j = "{\"want\":" + String(want) + ",\"keyboard\":" + String(known(0)) +
             ",\"mouse\":" + String(known(1)) + ",\"channels\":[";
  for (int i = 0; i < 3; i++)
    j += String(i ? "," : "") + "{\"input\":" + String(EASY_INPUT[i]) + ",\"alive\":" + (alive(i + 1) ? "true" : "false") + "}";
  return j + "]}";
}

// ------------------------------------------------------------------ DDC/CI --

bool ask(uint8_t reg, int &value) {
  const uint8_t msg[] = {0x51, 0x82, 0x01, reg, uint8_t(0x6E ^ 0x51 ^ 0x82 ^ 0x01 ^ reg)};
  Wire.beginTransmission(DDC);
  Wire.write(msg, sizeof msg);
  if (Wire.endTransmission()) return false;
  delay(50);                  // not rest(): a page served here could delay the answer
  uint8_t r[11], sum = 0x50;
  if (Wire.requestFrom(DDC, uint8_t(11)) != 11) return false;
  for (uint8_t &b : r) b = Wire.read();
  for (int i = 0; i < 10; i++) sum ^= r[i];
  if (sum != r[10] || r[2] != 0x02 || r[4] != reg) return false;
  value = r[3] ? NONE : r[8] << 8 | r[9];               // r[3]: not supported
  return true;
}

int get(uint8_t reg) {
  int value = NONE;
  for (int i = 0; i < 3; i++) {
    const bool ok = ask(reg, value);
    rest(ok ? 15 : 60);
    if (ok) return value;
  }
  return NONE;
}

bool set(uint8_t reg, uint16_t value) {
  uint8_t msg[] = {0x51, 0x84, 0x03, reg, uint8_t(value >> 8), uint8_t(value), 0x6E};
  for (int i = 0; i < 6; i++) msg[6] ^= msg[i];
  for (int i = 0; i < 3; i++) {
    Wire.beginTransmission(DDC);
    Wire.write(msg, sizeof msg);
    const bool ok = Wire.endTransmission() == 0;
    rest(60);
    if (ok) return true;
  }
  return false;
}

// Index into 0xF8, value in 0xF7. Two matching reads: too soon after the index,
// 0xF7 still holds the previous one's value.
int getIndexed(uint8_t index) {
  int before = NONE;
  for (int i = 0; i < 3; i++) {
    set(0xF8, index);
    rest(400);
    const int value = get(0xF7);
    if (value != NONE && value == before) return value;
    before = value;
    rest(400);
  }
  return before;
}

// ------------------------------------------------------------------- state --

int pick(int raw, Field f) {
  return raw == NONE ? NONE : f == F_SH ? raw >> 8 : f == F_SL ? raw & 0xFF : raw;
}

bool readInset(int box[4]) {
  int edge[4];
  for (int i = 0; i < 4; i++) if ((edge[i] = get(0x95 + i)) == NONE) return false;
  box[0] = edge[0]; box[1] = edge[1];
  box[2] = edge[2] - edge[0]; box[3] = edge[3] - edge[1];
  return box[2] > 0 && box[3] > 0;
}

void insetSize(int a, int b, int width, int size[2]) {
  size[0] = min(width, PANEL_H * a / b);
  size[1] = max(360, size[0] * b / a);
}

// NONE for a shape or size the controls do not offer.
void describeInset(const int box[4], int &spot, int &shape, int &width) {
  const int freeW = PANEL_W - box[2], freeH = PANEL_H - box[3];
  const int across = freeW > 0 ? (100 * box[0] + freeW / 2) / freeW : 0;
  const int down = freeH > 0 ? (100 * box[1] + freeH / 2) / freeH : 0;
  spot = constrain(down, 0, 100) * SPOT + constrain(across, 0, 100);
  shape = width = NONE;
  for (auto &s : SHAPES) {
    if (fabsf(float(box[2] * s[1]) / (box[3] * s[0]) - 1) >= 0.03f) continue;
    shape = s[0] * 100 + s[1];
    width = NONE;
    for (int w : WIDTHS) {
      int size[2];
      insetSize(s[0], s[1], w, size);
      if (abs(size[0] - box[2]) < 16) { width = w; break; }
    }
  }
}

enum Outcome { DONE, SILENT, INTERRUPTED };

// Reads everything but the indexed values. Those carry over, and so does any
// register that fails to answer this once.
Outcome look(State &s, bool interruptible) {
  int raw[BULK_COUNT];
  for (int i = 0; i < BULK_COUNT; i++) {
    if (interruptible && anyPending()) return INTERRUPTED;
    raw[i] = get(BULK[i]);
    if (raw[i] == NONE && i < 3) return SILENT;
  }
  const int f4 = raw[0] >> 8, mode = f4 < 2 ? f4 : 0x200 | raw[2] >> 8;
  int spot = NONE, shape = NONE, width = NONE;
  s = now;
  for (int &b : s.box) b = NONE;
  int box[4];
  if (mode == 1 && readInset(box)) {
    memcpy(s.box, box, sizeof box);
    describeInset(box, spot, shape, width);
  }
  for (int i = 0; i < COUNT; i++) {
    const Control &c = CONTROLS[i];
    switch (c.read) {
      case R_INDEX: break;
      case R_LAYOUT: s.v[i] = mode; break;
      case R_INSET: s.v[i] = spot; break;
      case R_INSET_SHAPE: s.v[i] = shape; break;
      case R_INSET_SIZE: s.v[i] = width; break;
      case R_REGISTER:
        for (int j = 0; j < BULK_COUNT; j++)
          if (BULK[j] == c.from && raw[j] != NONE) s.v[i] = pick(raw[j], c.field);
    }
  }
  if (mode == 0) s.v[C_RIGHT] = NONE;                   // one window: there is no right
  return DONE;
}

const char SILENT_TEXT[] = "monitor not responding (powered off or unplugged?)";

// The monitor goes quiet for a few seconds while it changes the picture, also
// when the joystick did it, so only a lasting silence is worth reporting.
int silences = 0;

void adopt(const State &s) {
  now = s;
  problem = nullptr;
  silences = 0;
  readAt = millis();
  readEver = true;
}

Outcome refresh(bool interruptible) {
  State s;
  const Outcome o = look(s, interruptible);
  if (o == DONE) adopt(s);
  if (o == SILENT && ++silences >= 5) { problem = SILENT_TEXT; problemWith = NONE; }
  return o;
}

// One indexed value per call, in turn: each takes over a second.
void refreshNextIndex() {
  static int at = 0;
  for (int i = 0; i < COUNT; i++) {
    at = (at + 1) % COUNT;
    if (CONTROLS[at].read != R_INDEX) continue;
    const int v = getIndexed(CONTROLS[at].from);
    if (v != NONE) now.v[at] = v;
    return;
  }
}

// Two identical reads in a row. The monitor stops answering while it recomposes.
void settle() {
  const unsigned long start = millis();
  State s, before;
  bool have = false;
  while (millis() - start < 25000) {
    const bool ok = look(s, false) == DONE;
    if (ok && have && !memcmp(&s, &before, sizeof s)) break;
    if (ok) before = s;
    have = ok;
    rest(300);
  }
  if (have) adopt(before);
  else { problem = SILENT_TEXT; problemWith = NONE; }
}

// ----------------------------------------------------------------- changes --

const char *enterPip() {
  for (int i = 0; i < 2; i++) {
    set(0xA5, PIP);
    rest(QUIET);
    const unsigned long start = millis();
    while (millis() - start < 12000) {
      rest(500);
      const int f4 = get(0xF4);
      if (f4 != NONE && f4 >> 8 == 1) return nullptr;
    }
  }
  return "the monitor did not enter PIP";
}

// 0x95/0x96 move the inset whole; 0x97/0x98 place its right and bottom edges.
// Every step has to leave a legal inset: grow after moving, shrink before.
const char *placeInset(int box[4], const int size[2], int spot) {
  const int goal[4] = {(PANEL_W - size[0]) * (spot % SPOT) / 100,
                       (PANEL_H - size[1]) * (spot / SPOT) / 100, size[0], size[1]};
  for (int round = 0; round < 2; round++) {
    for (int axis = 0; axis < 2; axis++) {
      const int at = box[axis], was = box[axis + 2], to = goal[axis], want = size[axis];
      const uint8_t move = 0x95 + axis, edge = 0x97 + axis;
      if (want < was) { set(edge, at + want); rest(400); }   // sent closer, they get lost
      if (at != to) { set(move, to); rest(400); }
      if (want > was) { set(edge, to + want); rest(400); }
    }
    int seen[4];
    if (!readInset(seen)) continue;
    memcpy(box, seen, sizeof seen);
    bool there = true;
    for (int i = 0; i < 4; i++) there = there && abs(goal[i] - box[i]) < 16;
    if (!there) continue;
    memcpy(now.box, box, sizeof now.box);
    describeInset(box, now.v[C_INSET], now.v[C_INSET_SHAPE], now.v[C_INSET_SIZE]);
    return nullptr;
  }
  return "the monitor did not place the inset there";
}

const char *changeInset(Write what, int value) {
  if (now.v[C_MODE] != 1) return "the inset can only be changed in PIP";
  int box[4], size[2], spot, shape, width;
  if (!readInset(box)) return "the monitor did not say where the inset is";
  describeInset(box, spot, shape, width);
  if (what == W_INSET_SPOT) {
    size[0] = box[2]; size[1] = box[3];
    spot = value;
  } else {
    if (what == W_INSET_SHAPE) shape = value; else width = value;
    if (shape == NONE) shape = 1609;
    insetSize(shape / 100, shape % 100, width == NONE ? 1280 : width, size);
  }
  return placeInset(box, size, spot);
}

const char *change(const Control &c, int value) {
  const char *refused = "the monitor did not take the change";
  switch (c.write) {
    case W_NONE: return "read only";
    case W_WINDOW_SL:
    case W_WINDOW_SH: {                                 // both windows share 0x60
      const int both = get(0x60);
      if (both == NONE) return refused;
      return set(0x60, c.write == W_WINDOW_SL ? (both & 0xFF00) | value : value << 8 | (both & 0xFF))
                 ? nullptr : refused;
    }
    case W_INSET_SPOT:
    case W_INSET_SHAPE:
    case W_INSET_SIZE: return changeInset(c.write, value);
    case W_LAYOUT: {
      if (value == PIP) return enterPip();
      const bool ok = set(c.to, value);
      rest(QUIET);
      return ok ? nullptr : refused;
    }
    case W_INDEX:
      if (!set(0xF8, c.to)) return refused;             // never write 0xF7 on a stale index
      rest(100);
      return set(0xF7, value) ? nullptr : refused;
    default: break;
  }
  if (!set(c.to, c.write == W_HIGH ? value << 8 : value)) return refused;
  if (c.slow) return nullptr;
  for (int i = 0; i < 3; i++) {
    if (pick(get(c.from), c.field) == value) return nullptr;
    rest(100);
  }
  return refused;
}

void applyPending(int i) {
  const Control &c = CONTROLS[i];
  const int value = pending[i];
  applying = i;
  pending[i] = NONE;
  const char *error = change(c, value);
  if (error) {
    refresh(false);
    problem = error;                                    // after: a good read clears it
    problemWith = i;
  } else if (c.read >= R_INSET) {
    problem = nullptr;                                  // placeInset() read it back
  } else if (c.slow) {
    settle();
    if (c.read == R_INDEX) {
      const int v = getIndexed(c.from);
      if (v != NONE) now.v[i] = v;
    }
  } else {
    now.v[i] = value;
    problem = nullptr;
  }
  applying = NONE;
}

// --------------------------------------------------------------------- web --

String chunk;
void out(const String &s) {
  chunk += s;
  if (chunk.length() > 1000) { server.sendContent(chunk); chunk = ""; }
}

String modeName(int mode) {
  return mode == 0 ? String("full") : mode == 1 ? String("pip") : "pbp-" + String(mode & 0xFF);
}

String textOf(int i) {
  const Control &c = CONTROLS[i];
  const int v = now.v[i];
  if (v == NONE) return "-";
  if (i == C_INSET_SIZE && now.box[2] != NONE) return String(now.box[2]) + "x" + now.box[3];
  for (int j = 0; j < c.labelCount; j++) if (c.labels[j].value == v) return c.labels[j].text;
  if (i == C_MODE) return modeName(v);
  char s[40];
  switch (c.otherwise) {
    case T_NUMBER: snprintf(s, sizeof s, "%d", v); break;
    case T_HERTZ: snprintf(s, sizeof s, "%d Hz", (v + 50) / 100); break;
    case T_WATTS: snprintf(s, sizeof s, "%d W", v); break;
    case T_SPOT: snprintf(s, sizeof s, "%d%% across, %d%% down", v % SPOT, v / SPOT); break;
    default: snprintf(s, sizeof s, "0x%04x", v);
  }
  return s;
}

// The name the request was sent to. Any site can point a name of its own at
// this address and then pass the Origin check in queueChange (DNS rebinding),
// so only the board's own names get an answer.
bool knownName() {
  String host = server.hostHeader();
  host.toLowerCase();
  if (host.endsWith(":80")) host.remove(host.length() - 3);
  if (host == WiFi.localIP().toString() || host == String(NAME) + ".local") return true;
  for (int i = 0; i < NAME_COUNT; i++) if (host == NAMES[i]) return true;
  return false;
}

void reply(int code, const String &json);

bool refused() {
  if (knownName()) return false;
  reply(403, "{\"error\":\"unknown name: add it to board/network.json\"}");
  return true;
}

// With ?fresh=1 the monitor is read right away instead of at the next poll;
// "age" tells when that has happened.
void sendState() {
  if (refused()) return;
  clientAt = millis();
  if (server.hasArg("fresh")) wantFresh = true;
  clientSeen = true;
  server.sendHeader("Cache-Control", "no-store");
  server.setContentLength(CONTENT_LENGTH_UNKNOWN);
  server.send(200, "application/json; charset=utf-8", "");
  chunk = "{\"controls\":[";
  for (int i = 0; i < COUNT; i++) {
    const int v = now.v[i];
    out(FPSTR(CONTROLS[i].json));
    out(v == NONE ? String("null") : i == C_MODE ? "\"" + modeName(v) + "\"" : String(v));
    out(",\"text\":\"" + textOf(i) + (i < COUNT - 1 ? "\"}," : "\"}"));
  }
  out(FPSTR(TAIL));
  if (now.box[2] == NONE) out(",\"inset\":null");
  else out(",\"inset\":[" + String(now.box[0]) + "," + now.box[1] + "," + now.box[2] + "," + now.box[3] + "]");
  const char *layout = now.v[C_MODE] == NONE ? "unknown" : "?";
  for (auto &l : LAYOUTS) if (l.value == now.v[C_MODE]) layout = l.text;
  out(String(",\"layout\":\"") + layout + "\",\"applying\":");
  out(applying == NONE ? String("null") : String("\"") + CONTROLS[applying].key + "\"");
  out(",\"inflight\":[");
  bool first = true;
  for (int i = 0; i < COUNT; i++) {
    if (pending[i] == NONE && applying != i) continue;
    out(String(first ? "\"" : ",\"") + CONTROLS[i].key + "\"");
    first = false;
  }
  out("],\"age\":" + (readEver ? String(millis() - readAt) : String("null")));
  out(",\"board\":" + boardJson() + ",\"easyswitch\":" + easySwitchJson() + ",\"error\":");
  if (!problem) out("null}");
  else out(String("\"") + (problemWith == NONE ? "" : String(CONTROLS[problemWith].name) + ": ") + problem + "\"}");
  server.sendContent(chunk);
  chunk = "";
  server.sendContent("");
}

void reply(int code, const String &json) {
  server.sendHeader("Cache-Control", "no-store");
  server.send(code, "application/json; charset=utf-8", json);
}

// POST /api/control/<key>/<value>
void queueChange(const String &path) {
  // Any web page open on this network could send a change; browsers say where
  // a request comes from, so only the panel's own page gets through.
  if (server.hasHeader("Origin") && server.header("Origin") != "http://" + server.hostHeader())
    return reply(403, "{\"error\":\"not from this panel\"}");
  const int slash = path.indexOf('/');
  const String key = path.substring(0, slash), text = path.substring(slash + 1);
  int i = 0;
  while (i < COUNT && key != CONTROLS[i].key) i++;
  if (slash < 0 || i == COUNT) return reply(400, "{\"error\":\"unknown control\"}");
  const Control &c = CONTROLS[i];
  if (c.write == W_NONE) return reply(400, "{\"error\":\"read-only control\"}");
  bool ok = text.length() > 0 && text.length() < 6;
  for (char ch : text) ok = ok && isDigit(ch);
  if (!ok) return reply(400, "{\"error\":\"value is not a number\"}");
  const int value = text.toInt();
  ok = !c.valid && value < c.validCount;
  for (int j = 0; c.valid && j < c.validCount; j++) ok = ok || c.valid[j] == value;
  if (!ok) return reply(400, "{\"error\":\"value not allowed\"}");
  pending[i] = value;
  reply(202, "{\"queued\":\"" + key + "\",\"value\":" + value + "}");
}

// An agent says it is alive and where it sees the devices, and hears the order.
void easySwitchBeat() {
  const int me = server.arg("me").toInt();
  if (me < 1 || me > 3) return reply(400, "{\"error\":\"me must be a channel, 1-3\"}");
  beatAt[me - 1] = millis();
  beaten[me - 1] = true;
  const int kb = server.arg("keyboard").toInt(), mouse = server.arg("mouse").toInt();
  if (kb >= 1 && kb <= 3) { seen[0] = kb; seenAt[0] = millis(); }
  if (mouse >= 1 && mouse <= 3) { seen[1] = mouse; seenAt[1] = millis(); }
  clientAt = millis();                                  // keep watching the screen for it
  clientSeen = true;
  // Once settled, follow where they really are: someone may have used their buttons.
  // Only from fresh reports: a stale one would undo an order to a sleeping machine.
  if (!moving() && fresh(0) && fresh(1) && seen[0] == seen[1]) want = seen[0];
  // Where each one was last reported: an agent owes the ones asleep on its machine.
  // The order's age: one missed while asleep is history, not an order.
  reply(200, "{\"want\":" + String(want) + ",\"order\":" + String(order) +
             ",\"age\":" + String(ordered ? millis() - orderedAt : 0xFFFFFFFFUL) +
             ",\"keyboard\":" + String(seen[0]) + ",\"mouse\":" + String(seen[1]) +
             ",\"side\":\"" + sideOf(me) + "\"}");
}

void route() {
  if (refused()) return;
  const String path = server.uri();
  if (server.method() == HTTP_POST && path.startsWith("/api/control/"))
    return queueChange(path.substring(13));
  if (server.method() == HTTP_POST && path.startsWith("/api/easyswitch/")) {
    if (server.hasHeader("Origin") && server.header("Origin") != "http://" + server.hostHeader())
      return reply(403, "{\"error\":\"not from this panel\"}");
    if (path == "/api/easyswitch/beat") return easySwitchBeat();
    if (path == "/api/easyswitch/toggle") {
      const int to = toggleDevices();
      if (to == NONE) return reply(409, "{\"error\":\"no machine on screen takes the keyboard and mouse\"}");
      return reply(202, "{\"want\":" + String(to) + "}");
    }
  }
  if (server.method() == HTTP_GET) {
    for (auto &f : FILES) {
      if (path != f.path) continue;
      server.sendHeader("Cache-Control", f.cache);
      server.sendHeader("X-Content-Type-Options", "nosniff");
      if (f.zipped) server.sendHeader("Content-Encoding", "gzip");
      return server.send_P(200, f.type, reinterpret_cast<PGM_P>(f.data), f.size);
    }
  }
  reply(404, "{\"error\":\"not found\"}");
}

// ------------------------------------------------------------------- start --

// Joins the saved wifi. Without one it opens its own network, named r45w,
// where a phone can choose the wifi; the router may just be booting, so it
// tries again after five minutes unless someone is connected. With
// network.json it takes that fixed address instead of asking the router.
// On its own so the portal's large object leaves the small stack afterwards.
__attribute__((noinline)) void joinWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.hostname(NAME);
  WiFiManager wm;
  wm.setDebugOutput(false);                             // it would print the wifi password
  wm.setHostname(NAME);
#ifdef FIXED_ADDRESS
  wm.setSTAStaticIPConfig(IPAddress(FIXED_ADDRESS), IPAddress(FIXED_GATEWAY),
                          IPAddress(FIXED_MASK), IPAddress(FIXED_GATEWAY));
#endif
  wm.setConnectTimeout(30);
  wm.setConfigPortalTimeout(300);
  wm.setAPClientCheck(true);
  wm.setAPCallback([](WiFiManager *) { Serial.println("\nSetup network open"); });
  if (!wm.autoConnect(NAME, SETUP_PASSWORD)) ESP.restart();
}

void setup() {
  for (int &v : now.v) v = NONE;
  for (int &b : now.box) b = NONE;
  for (int &p : pending) p = NONE;
  Serial.begin(115200);
  Wire.begin(SDA_PIN, SCL_PIN);
  Wire.setClock(50000);
  Wire.setClockStretchLimit(5000);

  order = ESP.random();                                 // so agents tell a restart from an order
  joinWifi();
  onDrop = WiFi.onStationModeDisconnected([](const WiFiEventStationModeDisconnected &) { wifiDrops++; });
  WiFi.setAutoReconnect(true);
  WiFi.setSleepMode(WIFI_NONE_SLEEP);                   // it is plugged in: answer at once

  ArduinoOTA.setHostname(NAME);
  ArduinoOTA.setPassword(UPDATE_PASSWORD);
  ArduinoOTA.begin();                                   // also announces r45w.local
  MDNS.addService("http", "tcp", 80);

  server.collectHeaders("Origin");
  server.on("/api/state", HTTP_GET, sendState);
  server.onNotFound(route);
  server.begin();
  Serial.printf("\nReady at http://%s/\n", WiFi.localIP().toString().c_str());

  wantFresh = refresh(true) != DONE;
  for (auto &c : CONTROLS) if (c.read == R_INDEX && !anyPending()) refreshNextIndex();
  polledAt = millis();
}

void loop() {
  rest(5);
  followScreen();
  followAfterStart();
  moveKvm();
  // Layout first: a source sent along with it belongs on the new layout.
  if (pending[C_MODE] != NONE) return applyPending(C_MODE);
  for (int i = 0; i < COUNT; i++) if (pending[i] != NONE) return applyPending(i);
  // The joystick changes things too, so keep looking while someone is watching.
  const bool due = clientSeen && millis() - clientAt < CLIENT_WINDOW && millis() - polledAt > POLL;
  if (due || wantFresh) {
    wantFresh = false;
    const Outcome o = refresh(true);
    if (due && o == DONE && !anyPending()) refreshNextIndex();
    if (due || o != DONE) polledAt = millis();
    if (o == INTERRUPTED) wantFresh = true;             // after the change, then
    if (o == SILENT) polledAt -= POLL - 2000;           // ask again soon
  }
}
