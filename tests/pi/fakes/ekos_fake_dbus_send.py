#!/usr/bin/env python3
"""Fake ``dbus-send`` for the adp_ekos tests.

Reads the reply state from the JSON file named by ``EKOS_DBUS_STATE`` (re-read on every call, so a
test can change the state between calls) and appends one JSON line per call to ``EKOS_DBUS_LOG``.

State shape::

    {"name_owner": true,
     "errors": {"setProfile": "message"},
     "delays": {"connectDevices": 5.0},          (seconds before answering: a stuck KStars)
     "ekos": {"getProfiles": {"kind": "array_string", "value": ["ADP Platform"]},
              "setProfile": {"kind": "boolean", "value": true},
              "start": {"kind": "void"},
              "properties": {"ekosStatus": {"kind": "int32", "value": 2}}},
     "capture": {"getSequenceQueueStatus": {"kind": "string", "value": "Running"}}}

A capture entry (or property) may add ``"before_start"`` and ``"after_stop"``: the value it answers
with until the first ``Capture.start`` and after a ``Capture.stop`` (read from the call log). The
real queue is empty or idle until something starts it.

Kinds: void, boolean, string, int32, uint32, double, array_string.
"""
from __future__ import annotations

import json
import os
import sys


def render(kind: str, value) -> str:
    if kind == "boolean":
        return f"boolean {'true' if value else 'false'}"
    if kind == "string":
        return f'string "{value}"'
    if kind in ("int32", "uint32", "int64", "uint64", "byte"):
        return f"{kind} {int(value)}"
    if kind == "double":
        return f"double {value}"
    if kind == "array_string":
        lines = ["array ["]
        for item in value or []:
            lines.append(f'      string "{item}"')
        lines.append("   ]")
        return "\n   ".join(lines)
    raise SystemExit(f"fake-dbus-send: unsupported kind {kind!r}")


def current(entry: dict, log_path: str | None):
    """The entry's value now, following the last Capture start/stop in the call log."""
    if "before_start" not in entry:
        return entry.get("value")
    last = None
    if log_path and os.path.exists(log_path):
        with open(log_path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    method = json.loads(line)["method"]
                except (ValueError, KeyError):
                    continue                    # another process is still appending this line
                if method.endswith((".Capture.start", ".Capture.stop")):
                    last = method.rpartition(".")[2]
    if last is None:
        return entry["before_start"]
    return entry["value"] if last == "start" else entry.get("after_stop", entry["before_start"])


def main(argv) -> int:
    state_path = os.environ.get("EKOS_DBUS_STATE")
    log_path = os.environ.get("EKOS_DBUS_LOG")
    state: dict = {}
    if state_path and os.path.exists(state_path):
        with open(state_path, encoding="utf-8") as handle:
            state = json.load(handle)
    dest = None
    positional = []
    for arg in argv[1:]:
        if arg.startswith("--dest="):
            dest = arg.split("=", 1)[1]
        elif arg in ("--print-reply", "--reply-timeout=25000"):
            continue
        else:
            positional.append(arg)
    if len(positional) < 2:
        print("fake-dbus-send: usage: dbus-send [--print-reply] --dest=NAME OBJECT METHOD [ARGS]",
              file=sys.stderr)
        return 2
    obj, method = positional[0], positional[1]
    args = positional[2:]
    if log_path:
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"dest": dest, "object": obj, "method": method, "args": args}) + "\n")
    if method == "org.freedesktop.DBus.NameHasOwner":
        print("method return time=1.0 sender=org.freedesktop.DBus -> destination=:1.1 serial=1 reply_serial=2")
        print(f"   boolean {'true' if state.get('name_owner') else 'false'}")
        return 0
    if not state.get("name_owner", False):
        print("Error org.freedesktop.DBus.Error.ServiceUnknown: The name org.kde.kstars was not "
              "provided by any .service files", file=sys.stderr)
        return 1
    node = {"ekos": state.get("ekos", {}), "capture": state.get("capture", {})}.get(
        obj.rstrip("/").split("/")[-1].lower(), {})
    iface, _, name = method.rpartition(".")
    delay = (state.get("delays") or {}).get(name)
    if delay:
        import time

        time.sleep(float(delay))
    errors = state.get("errors") or {}
    if name in errors:
        print(f"Error org.freedesktop.DBus.Error.Failed: {errors[name]}", file=sys.stderr)
        return 1
    if name == "Get":
        prop = args[1].split(":", 1)[1] if len(args) > 1 and ":" in args[1] else ""
        entry = (node.get("properties") or {}).get(prop)
        if entry is None:
            print(f"Error org.freedesktop.DBus.Error.UnknownProperty: no property {prop}", file=sys.stderr)
            return 1
        print("method return time=1.0 sender=:1.81 -> destination=:1.2 serial=3 reply_serial=2")
        print(f"   variant             {render(entry['kind'], current(entry, log_path))}")
        return 0
    entry = node.get(name)
    if entry is None:
        print(f"Error org.freedesktop.DBus.Error.UnknownMethod: no method {name}", file=sys.stderr)
        return 1
    if entry.get("kind") == "void":
        print("method return time=1.0 sender=:1.81 -> destination=:1.2 serial=3 reply_serial=2")
        return 0
    print("method return time=1.0 sender=:1.81 -> destination=:1.2 serial=3 reply_serial=2")
    print("   " + render(entry["kind"], current(entry, log_path)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
