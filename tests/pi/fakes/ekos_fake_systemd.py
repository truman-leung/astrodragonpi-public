"""Fake systemd-run + systemctl --user for the adp_ekos launch tests (no systemd needed).

write(directory, state) writes shims named systemd-run and systemctl into directory; both read and
write the unit state under $ADP_FAKE_SYSTEMD_STATE:

* systemd-run --user --unit=X [--property=..] CMD... forks CMD in a new session, records the unit as
  active and returns 0 right away (like the real thing); a monitor records the outcome
  (Result/ExecMainCode/ExecMainStatus) when CMD exits.
* systemctl --user show X -p K ... prints the recorded properties (exit 4 for an unknown unit),
  reset-failed X drops the state, show-environment prints nothing.
* systemctl --user stop X sends SIGTERM to the unit's process group (the control group: the app and
  what it spawned) and waits for it to end; kill --signal=SIG X sends that signal. A stopped unit
  ends "failed" (Result=signal), as a killed KStars does, until reset-failed.
  Every systemctl call is appended to systemctl.ndjson.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[3])
SHIM = ("import sys\n"
        "sys.path.insert(0, " + repr(ROOT) + ")\n"
        "from tests.pi.fakes import ekos_fake_systemd as fake\n"
        "raise SystemExit(fake.cli(sys.argv[0], sys.argv[1:]))\n")


def write(directory, state):
    """Write the two shims; returns the env that points adp_ekos at them."""
    directory = Path(directory)
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    for name in ("systemd-run", "systemctl"):
        path = directory / name
        path.write_text("#!" + sys.executable + "\n" + SHIM, encoding="utf-8")
        path.chmod(0o755)
    return {"ADP_SYSTEMD_RUN": str(directory / "systemd-run"),
            "ADP_SYSTEMCTL": str(directory / "systemctl"),
            "ADP_FAKE_SYSTEMD_STATE": str(state)}


def _state_dir():
    root = Path(os.environ["ADP_FAKE_SYSTEMD_STATE"])
    root.mkdir(parents=True, exist_ok=True)
    return root


def _unit_path(unit):
    return _state_dir() / (unit + ".json")


def _write_unit(unit, **fields):
    path = _unit_path(unit)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(fields), encoding="utf-8")
    tmp.replace(path)


def _read_unit(unit):
    try:
        return json.loads(_unit_path(unit).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def cli(argv0, argv):
    """Dispatch on the shim name (systemd-run or systemctl)."""
    name = os.path.basename(argv0)
    if name == "systemd-run":
        return _systemd_run(argv)
    if name == "systemctl":
        return _systemctl(argv)
    sys.stderr.write("fake systemd: unknown shim " + name + "\n")
    return 1


def _systemd_run(argv):
    unit = None
    command = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg.startswith("--unit="):
            unit = arg.split("=", 1)[1]
        elif not arg.startswith("-"):
            command = argv[index:]
            break
        index += 1
    if not unit or not command:
        sys.stderr.write("fake systemd-run: need --unit=X CMD...\n")
        return 1
    record = {"unit": unit, "command": command, "argv": list(argv), "at": time.time(),
              "env": {key: os.environ.get(key) for key in
                      ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "XAUTHORITY")}}
    with (_state_dir() / "launches.ndjson").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")
    if _read_unit(unit).get("ActiveState") in ("active", "activating"):
        sys.stderr.write("Failed to start transient service unit: Unit " + unit
                         + ".service already exists.\n")
        return 1
    monitor = os.fork()
    if monitor == 0:
        # the monitor (and the unit it starts) must not hold the caller's stdout/stderr pipes open,
        # or an outer subprocess.run(...) would block until the app itself exits
        devnull = os.open(os.devnull, os.O_RDWR)
        os.dup2(devnull, 0)
        os.dup2(devnull, 1)
        os.dup2(devnull, 2)
        if devnull > 2:
            os.close(devnull)
        pid = os.fork()
        if pid == 0:
            os.setsid()
            try:
                os.execvpe(command[0], command, os.environ)
            finally:
                os._exit(127)
        _write_unit(unit, ActiveState="active", Result="", ExecMainCode="", ExecMainStatus="",
                    MainPID=str(pid), Command=command)
        _, status = os.waitpid(pid, 0)
        outcome = _outcome(status)
        outcome["MainPID"] = str(pid)
        outcome["Command"] = command
        _write_unit(unit, **outcome)
        os._exit(0)
    deadline = time.monotonic() + 5.0
    while not _read_unit(unit) and time.monotonic() < deadline:
        time.sleep(0.01)
    return 0


def _outcome(status):
    if os.WIFSIGNALED(status):
        return {"ActiveState": "failed", "Result": "signal", "ExecMainCode": "1",
                "ExecMainStatus": str(os.WTERMSIG(status))}
    code = os.WEXITSTATUS(status)
    if code == 0:
        return {"ActiveState": "inactive", "Result": "success", "ExecMainCode": "2",
                "ExecMainStatus": "0"}
    return {"ActiveState": "failed", "Result": "exit-code", "ExecMainCode": "2",
            "ExecMainStatus": str(code)}


def _signal_unit(unit, sig):
    try:
        pid = int(_read_unit(unit).get("MainPID") or 0)
    except ValueError:
        pid = 0
    if not pid:
        return False
    try:
        os.killpg(pid, sig)             # systemd-run's child called setsid: pgid == pid
    except OSError:
        return False
    return True


def _systemctl(argv):
    import signal

    args = [arg for arg in argv if arg != "--user"]
    if not args:
        return 1
    mode, rest = args[0], args[1:]
    with (_state_dir() / "systemctl.ndjson").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"mode": mode, "args": rest, "at": time.time()}) + "\n")
    if mode in ("stop", "kill"):
        sig = signal.SIGTERM
        units = []
        for arg in rest:
            if arg.startswith("--signal="):
                sig = getattr(signal, arg.split("=", 1)[1])
            elif not arg.startswith("-"):
                units.append(arg)
        for unit in units:
            if _read_unit(unit).get("ActiveState") not in ("active", "activating"):
                continue
            _signal_unit(unit, sig)
            deadline = time.monotonic() + (60.0 if mode == "stop" else 3.0)
            while (_read_unit(unit).get("ActiveState") in ("active", "activating")
                   and time.monotonic() < deadline):
                time.sleep(0.02)
        return 0
    if mode == "show-environment":
        return 0
    if mode == "reset-failed":
        for unit in rest:
            _unit_path(unit).unlink(missing_ok=True)
        return 0
    if mode == "is-active":
        state = _read_unit(rest[0]).get("ActiveState") or "inactive"
        sys.stdout.write(state + "\n")
        return 0 if state in ("active", "activating") else 3
    if mode == "show":
        unit = rest[0]
        keys = [rest[i + 1] for i, arg in enumerate(rest) if arg == "-p" and i + 1 < len(rest)]
        state = _read_unit(unit)
        if not state:
            sys.stdout.write("LoadState=not-found\n")
            for key in keys:
                if key != "LoadState":
                    sys.stdout.write(key + "=\n")
            return 4
        for key in keys:
            value = "loaded" if key == "LoadState" else str(state.get(key, ""))
            sys.stdout.write(key + "=" + value + "\n")
        return 0
    return 1
