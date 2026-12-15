// Answers one D-Bus call on the session bus, org.r45w.Pointer.Get(connector):
// where the pointer is, which mouse buttons are down, and where the monitor on
// that connector (e.g. "DP-4") lies, all in the shell's logical pixels. The
// r45w agent asks a few times a second for its hot zone. Nothing else is read
// or kept, and nothing is sent anywhere.

import Gio from 'gi://Gio';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const IFACE = `
<node>
  <interface name="org.r45w.Pointer">
    <method name="Get">
      <arg type="s" direction="in" name="connector"/>
      <arg type="i" direction="out" name="x"/>
      <arg type="i" direction="out" name="y"/>
      <arg type="u" direction="out" name="mods"/>
      <arg type="i" direction="out" name="monitorX"/>
      <arg type="i" direction="out" name="monitorY"/>
      <arg type="i" direction="out" name="monitorWidth"/>
      <arg type="i" direction="out" name="monitorHeight"/>
    </method>
  </interface>
</node>`;

function monitorFor(connector) {
    let i = -1;
    try {
        if (connector)
            i = global.backend.get_monitor_manager().get_monitor_for_connector(connector);
    } catch (e) {
        i = -1;
    }
    const monitors = Main.layoutManager.monitors;
    if (i < 0 && monitors.length === 1)
        i = 0;
    return i >= 0 ? monitors[i] : null;
}

export default class R45wPointer extends Extension {
    enable() {
        this._object = Gio.DBusExportedObject.wrapJSObject(IFACE, {
            Get(connector) {
                const [x, y, mods] = global.get_pointer();
                const m = monitorFor(connector);
                return m ? [x, y, mods, m.x, m.y, m.width, m.height] : [x, y, mods, 0, 0, -1, -1];
            },
        });
        this._object.export(Gio.DBus.session, '/org/r45w/Pointer');
        this._name = Gio.bus_own_name_on_connection(Gio.DBus.session, 'org.r45w.Pointer',
            Gio.BusNameOwnerFlags.NONE, null, null);
    }

    disable() {
        Gio.bus_unown_name(this._name);
        this._object.unexport();
        this._object = null;
    }
}
