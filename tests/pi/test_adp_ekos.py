"""adp_ekos: MCP allowlist/tokens, Ekos D-Bus sequences, PHD2 events and the sync read-back.

Everything runs against the local fakes (``tests/pi/fakes/ekos_*``): no KStars, no PHD2, no INDI,
no camera and no network beyond 127.0.0.1.
"""
from __future__ import annotations

import json
import os
import signal
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.pi import support
from tests.pi.fakes import ekos_fake_mcp, ekos_fake_phd2, ekos_fake_systemd, mount_indi

import adp_ekos  # noqa: E402  (support.py puts pi/ on sys.path)
import adp_app  # noqa: E402
import adp_liveview_api  # noqa: E402  (N3: Stop Ekos stops a running live view first)
import adp_whereami  # noqa: E402  (3.5: the sequence start sets the framing target)

FAKE_DBUS = Path(__file__).resolve().parent / "fakes" / "ekos_fake_dbus_send.py"

TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<SequenceQueue version='2.6'>
<Observer>astronaut</Observer>
<GuideDeviation enabled='false'>1</GuideDeviation>
<Job>
<Exposure>300</Exposure>
<Format>FITS</Format>
<Type>Light</Type>
<Count>10</Count>
<Delay>0</Delay>
<TargetName>M42</TargetName>
<FITSDirectory>{directory}</FITSDirectory>
<Properties>
<PropertyVector name='CCD_CONTROLS'>
<OneElement name='Gain'>100</OneElement>
<OneElement name='Offset'>5</OneElement>
</PropertyVector>
</Properties>
</Job>
</SequenceQueue>
"""

DBUS_STATE = {
    "name_owner": True,
    "errors": {},
    "ekos": {
        "getProfiles": {"kind": "array_string", "value": ["Simulators", "ADP Platform"]},
        "setProfile": {"kind": "boolean", "value": True},
        "start": {"kind": "void"},
        "stop": {"kind": "void"},
        "connectDevices": {"kind": "void"},
        "properties": {"ekosStatus": {"kind": "int32", "value": 2},
                       "indiStatus": {"kind": "int32", "value": 2}},
    },
    "capture": {
        "clearSequenceQueue": {"kind": "void"},
        "loadSequenceQueue": {"kind": "boolean", "value": True},
        "start": {"kind": "string", "value": "Primary"},
        "stop": {"kind": "void"},
        # empty until the app starts a sequence, "Aborted" after a stop (KStars 3.8.4)
        "getSequenceQueueStatus": {"kind": "string", "value": "Running",
                                   "before_start": "Invalid", "after_stop": "Aborted"},
        "getProgressPercentage": {"kind": "double", "value": 10.0},
        "getActiveJobID": {"kind": "int32", "value": 0},
        "getJobCount": {"kind": "int32", "value": 1},
        "getPendingJobCount": {"kind": "int32", "value": 0},
        "getJobImageProgress": {"kind": "int32", "value": 5},
        "getJobImageCount": {"kind": "int32", "value": 50},
        "getJobExposureProgress": {"kind": "double", "value": 12.3},
        "getJobExposureDuration": {"kind": "double", "value": 60.0},
        "getOverallRemainingTime": {"kind": "int32", "value": 2700},
        "getActiveJobRemainingTime": {"kind": "int32", "value": 3300},
        "getPicturesDirectory": {"kind": "string", "value": "/tmp/ekos-out"},
        "properties": {"status": {"kind": "int32", "value": 2,           # Capturing
                                  "before_start": 0, "after_stop": 6}},  # Idle, Aborted
    },
}


class FakeApp:
    """The bits of adp_app.App that the module-level exports touch."""

    def __init__(self, ra_h: float | None = None, dec_deg: float | None = None):
        self.config = types.SimpleNamespace(mount_device="LX200 OnStep", ssd_root="/nonexistent-ssd")
        self.indi = types.SimpleNamespace(prop=lambda device, name: self._prop(device, name))
        self._values = {"RA": ra_h, "DEC": dec_deg} if ra_h is not None else {}

    def _prop(self, device, name):
        if name != "EQUATORIAL_EOD_COORD" or not self._values:
            return None
        return {"kind": "Number", "state": "Ok", "values": dict(self._values), "updates": 1}

    def set_radec(self, ra_h, dec_deg):
        self._values = {"RA": ra_h, "DEC": dec_deg}


class EkosTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        (self.tmp / "sequences").mkdir()
        (self.tmp / "capture").mkdir()
        (self.tmp / "bin").mkdir()
        os.chmod(FAKE_DBUS, os.stat(FAKE_DBUS).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.dbus_state = json.loads(json.dumps(DBUS_STATE))
        self.dbus_state["capture"]["getPicturesDirectory"]["value"] = str(self.tmp / "capture")
        self.write_dbus_state()
        self.write_tokens()
        self.mcp = ekos_fake_mcp.FakeMcpServer().start()
        self.addCleanup(self.mcp.stop)
        self.server = None

    def tearDown(self):
        service = adp_ekos._SERVICE
        if service is not None:
            service.stop()                     # stop the poller/PHD2 threads before the tmp dir goes
            adp_ekos._SERVICE = None
        if self.server is not None:
            self.server.app.close()
        self._tmp.cleanup()

    # helpers
    def write_dbus_state(self):
        (self.tmp / "dbus-state.json").write_text(json.dumps(self.dbus_state), encoding="utf-8")

    def write_tokens(self, *, read=ekos_fake_mcp.READ_TOKEN, full=ekos_fake_mcp.FULL_TOKEN):
        tokens = {}
        if read is not None:
            tokens["read_only_token"] = read
        if full is not None:
            tokens["full_token"] = full
        (self.tmp / "tokens.json").write_text(json.dumps(tokens), encoding="utf-8")

    def write_template(self, directory=None):
        path = self.tmp / "sequences" / "template.esq"
        path.write_text(TEMPLATE.format(directory=directory or self.tmp / "capture"), encoding="utf-8")
        return path

    def base_env(self, **extra):
        env = {
            "ADP_EKOS_DBUS_SEND": str(FAKE_DBUS),
            "ADP_EKOS_BUS": "unix:path=/tmp/fake-bus",
            "EKOS_DBUS_STATE": str(self.tmp / "dbus-state.json"),
            "EKOS_DBUS_LOG": str(self.tmp / "dbus-log.ndjson"),
            "ADP_SEQUENCES_DIR": str(self.tmp / "sequences"),
            "ADP_SEQUENCE_DIRS": "",
            "ADP_EKOS_CAPTURE_DIR": str(self.tmp / "capture"),
            "ADP_EKOS_PROGRESS": "dbus",
            "ADP_EKOS_POLL_S": "0.2",
            "ADP_EKOS_MCP_INTERVAL": "0.2",
            "ADP_EKOS_CAPTURE_INTERVAL": "0.5",
            "ADP_EKOS_CONNECT_WAIT": "0.4",
            "ADP_EKOS_INDI_WAIT": "0.4",
            "ADP_EKOS_KSTARS_WAIT": "0.4",
            "ADP_KSTARS_BIN": str(self.tmp / "bin" / "kstars"),
            "ADP_PHD2_BIN": str(self.tmp / "bin" / "phd2"),
            # no systemd on the test host: the launch path falls back to a plain child unless a test
            # installs the fake systemd-run/systemctl (see systemd_fakes)
            "ADP_SYSTEMD_RUN": "",
            "ADP_MCP_URL": self.mcp.url(),
            "ADP_MCP_TOKENS": str(self.tmp / "tokens.json"),
        }
        env.update(extra)
        return env

    def systemd_fakes(self) -> dict:
        """Fake ``systemd-run``/``systemctl --user`` (``fakes/ekos_fake_systemd``) for the unit path."""
        return ekos_fake_systemd.write(self.tmp / "bin", self.tmp / "systemd")

    def launch_records(self) -> list[dict]:
        """The units the fake ``systemd-run`` started, newest last."""
        path = self.tmp / "systemd" / "launches.ndjson"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    def _kill_unit(self, unit: str) -> None:
        """Kill the process the fake ``systemd-run`` started for ``unit`` (tests leave it sleeping)."""
        try:
            state = json.loads((self.tmp / "systemd" / f"{unit}.json").read_text(encoding="utf-8"))
            pid = int(state.get("MainPID") or 0)
        except (OSError, TypeError, ValueError):
            return
        if pid:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def make_server(self, features=("adp_ekos",), indi_port=None, **extra):
        patch = mock.patch.dict(os.environ, self.base_env(**extra))
        patch.start()
        self.addCleanup(patch.stop)
        adp_ekos._SERVICE = None                       # rebuild from the patched env
        overrides = {} if indi_port is None else {"indi_port": indi_port}
        self.server = support.Server(self.tmp, feature_modules=features, **overrides)
        self.server.__enter__()
        return self.server

    def service(self) -> adp_ekos.EkosService:
        return adp_ekos._SERVICE

    def dbus_log(self) -> list[dict]:
        path = self.tmp / "dbus-log.ndjson"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    def dbus_methods(self) -> list[str]:
        return [entry["method"].rpartition(".")[2] for entry in self.dbus_log()]


class McpClientTests(EkosTestBase):
    def test_allowlist_rejects_unknown_tool_without_a_request(self):
        client = adp_ekos.MCPClient(adp_ekos.EkosConfig.from_env(self.base_env()))
        with self.assertRaises(adp_ekos.McpError) as caught:
            client.call("mount_goto", {"ra": 1, "dec": 2})
        self.assertEqual(caught.exception.kind, "tool")
        self.assertEqual(self.mcp.calls(), [])

    def test_401_shows_the_token_message(self):
        self.mcp.token_status = 401
        client = adp_ekos.MCPClient(adp_ekos.EkosConfig.from_env(self.base_env()))
        with self.assertRaises(adp_ekos.McpError) as caught:
            client.call("ekos_status", {})
        self.assertEqual(str(caught.exception), "Ekos MCP token changed — copy it again")
        self.assertEqual(caught.exception.kind, "token")

    def test_missing_token_file(self):
        self.write_tokens(read=None, full=None)
        (self.tmp / "tokens.json").unlink()
        client = adp_ekos.MCPClient(adp_ekos.EkosConfig.from_env(self.base_env()))
        with self.assertRaises(adp_ekos.McpError) as caught:
            client.call("ekos_status", {})
        self.assertEqual(caught.exception.kind, "token")
        self.assertIn("missing", str(caught.exception))

    def test_one_connection_per_call_and_initialize_once(self):
        client = adp_ekos.MCPClient(adp_ekos.EkosConfig.from_env(self.base_env()))
        client.call("ekos_status", {})
        client.call("mount_coords", {})
        ports = self.mcp.connection_ports()
        self.assertEqual(len(ports), 3)                       # initialize + 2 tool calls
        self.assertEqual(len(set(ports)), 3, "every call must use its own connection")
        self.assertEqual(self.mcp.initialize_count, 1)

    def test_read_token_for_reads_full_token_for_sync(self):
        client = adp_ekos.MCPClient(adp_ekos.EkosConfig.from_env(self.base_env()))
        client.call("mount_coords", {})
        client.call("mount_sync", {"ra": 12.0, "dec": 45.0}, full=True)
        reads = [call for call in self.mcp.calls("mount_coords")]
        syncs = [call for call in self.mcp.calls("mount_sync")]
        self.assertEqual(reads[0]["token"], ekos_fake_mcp.READ_TOKEN)
        self.assertEqual(syncs[0]["token"], ekos_fake_mcp.FULL_TOKEN)

    def test_reads_fall_back_to_full_token_when_read_only_is_missing(self):
        self.write_tokens(read=None, full=ekos_fake_mcp.FULL_TOKEN)
        client = adp_ekos.MCPClient(adp_ekos.EkosConfig.from_env(self.base_env()))
        client.call("ekos_status", {})
        self.assertEqual(self.mcp.calls("ekos_status")[0]["token"], ekos_fake_mcp.FULL_TOKEN)

    def test_mount_sync_needs_the_full_token(self):
        self.write_tokens(read=ekos_fake_mcp.READ_TOKEN, full=None)
        client = adp_ekos.MCPClient(adp_ekos.EkosConfig.from_env(self.base_env()))
        with self.assertRaises(adp_ekos.McpError) as caught:
            client.call("mount_sync", {"ra": 1, "dec": 2}, full=True)
        self.assertEqual(caught.exception.kind, "token")
        self.assertIn("full token", str(caught.exception))

    def test_mount_coords_none_when_down(self):
        self.mcp.stop()
        self.make_server()
        self.assertIsNone(adp_ekos.mount_coords())
        self.assertFalse(adp_ekos.mcp_available())
        client = self.service().mcp
        with self.assertRaises(adp_ekos.McpError):
            client.call("mount_coords", {})

    def test_thumbnail_tool_is_not_allowlisted(self):
        """Item 4: the app never calls image_last_thumbnail (it fails on this KStars)."""
        self.assertNotIn("image_last_thumbnail", adp_ekos.ALLOWED_MCP_TOOLS)
        client = adp_ekos.MCPClient(adp_ekos.EkosConfig.from_env(self.base_env()))
        with self.assertRaises(adp_ekos.McpError):
            client.call_content("image_last_thumbnail", {})
        self.assertEqual(self.mcp.calls("image_last_thumbnail"), [])   # refused before any request


class EkosRouteTests(EkosTestBase):
    def test_ekos_start_calls_profile_start_and_connect(self):
        self.make_server()
        status, body = self.server.post_json("/api/ekos/start")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["kstars"], True)
        self.assertEqual(body["profile"], "ADP Platform")
        self.assertFalse(body["launched"])
        methods = self.dbus_methods()
        for name in ("setProfile", "start", "connectDevices"):
            self.assertIn(name, methods)
        self.assertLess(methods.index("setProfile"), methods.index("start"))
        self.assertLess(methods.index("start"), methods.index("connectDevices"))
        set_profile = [entry for entry in self.dbus_log() if entry["method"].endswith("setProfile")]
        self.assertEqual(set_profile[0]["args"], ["string:ADP Platform"])

    def test_ekos_start_launches_kstars_when_absent(self):
        self.dbus_state["name_owner"] = False
        self.write_dbus_state()
        marker = self.tmp / "bin" / "kstars"
        marker.write_text("#!/bin/sh\necho launched > " + str(self.tmp / "kstars.ran") + "\nsleep 3\n",
                          encoding="utf-8")
        marker.chmod(0o755)

        def flip():
            time.sleep(0.2)
            self.dbus_state["name_owner"] = True
            self.write_dbus_state()

        self.make_server(ADP_EKOS_KSTARS_WAIT="3.0")
        thread = threading.Thread(target=flip, daemon=True)
        thread.start()
        status, body = self.server.post_json("/api/ekos/start")
        thread.join(timeout=2.0)
        self.assertEqual(status, 200, body)
        self.assertTrue(body["launched"])
        self.assertTrue((self.tmp / "kstars.ran").exists())
        live = self.service()._processes.get("kstars")
        if live is not None:
            self.addCleanup(_kill_child, live)

    def test_ekos_start_waits_for_the_ekos_object_after_a_fresh_launch(self):
        # bench 2026-11-09: KStars took its bus name ~2 s after launch, but /KStars/Ekos did not
        # exist yet, so the first getProfiles failed and Start Ekos answered 503 at once; a second
        # tap worked. The start must keep trying until Ekos answers (within the launch budget).
        self.dbus_state["name_owner"] = False
        self.dbus_state["errors"] = {"getProfiles": "org.freedesktop.DBus.Error.UnknownObject: "
                                                    "No such object path '/KStars/Ekos'"}
        self.write_dbus_state()
        marker = self.tmp / "bin" / "kstars"
        marker.write_text("#!/bin/sh\nsleep 3\n", encoding="utf-8")
        marker.chmod(0o755)

        def come_up():
            time.sleep(0.2)
            self.dbus_state["name_owner"] = True          # bus name first ...
            self.write_dbus_state()
            time.sleep(1.2)
            self.dbus_state["errors"] = {}                # ... the Ekos object a little later
            self.write_dbus_state()

        self.make_server(ADP_EKOS_KSTARS_WAIT="5.0")
        thread = threading.Thread(target=come_up, daemon=True)
        thread.start()
        status, body = self.server.post_json("/api/ekos/start")
        thread.join(timeout=3.0)
        self.assertEqual(status, 200, body)
        self.assertTrue(body["launched"])
        live = self.service()._processes.get("kstars")
        if live is not None:
            self.addCleanup(_kill_child, live)

    def test_ekos_start_when_kstars_exits_during_start_is_503(self):
        # a GUI that dies on startup must not be waited out for the whole launch timeout
        self.dbus_state["name_owner"] = False
        self.write_dbus_state()
        marker = self.tmp / "bin" / "kstars"
        marker.write_text("#!/bin/sh\nexit 7\n", encoding="utf-8")
        marker.chmod(0o755)
        self.make_server(ADP_EKOS_KSTARS_WAIT="30.0")
        started = time.monotonic()
        status, body = self.server.post_json("/api/ekos/start")
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 10.0)                 # well under the launch wait
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "kstars_unavailable")
        self.assertEqual(body["error"]["message"],
                         "KStars exited during start (exit code 7); check the KStars window")

    def test_ekos_start_profile_missing(self):
        self.dbus_state["ekos"]["getProfiles"]["value"] = ["Simulators"]
        self.write_dbus_state()
        self.make_server()
        status, body = self.server.post_json("/api/ekos/start")
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "profile_missing")

    def test_ekos_start_retries_an_empty_profile_list(self):
        # F17 (bench 2026-11-12 01:36): the first Start after a boot 409'd profile_missing
        # "(found: none)" because KStars answers getProfiles with [] while it loads; a second tap
        # worked. An empty list must be treated as "still loading" and retried in one request.
        self.dbus_state["name_owner"] = True
        self.dbus_state["ekos"]["getProfiles"]["value"] = []
        self.write_dbus_state()

        def fill():
            time.sleep(0.3)
            self.dbus_state["ekos"]["getProfiles"]["value"] = ["Simulators", "ADP Platform"]
            self.write_dbus_state()

        self.make_server()
        thread = threading.Thread(target=fill, daemon=True)
        thread.start()
        status, body = self.server.post_json("/api/ekos/start")
        thread.join(timeout=2.0)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["profile"], "ADP Platform")
        self.assertIn("setProfile", self.dbus_methods())
        self.assertLess(self.dbus_methods().index("getProfiles"), self.dbus_methods().index("setProfile"))

    def test_ekos_start_empty_profiles_at_the_deadline_is_503(self):
        # the list never loads: the answer is 503 kstars_unavailable, never profile_missing
        self.dbus_state["name_owner"] = True
        self.dbus_state["ekos"]["getProfiles"]["value"] = []
        self.write_dbus_state()
        with mock.patch.object(adp_ekos, "EKOS_READY_GRACE_S", 0.4):
            self.make_server()
            status, body = self.server.post_json("/api/ekos/start")
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "kstars_unavailable")
        self.assertEqual(body["error"]["message"],
                         "KStars is still loading its profiles: tap Start Ekos again")
        self.assertGreaterEqual(self.dbus_methods().count("getProfiles"), 1)
        self.assertNotIn("setProfile", self.dbus_methods())

    def test_ekos_stop(self):
        self.make_server()
        status, body = self.server.post_json("/api/ekos/stop")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["stopped"])
        self.assertIn("stop", self.dbus_methods())

    def test_sequences_list_only_esq(self):
        self.write_template()
        (self.tmp / "sequences" / "other.esq").write_text("<SequenceQueue version='2.6'><Job/></SequenceQueue>")
        (self.tmp / "sequences" / "notes.txt").write_text("not a sequence")
        self.make_server()
        status, body = self.server.get_json("/api/ekos/sequences")
        self.assertEqual(status, 200)
        names = [entry["name"] for entry in body["sequences"]]
        self.assertEqual(sorted(names), ["other.esq", "template.esq"])
        template = [entry for entry in body["sequences"] if entry["name"] == "template.esq"][0]
        self.assertTrue(template["template"])
        self.assertEqual(template["jobs"][0]["exposure_s"], 300.0)
        self.assertEqual(template["jobs"][0]["count"], 10)
        self.assertTrue(body["template_exists"])

    def test_quick_sequence_writes_and_starts(self):
        self.write_template()
        self.make_server()
        status, body = self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50, "gain": 260, "offset": 10},
            "accept_warnings": True})
        self.assertEqual(status, 200, body)
        sequence = body["sequence"]
        self.assertTrue(sequence["quick"])
        path = Path(sequence["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(path.parent, self.tmp / "sequences" / "quick")
        self.assertTrue(path.name.startswith("quick-M57-"))
        text = path.read_text(encoding="utf-8")
        self.assertIn("<Exposure>60</Exposure>", text)
        self.assertIn("<Count>50</Count>", text)
        self.assertIn("<TargetName>M57</TargetName>", text)
        self.assertIn('<OneElement name="Gain">260</OneElement>', text)
        self.assertIn('<OneElement name="Offset">10</OneElement>', text)
        load = [entry for entry in self.dbus_log() if entry["method"].endswith("loadSequenceQueue")]
        self.assertEqual(load[0]["args"], [f"string:{path}", "string:", "boolean:true", "string:M57"])
        self.assertIn("start", self.dbus_methods())
        self.assertEqual(self.server.app.locks.holder("camera"), f"Ekos sequence {path.name}")

    def test_quick_sequence_never_overwrites(self):
        template = self.write_template()
        out = self.tmp / "sequences"
        first = adp_ekos.build_quick_sequence(template, target="M57", exposure_s=60, count=50,
                                              out_dir=out, now=1763000000)
        second = adp_ekos.build_quick_sequence(template, target="M57", exposure_s=60, count=50,
                                               out_dir=out, now=1763000000)
        self.assertNotEqual(first.name, second.name)
        self.assertEqual(second.name, first.stem + "-2.esq")
        self.assertTrue(first.is_file() and second.is_file())
        self.assertIn("<Count>50</Count>", first.read_text(encoding="utf-8"))
        # through the API: stop the first sequence, then a second quick start succeeds
        self.make_server()
        status, body = self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        self.assertEqual(status, 200, body)
        self.server.post_json("/api/ekos/sequence/stop")
        status, body = self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        self.assertEqual(status, 200, body)
        # the two direct builds above wrote beside the sequence folder; the API writes into quick/
        self.assertEqual(len(list(out.glob("quick-M57-*.esq"))), 2)
        self.assertEqual(len(list((out / "quick").glob("quick-M57-*.esq"))), 2)

    def test_quick_files_stay_out_of_the_picker_and_restart_by_path(self):
        # H8: quick-*.esq live in <sequences>/quick/, so the Saved picker never lists one -- and a
        # later start by that path is still accepted (it is under an allowed sequence folder).
        self.write_template()
        self.make_server()
        status, body = self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        self.assertEqual(status, 200, body)
        path = Path(body["sequence"]["path"])
        self.assertEqual(path.parent, self.tmp / "sequences" / "quick")
        status, listing = self.server.get_json("/api/ekos/sequences")
        self.assertEqual(status, 200)
        self.assertEqual([entry["name"] for entry in listing["sequences"]], ["template.esq"])
        self.server.post_json("/api/ekos/sequence/stop")
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"file": str(path), "accept_warnings": True})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["sequence"]["quick"])
        self.assertEqual(body["sequence"]["jobs"][0]["target"], "M57")
        self.assertEqual(body["sequence"]["frames_planned"], 50)

    def test_the_eleventh_quick_file_removes_the_oldest_only(self):
        # H8: after a successful write the quick folder keeps the newest 10 by mtime.
        self.write_template()
        quick = self.tmp / "sequences" / "quick"
        quick.mkdir()
        base = time.time() - 600
        for index in range(10):
            path = quick / f"quick-old-{index}.esq"
            path.write_text("<SequenceQueue version='2.6'><Job/></SequenceQueue>", encoding="utf-8")
            os.utime(path, (base + index, base + index))
        oldest = quick / "quick-old-0.esq"
        self.make_server()
        status, body = self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        self.assertEqual(status, 200, body)
        names = sorted(path.name for path in quick.iterdir())
        self.assertEqual(len(names), 10)
        self.assertNotIn(oldest.name, names)
        self.assertIn(Path(body["sequence"]["path"]).name, names)

    def test_prune_quick_sequences_never_removes_the_file_just_written(self):
        quick = self.tmp / "sequences" / "quick"
        quick.mkdir()
        paths = []
        for index in range(11):
            path = quick / f"quick-p-{index}.esq"
            path.write_text("x", encoding="utf-8")
            os.utime(path, (1000.0 + index, 1000.0 + index))
            paths.append(path)
        (quick / "notes.txt").write_text("kept", encoding="utf-8")
        # a burst of writes pushed the protected oldest file past the keep line: it stays
        removed = adp_ekos.prune_quick_sequences(quick, keep=10, protect=paths[0])
        self.assertEqual(removed, [])
        self.assertTrue(paths[0].is_file())
        self.assertEqual(len(sorted(quick.glob("quick-*.esq"))), 11)
        # the next prune (nothing protected) drops the oldest
        removed = adp_ekos.prune_quick_sequences(quick, keep=10)
        self.assertEqual(removed, [paths[0].name])
        self.assertEqual(len(sorted(quick.glob("quick-*.esq"))), 10)
        self.assertTrue((quick / "notes.txt").is_file())

    def test_quick_sequence_requires_template(self):
        self.make_server()
        status, body = self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "sequence_template_missing")

    def test_quick_sequence_validation(self):
        self.write_template()
        self.make_server()
        for quick in ({"exposure_s": 60, "count": 50},                    # no target
                      {"target": "M57", "exposure_s": 0, "count": 50},   # bad exposure
                      {"target": "M57", "exposure_s": 60, "count": 0},   # bad count
                      {"target": "a/b", "exposure_s": 60, "count": 50}):  # bad target
            status, body = self.server.post_json("/api/ekos/sequence", {"quick": quick})
            self.assertEqual(status, 400, (quick, body))
        status, body = self.server.post_json("/api/ekos/sequence", {"file": "x.esq", "quick": {}})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "bad_request")

    def test_sequence_file_outside_dirs_refused(self):
        outside = self.tmp / "outside.esq"
        outside.write_text("<SequenceQueue version='2.6'><Job/></SequenceQueue>")
        self.make_server()
        status, body = self.server.post_json("/api/ekos/sequence", {"file": str(outside)})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "sequence_outside_dirs")

    def test_sequence_start_camera_busy(self):
        self.write_template()
        self.make_server()
        self.server.app.locks.acquire("camera", "live view")
        status, body = self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "camera_busy")
        self.assertIn("live view", body["error"]["message"])

    def test_sequence_stop_releases_camera_lock(self):
        self.write_template()
        self.make_server()
        self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        self.assertIsNotNone(self.server.app.locks.holder("camera"))
        status, body = self.server.post_json("/api/ekos/sequence/stop")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["was_running"])
        self.assertIsNone(self.server.app.locks.holder("camera"))
        self.assertIsNone(self.service().status()["sequence"])
        self.assertIn("stop", self.dbus_methods())

    def test_progress_from_dbus(self):
        self.write_template()
        self.make_server()
        self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        support.wait_until(lambda: (self.service().status().get("capture") or {}).get("frame") == 5,
                           timeout=5.0, what="D-Bus capture progress")
        capture = self.service().status()["capture"]
        self.assertEqual(capture["state"], "Running")
        self.assertEqual(capture["of"], 50)
        self.assertEqual(capture["source"], "dbus")
        self.assertEqual(capture["capture_state"], "Capturing")
        self.assertEqual(capture["percent"], 10.0)

    def test_sequence_end_releases_lock_and_alerts(self):
        self.write_template()
        self.make_server()
        self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        support.wait_until(lambda: (self.service().status().get("capture") or {}).get("state") == "Running",
                           timeout=5.0, what="sequence running")
        self.dbus_state["capture"]["getSequenceQueueStatus"]["value"] = "Complete"
        self.write_dbus_state()
        support.wait_until(lambda: self.server.app.locks.holder("camera") is None, timeout=6.0,
                           what="camera lock release")
        # The lock is released before the alert is raised (the last run is persisted in between), so
        # wait for the alert itself rather than reading the list the instant the lock is free.
        support.wait_until(lambda: "ekos_sequence" in [entry["kind"] for entry in
                                                       self.server.app.alerts.recent(20)],
                           timeout=6.0, what="ekos_sequence alert")
        self.assertIsNone(self.service().status()["sequence"])

    def test_sequence_stop_records_the_last_run(self):
        # F22: /api/status ekos.sequence_last carries what was just captured (name/target, frames of
        # total, ended_at and how it ended) so the idle Image screen can summarise it
        self.write_template()
        self.make_server()
        self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        support.wait_until(lambda: (self.service().status().get("capture") or {}).get("frame") == 5,
                           timeout=5.0, what="a frame count")
        self.server.post_json("/api/ekos/sequence/stop")
        status, body = self.server.get_json("/api/status")
        self.assertEqual(status, 200)
        last = body["ekos"]["sequence_last"]
        self.assertTrue(last["name"].startswith("quick-M57"), last)
        self.assertEqual(last["target"], "M57")
        self.assertEqual(last["frames"], 5)
        self.assertEqual(last["frames_planned"], 50)
        self.assertEqual(last["ended_state"], "Stopped")
        self.assertIn("ended_at", last)
        self.assertIn("started_at", last)
        self.assertIsNone(body["ekos"]["sequence"])
        self.assertIsNotNone(self.server.app.state.get("ekos_sequence_last"))

    def test_sequence_end_records_the_last_run(self):
        self.write_template()
        self.make_server()
        self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        support.wait_until(lambda: (self.service().status().get("capture") or {}).get("state") == "Running",
                           timeout=5.0, what="sequence running")
        self.dbus_state["capture"]["getSequenceQueueStatus"]["value"] = "Complete"
        self.write_dbus_state()
        support.wait_until(lambda: self.server.app.locks.holder("camera") is None, timeout=6.0,
                           what="camera lock release")
        last = self.service().status()["sequence_last"]
        self.assertEqual(last["ended_state"], "Complete")
        self.assertEqual(last["frames"], 5)
        self.assertEqual(last["frames_planned"], 50)
        self.assertEqual(last["target"], "M57")

    def test_a_complete_run_without_a_final_count_records_the_planned_frames(self):
        # review 2026-11-18 F10 (hardware 2026-11-19: 2 frames written, sequence_last.frames null):
        # once the queue is Complete Ekos has no active job, so there is no frame count to read
        self.write_template()
        self.make_server()
        self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        support.wait_until(lambda: (self.service().status().get("capture") or {}).get("state") == "Running",
                           timeout=5.0, what="sequence running")
        self.dbus_state["capture"]["getSequenceQueueStatus"]["value"] = "Complete"
        self.dbus_state["capture"]["getActiveJobID"]["value"] = -1
        self.write_dbus_state()
        support.wait_until(lambda: self.server.app.locks.holder("camera") is None, timeout=6.0,
                           what="camera lock release")
        last = self.service().status()["sequence_last"]
        self.assertEqual(last["ended_state"], "Complete")
        self.assertEqual(last["frames"], 50)

    def test_last_run_is_restored(self):
        # the record is persisted under ekos_sequence_last and read back on the next service
        self.make_server()
        stored = {"name": "quick-M57-1.esq", "target": "M57", "frames": 3, "frames_planned": 60,
                  "started_at": "2026-11-12T01:00:00Z", "ended_at": "2026-11-12T01:10:00Z",
                  "ended_state": "Complete"}
        self.server.app.state.set("ekos_sequence_last", stored)
        service = adp_ekos.EkosService(self.server.app,
                                       adp_ekos.EkosConfig.from_env(self.base_env()))
        self.assertEqual(service.status()["sequence_last"], stored)

    def test_progress_dir_fallback(self):
        self.write_template()
        self.dbus_state["errors"] = {"getSequenceQueueStatus": "no queue over D-Bus"}
        self.write_dbus_state()
        self.make_server()
        self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        for index in range(3):
            frame = self.tmp / "capture" / f"light_{index:03d}.fits"
            frame.write_bytes(b"FITS")
            os.utime(frame, None)
        support.wait_until(lambda: (self.service().status().get("capture") or {}).get("source") == "dir"
                           and (self.service().status().get("capture") or {}).get("frame") == 3,
                           timeout=6.0, what="directory progress")
        capture = self.service().status()["capture"]
        self.assertEqual(capture["frame"], 3)
        self.assertEqual(capture["of"], 50)
        self.assertEqual(capture["state"], "Running")
        self.assertTrue(capture["last_frame"]["path"].endswith(".fits"))

    def test_shutdown_refused_while_sequence_runs(self):
        self.write_template()
        self.make_server()
        self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        status, body = self.server.post_json("/api/shutdown", {"confirm": True})
        self.assertEqual(status, 409, body)
        self.assertIn("Ekos sequence", body["error"]["message"])

    def test_clock_gate_blocks_sequence_start(self):
        (self.tmp / "field" / "timesync").unlink()
        self.write_template()
        self.make_server()
        status, body = self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "clock_not_set")

    def test_status_uses_mcp_only_while_a_page_is_open(self):
        self.make_server()
        self.service().refresh(force=True)
        self.assertEqual(self.mcp.calls("ekos_status"), [])
        subscription = self.server.app.events.subscribe()
        try:
            self.service().refresh(force=True)
            support.wait_until(lambda: len(self.mcp.calls("ekos_status")) >= 1, timeout=3.0,
                               what="MCP ekos_status")
            status = self.service().status()
            self.assertEqual(status["source"], "mcp")
            self.assertEqual(status["profile"], "ADP Platform")
            self.assertTrue(status["connected"])
            self.assertEqual(status["devices"], ["LX200 OnStep", "SVBONY CCD SV705C"])
        finally:
            self.server.app.events.unsubscribe(subscription)

    def test_status_falls_back_to_dbus_when_mcp_fails(self):
        self.mcp.stop()
        self.make_server()
        subscription = self.server.app.events.subscribe()      # a page is open, so MCP is tried
        try:
            self.service().refresh(force=True)
            status = self.service().status()
            self.assertEqual(status["source"], "dbus")
            self.assertTrue(status["running"])
            self.assertTrue(status["connected"])
            self.assertIn("unreachable", status["detail"] or "")
        finally:
            self.server.app.events.unsubscribe(subscription)

    def test_status_ekos_in_api(self):
        self.make_server()
        status, body = self.server.get_json("/api/status")
        self.assertEqual(status, 200)
        self.assertIsNotNone(body["ekos"])
        self.assertIn("capture", body["ekos"])
        self.assertIsNotNone(body["phd2"])

    def test_last_frame(self):
        self.make_server()
        status, body = self.server.get_json("/api/ekos/last_frame")
        self.assertEqual(status, 200)
        self.assertEqual(body["frame"]["hfr"], 2.3)
        # Item 4: the dead MCP thumbnail passthrough is gone (the Image screen uses /api/preview/*).
        status, body = self.server.get_json("/api/ekos/thumbnail")
        self.assertEqual(status, 404, body)
        self.assertEqual(body["error"]["code"], "not_found")

    def test_last_frame_token_error_is_503(self):
        self.mcp.token_status = 401
        self.make_server()
        status, body = self.server.get_json("/api/ekos/last_frame")
        self.assertEqual(status, 503)
        self.assertEqual(body["error"]["code"], "mcp_token")
        self.assertEqual(body["error"]["message"], "Ekos MCP token changed — copy it again")


class EkosStopLiveViewTests(EkosTestBase):
    """N3: Stop Ekos stops a running live view first, through the live view's own stop path."""

    def start_liveview(self, **extra):
        worker = Path(__file__).resolve().parent / "fakes" / "liveview_fake_worker.py"
        self.spool = self.tmp / "liveview-spool"
        self.make_server(features=("adp_ekos", "adp_liveview_api"),
                         ADP_LIVEVIEW_CMD=f"{sys.executable} {worker}",
                         ADP_LIVEVIEW_SPOOL=str(self.spool),
                         LIVEVIEW_FAKE_INTERVAL="0.1", **extra)
        status, body = self.server.post_json("/api/liveview/start", {})
        self.assertEqual(status, 200, body)
        support.wait_until(lambda: (self.spool / "latest.json").exists(), timeout=10.0,
                           what="the live-view worker's first frame")
        return self.server.app

    def test_stop_ekos_ends_the_live_view_first_and_raises_no_hung_advice(self):
        """Without the fix the worker kept streaming, lost INDI with Ekos and exited non-zero,
        and the app raised the false indi_hung "tap Restart KStars" advice for a normal Stop."""
        app = self.start_liveview()
        status, body = self.server.get_json("/api/status")
        self.assertTrue(body["liveview"]["running"])
        # The monitor reports "INDI is not running" (nothing listens in the test) -- exactly the
        # state in which a worker dying with INDI gone raises indi_hung.
        service = self.service()
        original = service.dbus.call
        seen = []

        def recording(object_path, interface, method, args=(), **kwargs):
            seen.append((method.rpartition(".")[2], adp_liveview_api.active(app)))
            return original(object_path, interface, method, args, **kwargs)

        service.dbus.call = recording
        self.addCleanup(lambda: setattr(service.dbus, "call", original))
        status, body = self.server.post_json("/api/ekos/stop")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["stopped"])
        self.assertEqual(body["liveview"]["reason"], "Ekos stopped")
        # N7: the answer carries the live view's own camera/restore verdict, not just "stopped".
        self.assertTrue(body["liveview"]["camera_free"])
        self.assertTrue(body["liveview"]["restored"])
        self.assertFalse(adp_liveview_api.active(app))
        self.assertIsNone(app.locks.holder("camera"))
        self.assertTrue((self.spool / "fake-restored").exists())     # the worker ended cleanly
        ekos_stop = [active for method, active in seen if method == "stop"]
        self.assertTrue(ekos_stop, seen)
        self.assertFalse(ekos_stop[0], "the live view was still running when Ekos.stop() was sent")
        status, body = self.server.get_json("/api/alerts?limit=20")
        kinds = [alert["kind"] for alert in body["alerts"]]
        self.assertNotIn("indi_hung", kinds)
        self.assertNotIn("liveview", kinds)

    def test_stop_ekos_without_a_live_view_still_works(self):
        """The live-view stop is idempotent: this app has the module importable but not loaded."""
        self.make_server()
        status, body = self.server.post_json("/api/ekos/stop")
        self.assertEqual(status, 200, body)
        self.assertFalse(body["liveview"]["stopped"])
        self.assertIn("live view is not loaded", body["liveview"]["reason"])
        self.assertIn("stop", self.dbus_methods())

    def test_stop_ekos_reports_a_live_view_that_could_not_restore(self):
        """N7: with a wedged worker (SIGKILLed mid-restore) Stop Ekos still goes through, and its
        answer says the camera was freed but the restore is unconfirmed."""
        app = self.start_liveview(LIVEVIEW_FAKE_IGNORE_SIGNALS="1")
        status, body = self.server.post_json("/api/ekos/stop")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["stopped"])
        self.assertTrue(body["liveview"]["stopped"])
        self.assertTrue(body["liveview"]["camera_free"])
        self.assertFalse(body["liveview"]["restored"])
        self.assertIsNone(app.locks.holder("camera"))
        status, body = self.server.get_json("/api/alerts?limit=20")
        messages = [alert["message"] for alert in body["alerts"] if alert["kind"] == "liveview"]
        self.assertTrue(messages, body["alerts"])
        self.assertIn("the camera may be left streaming or binned", messages[-1])
        self.assertTrue(messages[-1].endswith("tap Restart KStars"), messages[-1])


class SequenceTravelTests(EkosTestBase):
    """Night-start 3.3 (server half): the travel fit is one of the collected conditions."""

    QUICK = {"target": "M57", "exposure_s": 60, "count": 50}          # 50 x 63.2 s = 52.7 min

    def near_the_end(self):
        """Platform reset at START, then moved to about 3 min before END."""
        self.server.app.travel.reset()
        self.server.app.travel.add_move(17.0, "test")
        left = self.server.app.travel.status()["left_min"]
        self.assertTrue(2.0 < left < 4.0, left)
        return left

    def quick_files(self):
        return sorted((self.tmp / "sequences").rglob("quick-*.esq"))

    @staticmethod
    def item(body, code):
        for entry in body["error"]["detail"]["items"]:
            if entry["code"] == code:
                return entry
        return None

    def test_estimate_constant_and_helper(self):
        self.assertEqual(adp_ekos.FRAME_OVERHEAD_S, 3.2)
        self.assertAlmostEqual(adp_ekos.sequence_seconds(60, 55), 55 * 63.2)
        template = self.write_template()
        total, platform = adp_ekos.esq_durations(template)
        self.assertAlmostEqual(total, 10 * 303.2)
        self.assertAlmostEqual(platform, 10 * 303.2)

    def test_unknown_travel_collects_the_conditions_and_never_exceeds(self):
        self.write_template()
        self.make_server()
        self.assertIsNone(self.server.app.travel.status()["left_min"])   # never reset
        status, body = self.server.post_json("/api/ekos/sequence", {"quick": self.QUICK})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "preconditions")
        detail = body["error"]["detail"]
        self.assertEqual([entry["code"] for entry in detail["items"]],
                         ["mount_unreachable", "position_not_synced", "travel_not_reset",
                          "not_guiding", "no_alignment_tonight"])
        self.assertEqual(detail["estimate_min"], 52.7)
        self.assertIsNone(detail["left_min"])
        self.assertEqual(self.quick_files(), [])                  # nothing written, nothing started
        self.assertNotIn("loadSequenceQueue", self.dbus_methods())
        self.assertIsNone(self.server.app.locks.holder("camera"))

    def test_accept_warnings_starts_and_reports_info_notes(self):
        self.write_template()
        self.make_server()
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"quick": self.QUICK, "accept_warnings": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["sequence"]["estimate_min"], 52.7)
        self.assertEqual([note["code"] for note in body["notes"]],
                         ["not_guiding", "no_alignment_tonight"])
        self.assertEqual({note["severity"] for note in body["notes"]}, {"info"})
        self.assertIn("start", self.dbus_methods())
        status, body = self.server.post_json("/api/ekos/sequence/stop")
        self.assertEqual(status, 200, body)

    def test_accepting_the_listed_codes_starts_it(self):
        # review 2026-11-18 F6: the phone sends the codes it showed, not a blanket true
        self.write_template()
        self.make_server()
        status, body = self.server.post_json("/api/ekos/sequence", {"quick": self.QUICK})
        self.assertEqual(status, 409, body)
        shown = [entry["code"] for entry in body["error"]["detail"]["items"]
                 if entry["severity"] != "info"]
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"quick": self.QUICK, "accept_warnings": shown})
        self.assertEqual(status, 200, body)
        self.assertIn("start", self.dbus_methods())
        status, body = self.server.post_json("/api/ekos/sequence/stop")
        self.assertEqual(status, 200, body)

    def test_a_warning_the_user_did_not_see_refuses_again(self):
        # F6: a sheet left open while a new, worse condition appeared must not override it
        self.write_template()
        self.make_server()
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"quick": self.QUICK,
                                   "accept_warnings": ["position_not_synced", "travel_not_reset"]})
        self.assertEqual(status, 409, body)                       # mount_unreachable was not seen
        self.assertEqual(body["error"]["code"], "preconditions")
        self.assertEqual(body["error"]["detail"]["unaccepted"], ["mount_unreachable"])
        self.assertIn("mount_unreachable", body["error"]["message"])
        self.assertEqual(self.quick_files(), [])
        self.assertNotIn("loadSequenceQueue", self.dbus_methods())

    def test_accept_warnings_must_be_true_or_a_list_of_codes(self):
        self.write_template()
        self.make_server()
        for bad in ("yes", 1, [1, 2], {"code": "x"}):
            status, body = self.server.post_json(
                "/api/ekos/sequence", {"quick": self.QUICK, "accept_warnings": bad})
            self.assertEqual(status, 400, (bad, body))
            self.assertEqual(body["error"]["code"], "bad_request")

    def test_a_quick_sequence_past_the_travel_is_refused_with_both_numbers(self):
        self.write_template()
        self.make_server()
        left = self.near_the_end()
        status, body = self.server.post_json("/api/ekos/sequence", {"quick": self.QUICK})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "preconditions")
        exceeds = self.item(body, "exceeds_travel")
        self.assertIsNotNone(exceeds)
        self.assertEqual(exceeds["severity"], "warn")
        self.assertIn("about 52.7 min", exceeds["message"])
        self.assertIn(f"about {left:g} min of travel left", exceeds["message"])
        self.assertEqual(body["error"]["detail"]["estimate_min"], 52.7)
        self.assertEqual(body["error"]["detail"]["left_min"], left)
        self.assertEqual(self.quick_files(), [])                  # nothing written, nothing started
        self.assertNotIn("loadSequenceQueue", self.dbus_methods())
        self.assertIsNone(self.server.app.locks.holder("camera"))

    def test_accept_warnings_starts_it_anyway(self):
        self.write_template()
        self.make_server()
        self.near_the_end()
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"quick": self.QUICK, "accept_warnings": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["sequence"]["estimate_min"], 52.7)
        self.assertIn("start", self.dbus_methods())
        status, body = self.server.post_json("/api/ekos/sequence/stop")
        self.assertEqual(status, 200, body)

    def test_a_sequence_file_past_the_travel_is_refused(self):
        template = self.write_template()                         # 10 x 300 s Light: 50.5 min
        path = self.tmp / "sequences" / "long.esq"
        path.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
        self.make_server()
        self.near_the_end()
        status, body = self.server.post_json("/api/ekos/sequence", {"file": str(path)})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "preconditions")
        self.assertIsNotNone(self.item(body, "exceeds_travel"))
        self.assertEqual(body["error"]["detail"]["estimate_min"], 50.5)
        self.assertNotIn("loadSequenceQueue", self.dbus_methods())
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"file": str(path), "accept_warnings": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["sequence"]["estimate_min"], 50.5)

    def test_calibration_frames_are_exempt(self):
        template = self.write_template()
        text = template.read_text(encoding="utf-8").replace("<Type>Light</Type>", "<Type>Dark</Type>")
        template.write_text(text, encoding="utf-8")
        darks = self.tmp / "sequences" / "darks.esq"
        darks.write_text(text, encoding="utf-8")
        self.assertEqual(adp_ekos.esq_durations(darks)[1], 0.0)
        self.make_server()
        self.near_the_end()
        status, body = self.server.post_json("/api/ekos/sequence", {"file": str(darks)})
        self.assertEqual(status, 200, body)                       # no accept_warnings needed
        self.assertEqual(body["notes"], [])                       # no conditions at all
        self.assertEqual(body["sequence"]["estimate_min"], 50.5)
        self.server.post_json("/api/ekos/sequence/stop")
        status, body = self.server.post_json("/api/ekos/sequence", {"quick": self.QUICK})
        self.assertEqual(status, 200, body)                       # the template is a Dark job
        self.assertEqual(body["notes"], [])

    # ---- Item 1: an .esq may hold several <Job> elements
    def write_jobs(self, name, jobs):
        """An .esq with one <Job> per (target, type, exposure_s, count) tuple."""
        path = self.tmp / "sequences" / name
        lines = ["<?xml version='1.0' encoding='UTF-8'?>", "<SequenceQueue version='2.6'>"]
        for target, type_, exposure, count in jobs:
            lines += ["<Job>", f"<Exposure>{exposure:g}</Exposure>", f"<Type>{type_}</Type>",
                      f"<Count>{count}</Count>", f"<TargetName>{target}</TargetName>",
                      f"<FITSDirectory>{self.tmp / 'capture'}</FITSDirectory>", "</Job>"]
        lines.append("</SequenceQueue>")
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def test_read_esq_jobs_reads_every_job(self):
        self.write_template()
        two = self.write_jobs("two.esq", [("M42", "Light", 60, 50), ("M42", "Light", 120, 10)])
        jobs = adp_ekos.read_esq_jobs(two)
        self.assertEqual([job["exposure_s"] for job in jobs], [60.0, 120.0])
        self.assertEqual([job["count"] for job in jobs], [50, 10])
        self.assertEqual([job["type"] for job in jobs], ["Light", "Light"])
        self.assertEqual([job["target"] for job in jobs], ["M42", "M42"])
        self.assertEqual(adp_ekos.esq_frames(jobs), 60)
        self.assertEqual(adp_ekos.read_esq_jobs(self.tmp / "nope.esq"), [])

    def test_sequences_list_reports_every_job(self):
        """Item 1: the picker gets jobs: [...], not only the first <Job>."""
        self.write_template()
        self.write_jobs("two.esq", [("M42", "Light", 60, 50), ("M42", "Light", 120, 10)])
        self.make_server()
        status, body = self.server.get_json("/api/ekos/sequences")
        self.assertEqual(status, 200)
        entry = [item for item in body["sequences"] if item["name"] == "two.esq"][0]
        self.assertEqual([job["count"] for job in entry["jobs"]], [50, 10])
        self.assertNotIn("job", entry)                    # every caller migrated to jobs
        for item in body["sequences"]:
            self.assertIsInstance(item["jobs"], list)

    def test_multi_job_estimate_sums_every_job(self):
        """Item 1: count x (exposure + 3.2 s) over every job, in estimate_min and frames_planned."""
        self.write_template()
        two = self.write_jobs("two.esq", [("M42", "Light", 60, 50), ("M42", "Light", 120, 10)])
        self.make_server()
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"file": str(two), "accept_warnings": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["sequence"]["estimate_min"], round((50 * 63.2 + 10 * 123.2) / 60, 1))
        self.assertEqual(body["sequence"]["frames_planned"], 60)
        self.assertEqual(len(body["sequence"]["jobs"]), 2)

    def test_multi_job_travel_check_counts_the_light_jobs_only(self):
        """Item 1: a trailing Dark job needs no platform; its Light jobs still refuse the start."""
        self.write_template()
        light_dark = self.write_jobs("light-dark.esq", [("M42", "Light", 60, 50),
                                                        ("M42", "Dark", 60, 30)])
        dark_light = self.write_jobs("dark-light.esq", [("M42", "Dark", 60, 30),
                                                        ("M42", "Light", 60, 50)])
        self.assertAlmostEqual(adp_ekos.esq_durations(light_dark)[1], 50 * 63.2)
        self.assertAlmostEqual(adp_ekos.esq_durations(dark_light)[1], 80 * 63.2)
        self.make_server()
        left = self.near_the_end()
        status, body = self.server.post_json("/api/ekos/sequence", {"file": str(light_dark)})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "preconditions")
        self.assertIn(f"about {left:g} min of travel left", self.item(body, "exceeds_travel")["message"])
        # the 409 estimate_min is the whole file (the Dark job included); the travel item's
        # message carries the platform need (52.7 min)
        self.assertEqual(body["error"]["detail"]["estimate_min"],
                         round((50 * 63.2 + 30 * 63.2) / 60, 1))
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"file": str(light_dark), "accept_warnings": True})
        self.assertEqual(status, 200, body)
        # the estimate the app shows is the whole file, Dark job included
        self.assertEqual(body["sequence"]["estimate_min"], round((50 * 63.2 + 30 * 63.2) / 60, 1))
        self.server.post_json("/api/ekos/sequence/stop")
        status, body = self.server.post_json("/api/ekos/sequence", {"file": str(dark_light)})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["detail"]["estimate_min"], round(80 * 63.2 / 60, 1))

    def test_calibration_is_exempt_only_when_every_job_is_calibration(self):
        self.write_template()
        cal = self.write_jobs("cal.esq", [("d", "Dark", 60, 30), ("f", "Flat", 1, 30)])
        dark_light = self.write_jobs("dl.esq", [("d", "Dark", 60, 30), ("M42", "Light", 60, 50)])
        self.make_server()
        self.near_the_end()
        status, body = self.server.post_json("/api/ekos/sequence", {"file": str(cal)})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["notes"], [])
        self.assertEqual(body["sequence"]["estimate_min"], round((30 * 63.2 + 30 * 4.2) / 60, 1))
        self.server.post_json("/api/ekos/sequence/stop")
        status, body = self.server.post_json("/api/ekos/sequence", {"file": str(dark_light)})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "preconditions")
        self.assertIsNotNone(self.item(body, "exceeds_travel"))


class SequenceRunningTests(EkosTestBase):
    """A start clears Ekos' queue, so it is refused while any sequence runs there."""

    QUICK = {"quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True}

    def ekos_queue(self, queue, status):
        """What Ekos itself reports, whatever the app started."""
        self.dbus_state["capture"]["getSequenceQueueStatus"] = {"kind": "string", "value": queue}
        self.dbus_state["capture"]["properties"]["status"] = {"kind": "int32", "value": status}
        self.write_dbus_state()

    def assert_untouched(self):
        for method in ("clearSequenceQueue", "loadSequenceQueue", "start"):
            self.assertNotIn(method, self.dbus_methods())
        self.assertIsNone(self.server.app.locks.holder("camera"))
        self.assertEqual(sorted((self.tmp / "sequences").rglob("quick-*.esq")), [])

    def test_a_sequence_started_in_ekos_is_never_cleared(self):
        template = self.write_template()
        self.make_server(ADP_EKOS_CAPTURE_INTERVAL="600")
        self.assertFalse(self.service().sequence_active())       # polled while Ekos was idle...
        self.ekos_queue("Running", 2)                            # ...then started over VNC
        for body in (self.QUICK, {"file": str(template), "accept_warnings": True}):
            status, answer = self.server.post_json("/api/ekos/sequence", body)
            self.assertEqual(status, 409, answer)
            self.assertEqual(answer["error"]["code"], "sequence_running")
            self.assertEqual(answer["error"]["message"],
                             "an Ekos sequence is running: stop it first")
        self.assert_untouched()

    def test_a_sequence_ekos_still_runs_after_an_app_restart_is_never_cleared(self):
        self.write_template()
        self.ekos_queue("Paused", 4)
        self.make_server()
        status, body = self.server.post_json("/api/ekos/sequence", self.QUICK)
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "sequence_running")
        self.assert_untouched()

    def test_a_second_start_names_the_running_sequence(self):
        self.write_template()
        self.make_server()
        status, body = self.server.post_json("/api/ekos/sequence", self.QUICK)
        self.assertEqual(status, 200, body)
        name = body["sequence"]["name"]
        status, body = self.server.post_json("/api/ekos/sequence", self.QUICK)
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "sequence_running")
        self.assertIn(name, body["error"]["message"])
        self.assertEqual(self.dbus_methods().count("clearSequenceQueue"), 1)

    def test_a_finished_or_aborted_ekos_sequence_does_not_block(self):
        self.write_template()
        self.ekos_queue("Running", 2)
        self.make_server(ADP_EKOS_CAPTURE_INTERVAL="600")
        self.assertTrue(self.service().sequence_active())        # the last poll saw it running
        for queue, state in (("Complete", 19), ("Aborted", 6), ("Idle", 0), ("Invalid", 0)):
            with self.subTest(queue=queue):
                self.ekos_queue(queue, state)
                status, body = self.server.post_json("/api/ekos/sequence", self.QUICK)
                self.assertEqual(status, 200, body)
                self.server.post_json("/api/ekos/sequence/stop")

    def test_the_polled_state_decides_when_ekos_does_not_answer(self):
        self.write_template()
        self.ekos_queue("Running", 2)
        self.make_server(ADP_EKOS_CAPTURE_INTERVAL="600")
        self.dbus_state["errors"] = {"getSequenceQueueStatus": "no reply"}
        self.write_dbus_state()
        status, body = self.server.post_json("/api/ekos/sequence", self.QUICK)
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "sequence_running")
        self.assert_untouched()


class SequenceSsdTests(EkosTestBase):
    """A sequence that saves to the SSD never starts while the SSD is gone or hung."""

    QUICK = {"target": "M57", "exposure_s": 1, "count": 2}
    SHIPPED_DIR = "/Volumes/DragonSSD/Astrophotography/ekos"

    def write_esq(self, directory=None, type_="Light"):
        """The one saved .esq, which is also the quick template."""
        path = self.write_template(directory or self.SHIPPED_DIR)
        path.write_text(path.read_text(encoding="utf-8")
                        .replace("<Type>Light<", f"<Type>{type_}<"), encoding="utf-8")
        return path

    def start(self, **esq):
        """The server, its own poller stopped: every D-Bus call seen is the request's."""
        template = self.write_esq(**esq)
        self.make_server()
        self.service()._stop.set()
        self.service()._thread.join(timeout=5.0)
        return template

    def post(self, body):
        """POST a start; returns (status, body, the D-Bus methods called by that request)."""
        before = len(self.dbus_methods())
        status, answer = self.server.post_json("/api/ekos/sequence", body)
        return status, answer, self.dbus_methods()[before:]

    def assert_refused(self, body, ssd):
        status, answer, methods = self.post(body)
        self.assertEqual(status, 409, answer)
        error = answer["error"]
        self.assertEqual(error["code"], "ssd_unmounted")
        self.assertEqual(error["detail"]["ssd"], ssd)
        self.assertEqual([(item["code"], item["severity"], item["message"])
                          for item in error["detail"]["items"]],
                         [("ssd_unmounted", "error", error["message"])])
        self.assertIn("USB cable", error["message"])
        self.assertEqual(methods, [], "refused before any D-Bus call")
        self.assertIsNone(self.server.app.locks.holder("camera"))
        self.assertEqual(sorted((self.tmp / "sequences").rglob("quick-*.esq")), [])

    def test_absent_ssd_refuses_saved_and_quick_even_with_accept_warnings(self):
        template = self.start()                       # tmp/ssd does not exist: really "absent"
        self.assertEqual(self.server.app.storage.ssd_state(wait_s=5.0), "absent")
        for accept in (True, ["ssd_unmounted"], None):
            for start in ({"file": str(template)}, {"quick": self.QUICK}):
                with self.subTest(accept=accept, start=start):
                    self.assert_refused({**start, "accept_warnings": accept}, "absent")

    def test_darks_and_flats_are_refused_too(self):
        self.start()
        for type_ in ("Dark", "Flat"):
            with self.subTest(type=type_):
                template = self.write_esq(type_=type_)
                self.assertEqual(adp_ekos.esq_durations(template)[1], 0.0)
                self.assert_refused({"file": str(template)}, "absent")
                self.assert_refused({"quick": self.QUICK}, "absent")

    def test_a_configured_ssd_root_and_a_second_job_count(self):
        self.start(directory=self.tmp / "capture")
        both = self.tmp / "sequences" / "both.esq"
        jobs = "".join(f"<Job><Exposure>1</Exposure><Type>Light</Type><Count>1</Count>"
                       f"<FITSDirectory>{directory}</FITSDirectory></Job>"
                       for directory in (self.tmp / "capture", self.tmp / "ssd" / "x"))
        both.write_text(f"<SequenceQueue version='2.6'>{jobs}</SequenceQueue>", encoding="utf-8")
        self.assert_refused({"file": str(both), "accept_warnings": True}, "absent")

    def test_a_hung_ssd_is_refused_in_bounded_time(self):
        template = self.start()
        release = threading.Event()
        self.addCleanup(release.set)
        storage = self.server.app.storage
        support.wait_until(lambda: storage._probe.snapshot()[2] is None, what="an idle probe")
        with mock.patch.object(adp_ekos, "SEQUENCE_SSD_WAIT_S", 0.3), \
             mock.patch.object(storage._probe, "_fn", side_effect=lambda: release.wait(20)), \
             mock.patch.object(storage._probe, "_value", None), \
             mock.patch.object(storage._probe, "_done_at", None):
            began = time.monotonic()
            self.assert_refused({"file": str(template), "accept_warnings": True}, "stale")
            self.assertLess(time.monotonic() - began, 3.0)
            release.set()
            support.wait_until(lambda: storage._probe.snapshot()[2] is None, what="the probe's end")

    def test_a_working_ssd_or_another_folder_starts(self):
        self.start()
        for state, directory in (("ok", None), ("no_tree", None), ("absent", self.tmp / "capture"),
                                 ("stale", "/Volumes/DragonSSD-old/ekos")):
            with self.subTest(state=state, directory=directory), \
                 mock.patch.object(self.server.app.storage, "ssd_state", return_value=state):
                template = self.write_esq(directory)
                status, body, methods = self.post({"file": str(template), "accept_warnings": True})
                self.assertEqual(status, 200, body)
                self.assertIn("loadSequenceQueue", methods)
                self.server.post_json("/api/ekos/sequence/stop")


class CaptureDirScanTests(EkosTestBase):
    """The folder fallback finds frames where Ekos writes them and never touches a hung SSD."""

    def frame(self, relative, age_s=0.0, root=None):
        path = (root or self.tmp / "capture") / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"FITS")
        when = time.time() - age_s
        os.utime(path, (when, when))
        return path

    def idle_service(self, **extra):
        """A service whose own poller stays out of the way."""
        self.make_server(ADP_EKOS_PROGRESS="dir", ADP_EKOS_CAPTURE_INTERVAL="600", **extra)
        return self.service()

    def running(self, service, frames=3):
        service._seq = {"name": "x.esq", "frames_planned": frames, "started_epoch": time.time() - 5}
        self.addCleanup(setattr, service, "_seq", None)

    def test_frames_in_the_target_and_type_folders_are_counted(self):
        self.frame("M57/Light/old.fits", age_s=3600)
        self.frame("M42/Light/old.fits", age_s=7200)
        service = self.idle_service()
        self.running(service)
        capture = service._poll_capture_dir()
        self.assertEqual((capture["frame"], capture["state"]), (0, "Running"))   # old ones are not new
        self.frame("root.fits", age_s=2)
        self.frame("M57/flat.fit", age_s=1)
        capture = service._poll_capture_dir()
        self.assertEqual((capture["frame"], capture["state"]), (2, "Running"))
        newest = self.frame("M57/Light/new.fits")
        self.frame("M57/Light/deeper/too-deep.fits")
        self.frame("M57/Light/._new.fits")                       # macOS metadata on the exFAT SSD
        self.frame("M57/Light/notes.txt")
        elsewhere = self.frame("a/b.fits", root=self.tmp / "elsewhere")
        (self.tmp / "capture" / "link").symlink_to(elsewhere.parent)
        capture = service._poll_capture_dir()
        self.assertEqual((capture["frame"], capture["state"]), (3, "Complete"))
        self.assertEqual(capture["last_frame"]["path"], str(newest))

    def test_without_a_sequence_no_frame_is_reported_as_new(self):
        self.frame("M57/Light/old.fits", age_s=3600)
        capture = self.idle_service()._poll_capture_dir()
        self.assertEqual(capture["state"], "Idle")
        self.assertIsNone(capture["frame"])

    def test_the_scan_is_bounded_and_reads_the_newest_folders_first(self):
        now = time.time()
        for index in range(6):
            for number in range(3):
                self.frame(f"t{index}/Light/{number}.fits", age_s=5000)
            for folder in (f"t{index}/Light", f"t{index}"):
                os.utime(self.tmp / "capture" / folder, (now - 1000 + index, now - 1000 + index))
        with mock.patch.object(adp_ekos, "DIR_SCAN_LIMIT", 15):  # 6 targets + 6 types + 3 frames
            count, newest = adp_ekos.scan_frames(self.tmp / "capture", 0.0)
        self.assertEqual(count, 3)
        self.assertIn("/t5/Light/", newest[0])

    def test_folders_that_vanish_are_skipped(self):
        self.frame("M57/Light/1.fits")
        real = os.scandir

        def scandir(path):
            if str(path).endswith("gone"):
                raise FileNotFoundError(path)
            return real(path)

        (self.tmp / "capture" / "gone").mkdir()
        with mock.patch.object(adp_ekos.os, "scandir", scandir):
            self.assertEqual(adp_ekos.scan_frames(self.tmp / "capture", 0.0)[0], 1)
            self.assertIsNone(adp_ekos.scan_frames(self.tmp / "capture" / "gone", 0.0))

    def test_the_ssd_is_not_touched_unless_it_answers(self):
        ssd_ekos = self.tmp / "ssd" / "Astrophotography" / "ekos"
        self.frame("M57/Light/1.fits", root=ssd_ekos)
        service = self.idle_service(ADP_EKOS_CAPTURE_DIR=str(ssd_ekos))
        self.running(service)
        scanned = []
        real = os.scandir

        def scandir(path):
            scanned.append(str(path))
            return real(path)

        with mock.patch.object(adp_ekos.os, "scandir", scandir):
            for state in ("absent", "stale", "no_tree"):
                with mock.patch.object(self.server.app.storage, "ssd_state", return_value=state):
                    capture = service._poll_capture_dir()
                self.assertEqual((capture["frame"], capture["last_frame"]), (None, None), state)
                self.assertEqual(capture["state"], "Running")    # unknown, not finished
            self.assertEqual(scanned, [])
            with mock.patch.object(self.server.app.storage, "ssd_state", return_value="ok"):
                self.assertEqual(service._poll_capture_dir()["frame"], 1)

    def test_a_hung_ssd_never_blocks_the_poll_or_capture_dir(self):
        service = self.idle_service(ADP_EKOS_CAPTURE_DIR="")
        self.running(service)
        storage = self.server.app.storage
        support.wait_until(lambda: storage._probe.snapshot()[2] is None, what="an idle probe")
        release = threading.Event()
        self.addCleanup(release.set)
        ssd = str(self.tmp / "ssd")
        touched = []
        real = Path.is_dir

        def is_dir(path, *args, **kwargs):
            if str(path).startswith(ssd):
                touched.append(str(path))
            return real(path, *args, **kwargs)

        with mock.patch.object(storage._probe, "_fn", side_effect=lambda: release.wait(20)), \
             mock.patch.object(storage._probe, "_value", None), \
             mock.patch.object(storage._probe, "_done_at", None), \
             mock.patch.object(Path, "is_dir", is_dir):
            began = time.monotonic()
            service._poll_capture_dir()
            found = adp_ekos.capture_dir(self.server.app)
            self.assertLess(time.monotonic() - began, 5.0)
            release.set()
            support.wait_until(lambda: storage._probe.snapshot()[2] is None, what="the probe's end")
        self.assertEqual(touched, [])
        self.assertFalse(str(found or "").startswith(ssd))


class SequencePreconditionTests(EkosTestBase):
    """3.3: every unmet condition as its own code, info items as notes, acceptance to override."""

    QUICK = {"target": "M57", "exposure_s": 1, "count": 2}            # 2 x 4.2 s

    def setUp(self):
        super().setUp()
        self.mount = mount_indi.FakeMountServer().start()
        self.addCleanup(self.mount.stop)

    def start_mount(self, features=("adp_ekos",)):
        self.make_server(features=features, indi_port=self.mount.port)
        support.wait_until(lambda: self.server.app.indi.mount_view()["reachable"], timeout=5.0,
                           what="the fake mount")

    def codes(self, body) -> list:
        return [entry["code"] for entry in body["error"]["detail"]["items"]]

    def mark_position_synced(self) -> None:
        app = self.server.app
        app.state.set(adp_whereami.STATE_SYNC,
                      {"job_id": "j", "ra_h": 1.0, "dec_deg": 2.0, "synced_at": adp_app.utc_iso(),
                       "mono_s": app.boot(), "boot_id": support.TEST_BOOT_ID, "mcp": {}, "indi": {}})

    def test_codes_from_a_reachable_tracking_mount(self):
        self.write_template()
        self.start_mount()
        status, body = self.server.post_json("/api/ekos/sequence", {"quick": self.QUICK})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "preconditions")
        self.assertEqual(self.codes(body),
                         ["position_not_synced", "travel_not_reset", "not_guiding",
                          "no_alignment_tonight"])
        self.assertEqual([entry["severity"] for entry in body["error"]["detail"]["items"]],
                         ["warn", "warn", "info", "info"])
        # accept_warnings must be true or a list of codes (F6): anything else is a 400
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"quick": self.QUICK, "accept_warnings": 1})
        self.assertEqual(status, 400, body)

    def test_info_only_conditions_never_refuse_and_come_back_as_notes(self):
        self.write_template()
        self.start_mount()
        self.server.app.travel.reset()               # reset first...
        self.mark_position_synced()                  # ...so the sync is newer than the reset
        status, body = self.server.post_json("/api/ekos/sequence", {"quick": self.QUICK})
        self.assertEqual(status, 200, body)
        self.assertEqual([note["code"] for note in body["notes"]],
                         ["not_guiding", "no_alignment_tonight"])
        self.assertEqual({note["severity"] for note in body["notes"]}, {"info"})
        self.assertEqual(body["sequence"]["estimate_min"], 0.1)
        self.server.post_json("/api/ekos/sequence/stop")

    def test_a_lost_guide_star_is_not_guiding(self):
        self.write_template()
        self.start_mount()
        lost = {"running": True, "connected": True, "state": "LostLock"}
        with mock.patch.object(self.service().phd2, "status", return_value=lost):
            self.assertTrue(adp_ekos.phd2_state(self.server.app)["guiding"])     # refuses a nudge
            items = self.service()._sequence_preconditions(
                {"accept_warnings": True}, platform_s=8.4, total_s=8.4)["notes"]
        note = [item for item in items if item["code"] == "not_guiding"][0]
        self.assertIn("the guide star was lost", note["message"])

    def test_not_tracking_and_mount_error_codes(self):
        self.write_template()
        self.start_mount()
        self.mount.fault()                           # under-pole limit: error set, tracking off
        support.wait_until(lambda: self.server.app.indi.mount_view()["tracking"] is False,
                           timeout=5.0, what="the fault")
        status, body = self.server.post_json("/api/ekos/sequence", {"quick": self.QUICK})
        self.assertEqual(status, 409, body)
        self.assertIn("not_tracking", self.codes(body))
        self.assertIn("mount_error", self.codes(body))
        not_tracking = [entry for entry in body["error"]["detail"]["items"]
                        if entry["code"] == "not_tracking"][0]
        self.assertIn("Reset mount position", not_tracking["message"])
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"quick": self.QUICK, "accept_warnings": True})
        self.assertEqual(status, 200, body)          # warnings never block the start
        self.server.post_json("/api/ekos/sequence/stop")

    def test_sequence_start_sets_the_framing_target(self):
        self.write_template()
        self.start_mount(features=("adp_ekos", "adp_whereami"))
        app = self.server.app
        app.travel.reset()
        self.mark_position_synced()
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"quick": {"target": "M42", "exposure_s": 1, "count": 2}})
        self.assertEqual(status, 200, body)
        target = app.state.get("whereami.target")
        self.assertEqual(target["name"], "M42")
        self.assertEqual(target["source"], "sequence")
        self.assertEqual(target["boot_id"], support.TEST_BOOT_ID)
        offline = adp_whereami.lookup_offline("M42")
        self.assertAlmostEqual(target["ra_h"], offline["ra_h"], places=6)
        _, status_body = self.server.get_json("/api/status")
        self.assertEqual(status_body["whereami"]["target_source"], "sequence")
        self.server.post_json("/api/ekos/sequence/stop")

    def test_a_newer_user_target_is_kept_for_the_match_sheet(self):
        self.write_template()
        self.start_mount(features=("adp_ekos", "adp_whereami"))
        app = self.server.app
        app.travel.reset()
        self.mark_position_synced()
        status, body = self.server.post_json("/api/whereami/target", {"name": "M57"})
        self.assertEqual(status, 200, body)
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"quick": {"target": "M42", "exposure_s": 1, "count": 2}})
        self.assertEqual(status, 200, body)
        target = app.state.get("whereami.target")
        self.assertEqual(target["name"], "M57")      # the user's newer target stays put
        self.assertEqual(target["source"], "app")
        _, status_body = self.server.get_json("/api/status")
        self.assertEqual(status_body["whereami"]["target_source"], "user")
        self.server.post_json("/api/ekos/sequence/stop")

    def test_a_target_older_than_the_travel_reset_is_replaced(self):
        self.write_template()
        self.start_mount(features=("adp_ekos", "adp_whereami"))
        app = self.server.app
        self.mark_position_synced()
        status, body = self.server.post_json("/api/whereami/target", {"name": "M57"})
        self.assertEqual(status, 200, body)
        app.travel.reset()                           # the Dob was rewound after the target was set
        self.mark_position_synced()                  # a fresh sync after the rewind: position is fine
        status, body = self.server.post_json(
            "/api/ekos/sequence", {"quick": {"target": "M42", "exposure_s": 1, "count": 2}})
        self.assertEqual(status, 200, body)
        target = app.state.get("whereami.target")
        self.assertEqual(target["name"], "M42")
        self.assertEqual(target["source"], "sequence")
        self.server.post_json("/api/ekos/sequence/stop")


KSTARS_SCRIPT = """
    import json, os, signal, subprocess, sys, time
    STATE = {state!r}
    RUNS = {runs!r}
    INDISERVER = {indiserver!r}

    def owner(value):
        with open(STATE, encoding="utf-8") as handle:
            state = json.load(handle)
        state["name_owner"] = value
        tmp = STATE + ".kstars"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
        os.replace(tmp, STATE)

    def term(*_args):
        owner(False)
        sys.exit(0)

    signal.signal(signal.SIGTERM, term)
    child = None
    if INDISERVER:
        # KStars starts indiserver; in its own session here, so it outlives a group kill
        child = subprocess.Popen([INDISERVER, "300"], start_new_session=True)
    with open(RUNS, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({{"pid": os.getpid(), "indiserver": child.pid if child else None}})
                     + "\\n")
    owner(True)
    time.sleep(120)
    """


class EkosRestartTests(EkosTestBase):
    """POST /api/ekos/restart: a fresh KStars + indiserver instead of the stuck or crashed one."""

    def setUp(self):
        super().setUp()
        self.runs_path = self.tmp / "kstars-runs.ndjson"
        self.dbus_state["name_owner"] = False
        # Ekos' own queue stays idle, also after a start: the restart checks sequence_active(),
        # which counts a queue started inside Ekos too
        self.dbus_state["capture"]["getSequenceQueueStatus"]["value"] = "Idle"
        self.dbus_state["capture"]["properties"]["status"]["value"] = 0     # Capture: Idle
        self.write_dbus_state()

    def tearDown(self):
        self.kill_runs()                 # before the base class removes the tmp dir (the run list)
        super().tearDown()

    def write_kstars(self, indiserver: str = ""):
        support.write_script(self.tmp / "bin", "kstars", KSTARS_SCRIPT.format(
            state=str(self.tmp / "dbus-state.json"), runs=str(self.runs_path),
            indiserver=indiserver))

    def runs(self) -> list[dict]:
        if not self.runs_path.exists():
            return []
        return [json.loads(line) for line in self.runs_path.read_text(encoding="utf-8").splitlines()
                if line]

    def kill_runs(self):
        for run in self.runs():
            for pid in (run["pid"], run.get("indiserver")):
                if pid:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass

    @staticmethod
    def alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    def systemctl_modes(self) -> list[str]:
        path = self.tmp / "systemd" / "systemctl.ndjson"
        if not path.exists():
            return []
        return [json.loads(line)["mode"] for line in path.read_text(encoding="utf-8").splitlines()
                if line]

    def start_unit_server(self, **extra):
        self.make_server(ADP_EKOS_KSTARS_WAIT="8.0", **self.systemd_fakes(), **extra)
        status, body = self.server.post_json("/api/ekos/start")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["launched"])
        self.assertEqual(len(self.runs()), 1)

    def test_restart_needs_confirm(self):
        self.make_server()
        status, body = self.server.post_json("/api/ekos/restart", {})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"]["code"], "confirm_required")

    def test_restart_with_every_usb_device_gone_is_refused_unless_forced(self):
        # H12: a fresh KStars finds no camera and no mount; the cure is a reboot
        self.make_server()
        self.server.app.usb_dead = lambda: True
        status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "usb_dead")
        self.assertIn("reboot the Pi", body["error"]["message"])
        self.assertEqual(body["error"]["detail"], {"force": "restart anyway"})
        self.assertEqual(self.runs(), [])
        self.assertNotIn("stop", self.dbus_methods())
        status, body = self.server.post_json("/api/ekos/restart", {"confirm": True, "force": True})
        self.assertNotEqual((body.get("error") or {}).get("code"), "usb_dead", body)

    def test_restart_stops_the_unit_and_starts_a_new_kstars(self):
        self.write_kstars()
        self.start_unit_server()
        first = self.runs()[0]["pid"]
        status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 200, body)
        self.assertIs(body["restarted"], True)
        self.assertEqual(set(body), {"kstars", "ekos", "mount", "camera", "profile", "launched",
                                     "detail", "restarted", "stopped"})
        self.assertTrue(body["launched"])
        self.assertEqual(body["stopped"], {"ekos_stop": True, "unit": "active", "child": False,
                                           "indiserver_killed": [], "camera_lock_released": False})
        runs = self.runs()
        self.assertEqual(len(runs), 2)
        support.wait_until(lambda: not self.alive(first), timeout=3.0, what="the old KStars to end")
        self.assertTrue(self.alive(runs[1]["pid"]))
        modes = self.systemctl_modes()
        self.assertLess(modes.index("stop"), modes.index("reset-failed"))
        methods = self.dbus_methods()
        stop_at = methods.index("stop")
        self.assertIn("setProfile", methods[stop_at:])
        self.assertIn("connectDevices", methods[stop_at:])
        self.assertEqual([record["unit"] for record in self.launch_records()],
                         ["adp-kstars", "adp-kstars"])

    def test_restart_after_kstars_crashed_resets_the_failed_unit(self):
        self.write_kstars()
        self.start_unit_server()
        os.kill(self.runs()[0]["pid"], signal.SIGKILL)       # the libindi assertion, more or less
        self.dbus_state["name_owner"] = False
        self.write_dbus_state()
        support.wait_until(lambda: self.service()._unit_state("adp-kstars") == "failed",
                           timeout=3.0, what="the unit to fail")
        status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["stopped"]["unit"], "failed")
        self.assertFalse(body["stopped"]["ekos_stop"])           # nothing was there to answer
        self.assertIn("reset-failed", self.systemctl_modes())
        self.assertEqual(len(self.runs()), 2)

    def test_restart_kills_only_the_indiserver_that_kstars_started(self):
        import subprocess

        # a symlink to sleep: the process is *named* indiserver, which is what pgrep -x matches
        fake_indiserver = self.tmp / "bin" / "indiserver"
        os.symlink("/bin/sleep", fake_indiserver)
        other = subprocess.Popen([str(fake_indiserver), "300"])       # dragon-capture's own server
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        self.write_kstars(indiserver=str(fake_indiserver))
        self.start_unit_server()
        run = self.runs()[0]
        support.wait_until(lambda: run["indiserver"] in self.service()._pids("-x", "indiserver"),
                           timeout=3.0, what="pgrep to see the fake indiserver")
        status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["stopped"]["indiserver_killed"], [run["indiserver"]])
        support.wait_until(lambda: run["indiserver"] not in self.service()._pids("-x", "indiserver"),
                           timeout=3.0, what="the old indiserver to end")
        self.assertIsNone(other.poll())                          # someone else's: never touched

    def test_restart_is_refused_while_a_sequence_runs_unless_forced(self):
        self.write_template()
        self.write_kstars()
        self.start_unit_server(ADP_EKOS_PROGRESS="dir")
        status, body = self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 5}, "accept_warnings": True})
        self.assertEqual(status, 200, body)
        holder = self.server.app.locks.holder("camera")
        self.assertTrue(holder)
        status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "sequence_running")
        self.assertEqual(len(self.runs()), 1)
        self.assertNotIn("stop", self.systemctl_modes())
        self.assertEqual(self.server.app.locks.holder("camera"), holder)
        status, body = self.server.post_json("/api/ekos/restart", {"confirm": True, "force": True})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["stopped"]["camera_lock_released"])
        self.assertIsNone(self.server.app.locks.holder("camera"))
        self.assertIsNone(self.service().status()["sequence"])
        self.assertEqual(self.service().status()["sequence_last"]["ended_state"], "Stopped")
        self.assertEqual(len(self.runs()), 2)

    def test_restart_is_refused_while_phd2_guides_unless_forced(self):
        self.phd2 = ekos_fake_phd2.FakePhd2Server(connected=True, app_state="Guiding").start()
        self.addCleanup(self.phd2.stop)
        self.write_kstars()
        self.start_unit_server(ADP_PHD2_PORT=str(self.phd2.port))
        support.wait_until(self.service().guiding_active, timeout=3.0, what="PHD2 guiding")
        status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "phd2_guiding")
        self.assertEqual(len(self.runs()), 1)
        status, body = self.server.post_json("/api/ekos/restart", {"confirm": True, "force": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(len(self.runs()), 2)

    def test_restart_with_the_plain_child_fallback(self):
        self.write_kstars()
        self.make_server(ADP_EKOS_KSTARS_WAIT="8.0")             # ADP_SYSTEMD_RUN="": plain child
        status, body = self.server.post_json("/api/ekos/start")
        self.assertEqual(status, 200, body)
        first = self.runs()[0]["pid"]
        status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 200, body)
        self.assertIs(body["restarted"], True)
        self.assertEqual(body["stopped"]["child"], True)
        self.assertIsNone(body["stopped"]["unit"])
        self.assertFalse(self.alive(first))
        runs = self.runs()
        self.assertEqual(len(runs), 2)
        self.assertEqual(self.service()._processes["kstars"].pid, runs[1]["pid"])

    def test_a_kstars_the_app_did_not_start_is_never_killed(self):
        self.dbus_state["name_owner"] = True                     # KStars from the desktop
        self.write_dbus_state()
        with mock.patch.object(adp_ekos, "RESTART_DOWN_WAIT_S", 0.3):
            self.make_server()
            status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "kstars_foreign")
        self.assertEqual(body["error"]["message"],
                         "KStars was started outside the app: close it in the desktop, then tap "
                         "Start Ekos")
        methods = self.dbus_methods()
        self.assertNotIn("stop", methods)        # decided first: that session's Ekos is untouched
        self.assertNotIn("setProfile", methods)

    def test_a_desktop_kstars_beside_a_failed_app_unit_is_foreign(self):
        # the app's KStars crashed (unit failed); the KStars now on the bus is someone else's
        self.write_kstars()
        self.start_unit_server()
        os.kill(self.runs()[0]["pid"], signal.SIGKILL)
        support.wait_until(lambda: self.service()._unit_state("adp-kstars") == "failed",
                           timeout=3.0, what="the unit to fail")
        self.dbus_state["name_owner"] = True                     # a desktop KStars appears
        self.write_dbus_state()
        before = len(self.dbus_methods())
        status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "kstars_foreign")
        self.assertNotIn("stop", self.dbus_methods()[before:])
        self.assertNotIn("stop", self.systemctl_modes())

    def test_a_failing_systemctl_is_503_and_never_called_foreign(self):
        self.write_kstars()
        self.start_unit_server()
        broken = self.tmp / "bin" / "broken-systemctl"
        broken.write_text("#!/bin/sh\necho 'Failed to connect to bus' >&2\nexit 1\n",
                          encoding="utf-8")
        broken.chmod(0o755)
        before = len(self.dbus_methods())
        with mock.patch.dict(os.environ, {"ADP_SYSTEMCTL": str(broken)}), \
                mock.patch.object(adp_ekos, "RESTART_DOWN_WAIT_S", 0.3):
            status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "systemd_unavailable")
        self.assertIn("systemctl --user failed", body["error"]["message"])
        self.assertNotIn("stop", self.dbus_methods()[before:])
        self.assertEqual(len(self.runs()), 1)
        self.assertTrue(self.alive(self.runs()[0]["pid"]))

    # --- the restart must not pull INDI from under motion or a capture ("force" never overrides)
    def test_restart_is_refused_while_the_motion_lock_is_held_even_forced(self):
        self.write_kstars()
        self.start_unit_server()
        self.assertTrue(self.server.app.locks.acquire("motion", "hold west"))
        try:
            status, body = self.server.post_json("/api/ekos/restart",
                                                 {"confirm": True, "force": True})
        finally:
            self.server.app.locks.release("motion", "hold west")
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "motion_busy")
        self.assertEqual(len(self.runs()), 1)
        self.assertNotIn("stop", self.systemctl_modes())

    def test_restart_is_refused_while_a_hold_or_step_is_in_flight_even_forced(self):
        self.write_kstars()
        self.start_unit_server()
        with self.server.app.motion_op():
            status, body = self.server.post_json("/api/ekos/restart",
                                                 {"confirm": True, "force": True})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "motion_busy")
        self.assertEqual(len(self.runs()), 1)

    def test_restart_is_refused_while_another_job_has_the_camera_even_forced(self):
        self.write_kstars()
        self.start_unit_server()
        self.assertTrue(self.server.app.locks.acquire("camera", "dragon-capture"))
        try:
            status, body = self.server.post_json("/api/ekos/restart",
                                                 {"confirm": True, "force": True})
        finally:
            self.server.app.locks.release("camera", "dragon-capture")
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "camera_busy")
        self.assertIn("dragon-capture", body["error"]["message"])
        self.assertEqual(len(self.runs()), 1)
        self.assertNotIn("stop", self.systemctl_modes())

    def test_a_sequence_started_inside_ekos_also_needs_force(self):
        self.write_kstars()
        self.start_unit_server()
        self.assertIsNone(self.service().status()["sequence"])   # not one the app started
        with mock.patch.object(self.service(), "sequence_active", return_value=True):
            status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "sequence_running")
        self.assertEqual(len(self.runs()), 1)

    def test_restart_sends_motion_off_before_stopping_anything(self):
        self.write_kstars()
        self.start_unit_server()
        order = []
        real_dbus_call = self.service().dbus.call

        def record_call(*args, **kwargs):
            if len(args) > 2 and args[2] == "stop":
                order.append("ekos_stop")
            return real_dbus_call(*args, **kwargs)

        with mock.patch.object(self.server.app, "motion_stop",
                               side_effect=lambda: order.append("motion_off") or {}), \
                mock.patch.object(self.service().dbus, "call", side_effect=record_call):
            status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(order[:2], ["motion_off", "ekos_stop"])
        self.assertIsNone(self.server.app.locks.holder("motion"))   # released after the stop

    # --- Start Ekos and Restart KStars exclude each other
    def test_start_is_refused_while_a_restart_runs(self):
        self.write_kstars()
        self.start_unit_server()
        service = self.service()
        entered, release = threading.Event(), threading.Event()
        real_stop = service._stop_kstars

        def slow_stop():
            entered.set()
            release.wait(10.0)
            return real_stop()

        service._stop_kstars = slow_stop
        result = []
        thread = threading.Thread(target=lambda: result.append(self.server.post_json(
            "/api/ekos/restart", {"confirm": True}, timeout=30.0)), daemon=True)
        thread.start()
        try:
            self.assertTrue(entered.wait(5.0))
            status, body = self.server.post_json("/api/ekos/start")
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "kstars_restarting")
        finally:
            release.set()
            thread.join(30.0)
        self.assertEqual(result[0][0], 200, result)
        self.assertEqual(len(self.runs()), 2)
        status, body = self.server.post_json("/api/ekos/start")    # free again afterwards
        self.assertEqual(status, 200, body)

    def test_restart_is_refused_while_a_start_runs(self):
        self.write_kstars()
        self.start_unit_server()
        service = self.service()
        entered, release = threading.Event(), threading.Event()
        real_start = service._start_ekos

        def slow_start():
            entered.set()
            release.wait(10.0)
            return real_start()

        service._start_ekos = slow_start
        result = []
        thread = threading.Thread(target=lambda: result.append(self.server.post_json(
            "/api/ekos/start", timeout=30.0)), daemon=True)
        thread.start()
        try:
            self.assertTrue(entered.wait(5.0))
            status, body = self.server.post_json("/api/ekos/restart", {"confirm": True})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "kstars_starting")
        finally:
            release.set()
            thread.join(30.0)
        self.assertEqual(result[0][0], 200, result)
        self.assertEqual(len(self.runs()), 1)

    def test_start_names_the_restart_when_connect_devices_times_out(self):
        # bench 2026-11-13: "starting Ekos: dbus-send connectDevices timed out"
        self.dbus_state["name_owner"] = True
        self.dbus_state["delays"] = {"connectDevices": 6.0}
        self.write_dbus_state()
        self.make_server(ADP_EKOS_DBUS_TIMEOUT="2.0")
        status, body = self.server.post_json("/api/ekos/start", timeout=30.0)
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "ekos_unavailable")
        self.assertEqual(body["error"]["message"],
                         "starting Ekos: dbus-send connectDevices timed out; tap Restart KStars")

    def test_start_names_the_restart_when_the_unit_is_failed(self):
        support.write_script(self.tmp / "bin", "kstars", """
            import os
            os.abort()
            """)
        self.make_server(ADP_EKOS_KSTARS_WAIT="30", **self.systemd_fakes())
        status, body = self.server.post_json("/api/ekos/start")
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "kstars_unavailable")
        self.assertEqual(body["error"]["message"],
                         "KStars exited during start (SIGABRT); check the KStars window; "
                         "tap Restart KStars")


class SequenceWatchdogTests(EkosTestBase):
    """F21: a started sequence with no first frame after exposure + 15 s warns once."""

    def test_start_sets_the_first_frame_deadline(self):
        self.write_template()
        self.make_server()
        self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        sequence = self.service().status()["sequence"]
        self.assertFalse(sequence["no_frame_alerted"])
        self.assertAlmostEqual(sequence["first_frame_by_epoch"] - time.time(),
                               60 + adp_ekos.FIRST_FRAME_GRACE_S, delta=10)

    def test_watchdog_warns_once_when_no_frame_arrives(self):
        self.make_server()
        service = self.service()
        service._seq = {"name": "quick-M57-1.esq", "first_frame_by_epoch": time.time() - 1.0,
                        "no_frame_alerted": False}
        service._check_sequence_watchdog({"frame": 0, "state": "Running"})
        alerts = [a for a in self.server.app.alerts.recent(20) if a["kind"] == "sequence_no_frame"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["level"], "warn")
        self.assertIn("quick-M57-1.esq", alerts[0]["message"])
        self.assertIn("Stop", alerts[0]["message"])
        service._check_sequence_watchdog({"frame": 0, "state": "Running"})
        alerts = [a for a in self.server.app.alerts.recent(20) if a["kind"] == "sequence_no_frame"]
        self.assertEqual(len(alerts), 1)                      # one alert per start

    def test_watchdog_silent_before_the_deadline_or_once_a_frame_arrives(self):
        self.make_server()
        service = self.service()
        service._seq = {"name": "x.esq", "first_frame_by_epoch": time.time() + 100,
                        "no_frame_alerted": False}
        service._check_sequence_watchdog({"frame": 0})
        service._seq["first_frame_by_epoch"] = time.time() - 1.0
        service._check_sequence_watchdog({"frame": 1})        # the first frame is counted
        alerts = [a for a in self.server.app.alerts.recent(20) if a["kind"] == "sequence_no_frame"]
        self.assertEqual(alerts, [])

    def test_watchdog_is_cancelled_by_stop(self):
        self.make_server()
        service = self.service()
        service._seq = {"name": "x.esq", "first_frame_by_epoch": time.time() - 1.0,
                        "no_frame_alerted": False}
        service._seq = None                                   # stopped before the deadline
        service._check_sequence_watchdog({"frame": 0})
        self.assertEqual([a for a in self.server.app.alerts.recent(20)
                          if a["kind"] == "sequence_no_frame"], [])

    def test_poller_warns_when_no_frame_arrives(self):
        self.dbus_state["capture"]["getJobImageProgress"]["value"] = 0
        self.write_dbus_state()
        self.write_template()
        self.make_server()
        self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        self.service()._seq["first_frame_by_epoch"] = time.time() - 1.0     # fake clock
        support.wait_until(lambda: any(a["kind"] == "sequence_no_frame"
                                       for a in self.server.app.alerts.recent(20)),
                           timeout=5.0, what="the no-frame alert")


class TravelHookTests(EkosTestBase):
    """F6: register() wires the sequence/guiding travel stop hooks and activity probes."""

    def test_travel_hooks_and_probes_are_registered(self):
        # create=True: the core half of the contract (App.add_travel_stop_hook/probe) lands in the
        # same wave, so this pins the names + order before the core method exists
        with mock.patch.object(adp_app.App, "add_travel_stop_hook", create=True) as stop_hook, \
             mock.patch.object(adp_app.App, "add_travel_activity_probe", create=True) as probe:
            self.make_server()
            self.assertEqual([call.args[0] for call in stop_hook.call_args_list],
                             ["sequence", "guiding"])
            self.assertEqual([call.args[0] for call in probe.call_args_list],
                             ["sequence", "guiding"])

    def test_sequence_probe_and_hook_report_nothing_when_idle(self):
        self.make_server(ADP_EKOS_PROGRESS="dir")
        service = self.service()
        self.assertFalse(service.sequence_active())
        self.assertEqual(service.stop_sequence_hook(),
                         {"stopped": False, "detail": "no Ekos sequence is running"})
        self.assertNotIn("stop", self.dbus_methods())

    def test_sequence_stop_hook_stops_and_is_idempotent(self):
        self.write_template()
        self.make_server(ADP_EKOS_PROGRESS="dir")
        service = self.service()
        self.server.post_json("/api/ekos/sequence", {
            "quick": {"target": "M57", "exposure_s": 60, "count": 50}, "accept_warnings": True})
        self.assertTrue(service.sequence_active())
        result = service.stop_sequence_hook()
        self.assertEqual(result["stopped"], True, result)
        self.assertIn("stopped the Ekos sequence", result["detail"])
        self.assertIn("stop", self.dbus_methods())
        self.assertIsNone(service.status()["sequence"])
        self.assertIsNone(self.server.app.locks.holder("camera"))
        again = service.stop_sequence_hook()
        self.assertEqual(again["stopped"], False)
        self.assertIn("no Ekos sequence", again["detail"])

    def test_guiding_probe_and_stop_hook(self):
        self.phd2 = ekos_fake_phd2.FakePhd2Server().start()
        self.addCleanup(self.phd2.stop)
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port), ADP_EKOS_PROGRESS="dir")
        service = self.service()
        self.assertFalse(service.guiding_active())
        self.server.post_json("/api/phd2/start")
        self.server.post_json("/api/phd2/guide")
        support.wait_until(service.guiding_active, timeout=3.0, what="PHD2 guiding")
        result = service.stop_guiding_hook()
        self.assertEqual(result["stopped"], True, result)
        self.assertIn("stop_capture", self.phd2.methods())
        support.wait_until(lambda: not service.guiding_active(), timeout=3.0, what="guiding stopped")
        again = service.stop_guiding_hook()
        self.assertEqual(again["stopped"], False)
        self.assertIn("not guiding", again["detail"])

    def test_guiding_hooks_are_idle_when_phd2_is_down(self):
        self.make_server(ADP_PHD2_PORT="1", ADP_EKOS_PROGRESS="dir")
        service = self.service()
        self.assertFalse(service.guiding_active())
        self.assertEqual(service.stop_guiding_hook(),
                         {"stopped": False, "detail": "PHD2 is not connected"})


def _kill_child(proc) -> None:
    """Kill a child a test launched and reap it, so the suite leaves no stray process or zombie."""
    proc.kill()
    try:
        os.waitpid(proc.pid, 0)
    except ChildProcessError:
        pass


class Phd2Tests(EkosTestBase):
    def start_phd2(self):
        self.phd2 = ekos_fake_phd2.FakePhd2Server().start()
        self.addCleanup(self.phd2.stop)
        return self.phd2

    def test_start_connects_profile_and_loops(self):
        self.start_phd2()
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port), ADP_PHD2_PROFILE="asi120mm")
        status, body = self.server.post_json("/api/phd2/start")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["profile"], "asi120mm")
        self.assertTrue(body["connected"])
        methods = self.phd2.methods()
        for name in ("get_profiles", "set_profile", "set_connected", "loop"):
            self.assertIn(name, methods)
        set_profile = self.phd2.call("set_profile")[0]
        self.assertEqual(set_profile["params"]["id"], 1)

    def test_start_launches_when_down(self):
        marker = self.tmp / "bin" / "phd2"
        marker.write_text("#!/bin/sh\necho launched > " + str(self.tmp / "phd2.ran") + "\n", encoding="utf-8")
        marker.chmod(0o755)
        self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="0.3")
        status, body = self.server.post_json("/api/phd2/start")
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "phd2_unavailable")
        self.assertTrue((self.tmp / "phd2.ran").exists())

    def test_launch_uses_the_live_session_display_and_xauthority(self):
        # bench B2: SDDM's /tmp/xauth_XXXXXX changes every login; the user manager knows the live one
        systemctl = self.tmp / "bin" / "fake-systemctl"
        systemctl.write_text("#!/bin/sh\nprintf 'LANG=C\\nDISPLAY=:7\\nXAUTHORITY=/tmp/xauth_live\\n'\n",
                             encoding="utf-8")
        systemctl.chmod(0o755)
        marker = self.tmp / "bin" / "phd2"
        marker.write_text('#!/bin/sh\necho "$DISPLAY $XAUTHORITY" > ' + str(self.tmp / "phd2.env") + "\n",
                          encoding="utf-8")
        marker.chmod(0o755)
        with mock.patch.dict(os.environ, {"ADP_SYSTEMCTL": str(systemctl),
                                          "XAUTHORITY": "/home/astronaut/.Xauthority"}):
            self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="0.3")
            self.server.post_json("/api/phd2/start")
        self.assertEqual((self.tmp / "phd2.env").read_text(encoding="utf-8").split(), [":7", "/tmp/xauth_live"])

    def test_launch_passes_the_desktop_session_environment(self):
        # cheap hardening: the service env is thin, so the desktop session's environment
        # (systemctl --user show-environment) is layered over os.environ for every GUI launch
        systemctl = self.tmp / "bin" / "fake-systemctl"
        systemctl.write_text(
            "#!/bin/sh\n"
            "printf 'LANG=de_DE.UTF-8\\nDISPLAY=:0\\nXAUTHORITY=/tmp/xauth_live\\n"
            "XDG_DATA_DIRS=/usr/share:/usr/local/share\\nXDG_CONFIG_DIRS=/etc/xdg\\n"
            "KDE_FULL_SESSION=true\\nGTK2_RC_FILES=/etc/gtk-2.0/gtkrc\\n'\n", encoding="utf-8")
        systemctl.chmod(0o755)
        marker = self.tmp / "bin" / "phd2"
        marker.write_text("#!/bin/sh\nenv > " + str(self.tmp / "phd2.env") + "\n", encoding="utf-8")
        marker.chmod(0o755)
        with mock.patch.dict(os.environ, {"ADP_SYSTEMCTL": str(systemctl), "LANG": "C"}):
            self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="0.3")
            self.server.post_json("/api/phd2/start")
        env = dict(line.split("=", 1) for line in
                   (self.tmp / "phd2.env").read_text(encoding="utf-8").splitlines() if "=" in line)
        self.assertEqual(env["LANG"], "de_DE.UTF-8")            # the session's LANG, not the parent's
        self.assertEqual(env["XDG_DATA_DIRS"], "/usr/share:/usr/local/share")
        self.assertEqual(env["XDG_CONFIG_DIRS"], "/etc/xdg")
        self.assertEqual(env["DISPLAY"], ":0")
        self.assertEqual(env["XAUTHORITY"], "/tmp/xauth_live")
        self.assertEqual(env["KDE_FULL_SESSION"], "true")
        self.assertEqual(env["GTK2_RC_FILES"], "/etc/gtk-2.0/gtkrc")

    def test_start_when_phd2_exits_immediately_is_503_and_reaped(self):
        pid_file = self.tmp / "phd2.pid"
        marker = self.tmp / "bin" / "phd2"
        marker.write_text("#!/bin/sh\necho $$ > " + str(pid_file) + "\nexit 3\n", encoding="utf-8")
        marker.chmod(0o755)
        self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="30")
        started = time.monotonic()
        status, body = self.server.post_json("/api/phd2/start")
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 10.0)                 # stops at the exit, not at the 30 s timeout
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "phd2_unavailable")
        self.assertIn("exited during start (exit code 3)", body["error"]["message"])
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        with self.assertRaises(ChildProcessError):     # the app reaped it: no zombie left behind
            os.waitpid(pid, os.WNOHANG)

    def test_start_when_phd2_aborts_is_503_naming_the_signal(self):
        # what the Pi saw: pid 1711 aborted inside libgtk-3 while PHD2 built its wxSpinCtrl; the
        # 503 must name the signal and point at the app's window, not wait out the timeout
        pid_file = self.tmp / "phd2.pid"
        support.write_script(self.tmp / "bin", "phd2", f"""
            import os
            with open({str(pid_file)!r}, "w") as fh:
                fh.write(str(os.getpid()))
            os.abort()
            """)
        self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="30")
        started = time.monotonic()
        status, body = self.server.post_json("/api/phd2/start")
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 10.0)
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "phd2_unavailable")
        self.assertEqual(body["error"]["message"],
                         "PHD2 exited during start (SIGABRT); check the PHD2 window and profile")
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        with self.assertRaises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)

    def test_second_start_while_phd2_is_alive_but_not_listening_is_409(self):
        spawns = self.tmp / "phd2.spawns"
        marker = self.tmp / "bin" / "phd2"
        marker.write_text("#!/bin/sh\necho $$ >> " + str(spawns) + "\nsleep 30\n", encoding="utf-8")
        marker.chmod(0o755)
        self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="1.0")
        status, body = self.server.post_json("/api/phd2/start")
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "phd2_unavailable")
        live = self.service()._live_launch("phd2")
        self.assertIsNotNone(live)                     # alive, but it never opened its port
        self.addCleanup(_kill_child, live)
        status, body = self.server.post_json("/api/phd2/start")
        self.assertEqual(status, 409, body)            # no second instance while it is alive
        self.assertEqual(body["error"]["code"], "phd2_starting")
        self.assertIn(f"pid {live.pid}", body["error"]["message"])
        self.assertEqual(spawns.read_text(encoding="utf-8").split(), [str(live.pid)])

    def test_concurrent_start_while_a_launch_is_in_progress_is_409(self):
        spawns = self.tmp / "phd2.spawns"
        marker = self.tmp / "bin" / "phd2"
        marker.write_text("#!/bin/sh\necho $$ >> " + str(spawns) + "\nsleep 5\n", encoding="utf-8")
        marker.chmod(0o755)
        self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="2.0")
        service = self.service()
        first: dict = {}

        def launch():
            first["response"] = self.server.post_json("/api/phd2/start")

        thread = threading.Thread(target=launch, daemon=True)
        thread.start()
        support.wait_until(service._launch_lock.locked, timeout=3.0, what="the PHD2 launch lock")
        status, body = self.server.post_json("/api/phd2/start")
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "phd2_starting")
        self.assertIn("already starting", body["error"]["message"])
        thread.join(timeout=10.0)
        self.assertEqual(first["response"][0], 503)    # the first Start waited out its own timeout
        live = service._processes.get("phd2")
        if live is not None:
            self.addCleanup(_kill_child, live)
        self.assertEqual(len(spawns.read_text(encoding="utf-8").split()), 1)

    def test_start_uses_a_systemd_user_unit(self):
        marker = self.tmp / "bin" / "phd2"
        marker.write_text("#!/bin/sh\necho ran > " + str(self.tmp / "phd2.ran") + "\nsleep 30\n",
                          encoding="utf-8")
        marker.chmod(0o755)
        self.addCleanup(self._kill_unit, "adp-phd2")
        self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="1.0", **self.systemd_fakes())
        status, body = self.server.post_json("/api/phd2/start")
        self.assertEqual(status, 503, body)                 # port 1 never opens; the unit is up
        self.assertEqual(body["error"]["code"], "phd2_unavailable")
        support.wait_until(lambda: (self.tmp / "phd2.ran").exists(), timeout=3.0,
                           what="the unit to run")
        records = self.launch_records()
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["unit"], "adp-phd2")
        self.assertEqual(record["command"][0], str(marker))
        self.assertEqual(record["argv"][:3],
                         ["--user", "--unit=adp-phd2", "--property=CollectMode=inactive"])
        # the unit is created by the user manager, so the client needs a runtime dir + the bus
        self.assertTrue(record["env"]["XDG_RUNTIME_DIR"])
        self.assertEqual(record["env"]["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/tmp/fake-bus")

    def test_start_when_the_unit_exits_is_503_naming_the_status(self):
        marker = self.tmp / "bin" / "phd2"
        marker.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
        marker.chmod(0o755)
        self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="30", **self.systemd_fakes())
        started = time.monotonic()
        status, body = self.server.post_json("/api/phd2/start")
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 10.0)                      # the unit's failure, not the timeout
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "phd2_unavailable")
        self.assertEqual(body["error"]["message"],
                         "PHD2 exited during start (exit code 3); check the PHD2 window and profile")

    def test_start_when_the_unit_is_killed_is_503_naming_the_signal(self):
        support.write_script(self.tmp / "bin", "phd2", """
            import os
            os.abort()
            """)
        self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="30", **self.systemd_fakes())
        started = time.monotonic()
        status, body = self.server.post_json("/api/phd2/start")
        self.assertLess(time.monotonic() - started, 10.0)
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "phd2_unavailable")
        self.assertEqual(body["error"]["message"],
                         "PHD2 exited during start (SIGABRT); check the PHD2 window and profile")

    def test_second_start_while_the_unit_is_active_is_409(self):
        marker = self.tmp / "bin" / "phd2"
        marker.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        marker.chmod(0o755)
        self.addCleanup(self._kill_unit, "adp-phd2")
        self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="1.0", **self.systemd_fakes())
        status, body = self.server.post_json("/api/phd2/start")
        self.assertEqual(status, 503, body)
        status, body = self.server.post_json("/api/phd2/start")
        self.assertEqual(status, 409, body)                 # the unit is still active
        self.assertEqual(body["error"]["code"], "phd2_starting")
        self.assertIn("adp-phd2 is active", body["error"]["message"])
        self.assertEqual(len(self.launch_records()), 1)      # no second instance

    def test_start_after_a_failed_unit_resets_it_and_relaunches(self):
        marker = self.tmp / "bin" / "phd2"
        marker.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
        marker.chmod(0o755)
        self.make_server(ADP_PHD2_PORT="1", ADP_PHD2_LAUNCH_WAIT="1.0", **self.systemd_fakes())
        status, body = self.server.post_json("/api/phd2/start")
        self.assertEqual(status, 503, body)
        self.assertIn("exited during start (exit code 3)", body["error"]["message"])
        marker.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")     # the retry does start
        self.addCleanup(self._kill_unit, "adp-phd2")
        status, body = self.server.post_json("/api/phd2/start")
        self.assertEqual(status, 503, body)                 # up, but the port never opens
        self.assertEqual(body["error"]["code"], "phd2_unavailable")
        self.assertIn("did not open 127.0.0.1:1", body["error"]["message"])
        self.assertEqual(len(self.launch_records()), 2)      # the failed unit was reset and reused

    def test_not_running_is_503(self):
        self.make_server(ADP_PHD2_PORT="1")
        status, body = self.server.post_json("/api/phd2/loop")
        self.assertEqual(status, 503)
        self.assertEqual(body["error"]["code"], "phd2_unavailable")

    def test_guide_and_stop(self):
        self.start_phd2()
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        status, body = self.server.post_json("/api/phd2/guide")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["state"], "Guiding")
        self.assertEqual(body["settle"], {"pixels": 1.5, "time": 10, "timeout": 60})
        self.assertIn("find_star", self.phd2.methods())
        guide = self.phd2.call("guide")[0]
        self.assertEqual(guide["params"]["settle"]["pixels"], 1.5)
        self.assertFalse(guide["params"]["recalibrate"])
        status, body = self.server.post_json("/api/phd2/stop")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["state"], "Stopped")
        self.assertIn("stop_capture", self.phd2.methods())

    def test_guide_that_calibrates_first_has_started(self):
        # PHD2 calibrates for minutes before it guides: that is a start, not "did not start guiding"
        self.start_phd2()
        self.phd2.guide_state = "Calibrating"
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        status, body = self.server.post_json("/api/phd2/guide", {"recalibrate": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["state"], "Calibrating")

    def test_stop_waits_out_a_lost_star(self):
        self.start_phd2()
        self.phd2.stopping_states = ["LostLock", "LostLock"]
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        status, body = self.server.post_json("/api/phd2/stop")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["state"], "Stopped")

    def test_guide_recalibrate_passthrough(self):
        self.start_phd2()
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        status, body = self.server.post_json("/api/phd2/guide", {"recalibrate": True})
        self.assertEqual(status, 200, body)
        self.assertIs(body["recalibrate"], True)
        guide = self.phd2.call("guide")[0]
        self.assertIs(guide["params"]["recalibrate"], True)
        status, body = self.server.post_json("/api/phd2/guide", {"recalibrate": "yes"})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"]["code"], "bad_request")
        self.assertIn("recalibrate", body["error"]["message"])

    def test_settle_view_state_machine(self):
        """status.phd2.settle: settling -> settled (rms) -> failed, the Guide screen's line."""
        client = adp_ekos.Phd2Client(adp_ekos.EkosConfig.from_env(self.base_env()))
        with client._lock:
            client._state["state"] = "Guiding"
            client._state["rms_ra_px"] = 1.2
            client._state["rms_dec_px"] = 1.6
        self.assertIsNone(client.status()["settle"])           # no settle seen yet
        client.mark_settle_pending()
        settle = client.status()["settle"]
        self.assertEqual(settle["state"], "settling")
        self.assertEqual(settle["detail"], "settling…")
        self.assertIsNone(settle["rms_px"])
        client._settle_done({"Status": 0, "TotalFrames": 10, "DroppedFrames": 0})
        settle = client.status()["settle"]
        self.assertEqual(settle["state"], "settled")
        self.assertEqual(settle["detail"], "settled (2.00 px)")
        self.assertEqual(settle["rms_px"], 2.0)
        self.assertEqual(settle["status"], 0)
        client.mark_settle_pending()
        client._settle_done({"Status": 1, "Error": "timeout", "TotalFrames": 3, "DroppedFrames": 3})
        settle = client.status()["settle"]
        self.assertEqual(settle["state"], "failed")
        self.assertEqual(settle["detail"], "settle failed: timeout")
        self.assertEqual(settle["error"], "timeout")

    def test_phd2_reconnect_toggles_a_running_connection(self):
        self.phd2 = ekos_fake_phd2.FakePhd2Server(connected=True).start()
        self.addCleanup(self.phd2.stop)
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        support.wait_until(self.service().phd2.connected, timeout=3.0, what="PHD2 connection")
        result = adp_ekos.phd2_reconnect(self.server.app)
        self.assertEqual(result, {"reconnected": True, "detail": None})
        toggles = [request["params"]["connected"] for request in self.phd2.call("set_connected")]
        self.assertEqual(toggles, [False, True])
        methods = self.phd2.methods()
        self.assertLess(methods.index("get_connected"), methods.index("set_connected"))

    def test_phd2_reconnect_stops_and_restarts_a_running_loop(self):
        # bench 2026-11-12: PHD2 answered "cannot disconnect equipment while capture active"
        self.phd2 = ekos_fake_phd2.FakePhd2Server(connected=True, app_state="Looping").start()
        self.addCleanup(self.phd2.stop)
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        support.wait_until(self.service().phd2.connected, timeout=3.0, what="PHD2 connection")
        result = adp_ekos.phd2_reconnect(self.server.app)
        self.assertEqual(result, {"reconnected": True,
                                  "detail": "PHD2 was looping: stopped the loop, reconnected, "
                                            "looping again"})
        calls = [(request["method"], request["params"].get("connected"))
                 for request in self.phd2.requests
                 if request["method"] in ("stop_capture", "set_connected", "loop")]
        self.assertEqual(calls, [("stop_capture", None), ("set_connected", False),
                                 ("set_connected", True), ("loop", None)])
        self.assertEqual(self.phd2.app_state, "Looping")
        self.assertTrue(self.phd2.connected)
        phd2_alerts = [alert for alert in self.server.app.alerts.recent(50)
                       if alert["kind"] == "phd2"]
        self.assertEqual(phd2_alerts, [])                 # our own stop is not "guiding stopped"

    def test_phd2_reconnect_never_touches_a_guiding_phd2(self):
        self.phd2 = ekos_fake_phd2.FakePhd2Server(connected=True, app_state="Guiding").start()
        self.addCleanup(self.phd2.stop)
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        support.wait_until(self.service().phd2.connected, timeout=3.0, what="PHD2 connection")
        result = adp_ekos.phd2_reconnect(self.server.app)
        self.assertFalse(result["reconnected"])
        self.assertIn("stop guiding first", result["detail"])
        self.assertNotIn("stop_capture", self.phd2.methods())
        self.assertNotIn("set_connected", self.phd2.methods())
        self.assertEqual(self.phd2.app_state, "Guiding")

    def test_phd2_reconnect_is_successful_when_phd2_is_down(self):
        self.make_server(ADP_PHD2_PORT="1")
        self.assertEqual(adp_ekos.phd2_reconnect(self.server.app),
                         {"reconnected": True, "detail": None})

    def test_lost_camera_alert_carries_the_recovery_advice(self):
        # bench 2026-11-17: the ASI120MM dropped every 20-30 s and PHD2 stopped looping; a reboot cured it
        self.phd2 = ekos_fake_phd2.FakePhd2Server(connected=True, app_state="Looping").start()
        self.addCleanup(self.phd2.stop)
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        support.wait_until(self.service().phd2.connected, timeout=3.0, what="PHD2 connection")
        self.phd2.push_event("Alert", Msg="Lost connection to camera\nPHD will make several attempts "
                                          "to re-connect the camera.", Type="warning")
        self.phd2.push_event("Alert", Msg="Star mass changed", Type="warning")

        def alerts():
            return [alert for alert in self.server.app.alerts.recent(50) if alert["kind"] == "phd2_alert"]

        support.wait_until(lambda: len(alerts()) == 2, timeout=3.0, what="both PHD2 alerts")
        by_text = {alert["message"].split()[1]: alert["message"] for alert in alerts()}
        self.assertTrue(by_text["Lost"].endswith("-- " + adp_ekos.PHD2_CAMERA_LOST_HINT), by_text)
        self.assertIn("reboot the Pi", by_text["Lost"])
        self.assertNotIn("reboot", by_text["Star"])           # other PHD2 alerts stay verbatim

    def test_connect_failing_on_the_mount_says_start_ekos_first(self):
        # bench 2026-11-17: Start PHD2 after a reboot, before Start Ekos
        self.phd2 = ekos_fake_phd2.FakePhd2Server(connected=False).start()
        self.addCleanup(self.phd2.stop)
        self.phd2.connect_error = "equipment failed to connect: mount"
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        support.wait_until(self.service().phd2.connected, timeout=3.0, what="PHD2 connection")
        status, body = self.server.post_json("/api/phd2/connect")
        self.assertEqual(status, 503, body)
        self.assertEqual(body["error"]["code"], "phd2_unavailable")
        self.assertEqual(body["error"]["message"],
                         "connecting PHD2: PHD2 set_connected: equipment failed to connect: mount -- "
                         + adp_ekos.PHD2_MOUNT_CONNECT_HINT)
        self.phd2.connect_error = "equipment failed to connect: camera"
        status, body = self.server.post_json("/api/phd2/connect")
        self.assertEqual(status, 503, body)
        self.assertNotIn("Start Ekos", body["error"]["message"])   # only the mount case gets the hint

    def test_guide_failure_is_503(self):
        self.phd2 = self.start_phd2()
        self.phd2.guide_ok = False
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        status, body = self.server.post_json("/api/phd2/guide")
        self.assertEqual(status, 503)

    def test_second_guide_while_one_is_in_progress_is_409(self):
        self.phd2 = self.start_phd2()
        self.phd2.guide_delay_s = 1.0                  # keep the first guide call in flight
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        first: dict = {}

        def guide():
            first["response"] = self.server.post_json("/api/phd2/guide")

        thread = threading.Thread(target=guide, daemon=True)
        thread.start()
        support.wait_until(lambda: bool(self.phd2.call("guide")), timeout=5.0,
                           what="the first guide request")
        status, body = self.server.post_json("/api/phd2/guide")
        self.assertEqual(status, 409, body)            # the settle wait is still running
        self.assertEqual(body["error"]["code"], "busy")
        self.assertEqual(body["error"]["message"], "PHD2 is already starting to guide")
        thread.join(timeout=10.0)
        self.assertEqual(first["response"][0], 200, first["response"][1])
        self.assertEqual(len(self.phd2.call("guide")), 1)        # only one guide RPC
        self.assertEqual(len(self.phd2.call("find_star")), 1)    # the refusal issued no calls at all

    def test_find_star(self):
        self.start_phd2()
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        status, body = self.server.post_json("/api/phd2/find_star")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["lock_position"]["X"], 320.0)
        self.assertEqual(body["x"], 320.0)
        self.assertEqual(body["y"], 240.0)
        # PHD2 2.6.14 answers with a two-element array; the response exposes x/y for the UI
        self.phd2.star_position = [202.27, 71.25]
        status, body = self.server.post_json("/api/phd2/find_star")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["lock_position"], [202.27, 71.25])
        self.assertEqual(body["x"], 202.27)
        self.assertEqual(body["y"], 71.25)

    def test_events_feed_rms_and_alerts(self):
        self.phd2 = self.start_phd2()
        self.phd2.pixel_scale = 2.0
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        self.server.post_json("/api/phd2/start")
        self.server.post_json("/api/phd2/guide")               # AppState Guiding
        support.wait_until(lambda: self.service().phd2.connected(), timeout=3.0, what="PHD2 link")
        for ra, dec in ((0.3, 0.1), (0.4, -0.1)):
            self.phd2.push_guide_step(ra, dec)
        support.wait_until(lambda: self.service().phd2_status().get("steps") == 2, timeout=3.0,
                           what="guide steps")
        status = self.service().phd2_status()
        expected = ((0.3 ** 2 + 0.4 ** 2) / 2) ** 0.5
        self.assertAlmostEqual(status["rms_ra_px"], round(expected, 3), places=3)
        support.wait_until(lambda: self.service().phd2_status().get("pixel_scale") == 2.0, timeout=3.0,
                           what="pixel scale")
        support.wait_until(lambda: self.service().phd2_status().get("rms_ra_arcsec") is not None,
                           timeout=3.0, what="arcsec rms")
        self.assertAlmostEqual(self.service().phd2_status()["rms_ra_arcsec"],
                               round(expected * 2.0, 3), places=3)
        # StarLost alert (rate limited to one)
        self.phd2.push_event("StarLost", Frame=3, SNR=3.1, Status="star lost")
        self.phd2.push_event("StarLost", Frame=4, SNR=2.9, Status="star lost")
        support.wait_until(lambda: any(entry["kind"] == "phd2_star_lost"
                                       for entry in self.server.app.alerts.recent(20)), timeout=3.0,
                           what="StarLost alert")
        self.assertEqual(len([entry for entry in self.server.app.alerts.recent(20)
                              if entry["kind"] == "phd2_star_lost"]), 1)
        # guiding stopped alert (AppState Guiding -> Stopped)
        self.phd2.set_app_state("Stopped")
        support.wait_until(lambda: any(entry["kind"] == "phd2"
                                       for entry in self.server.app.alerts.recent(20)), timeout=3.0,
                           what="guiding stopped alert")

    def test_derived_states_from_specific_events(self):
        self.phd2 = self.start_phd2()
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        self.server.post_json("/api/phd2/start")
        support.wait_until(lambda: self.service().phd2.connected(), timeout=3.0, what="PHD2 link")
        for event, expected, fields in (
                ("LoopingExposures", "Looping", {"Exposure": 2.0}),
                ("StarSelected", "Selected", {"X": 10.0, "Y": 20.0}),
                ("StartCalibration", "Calibrating", {"Mount": "On-camera"}),
                ("CalibrationComplete", "Selected", {"Mount": "On-camera"}),
                ("StartGuiding", "Guiding", {}),
                ("StarLost", "LostLock", {"Frame": 9, "SNR": 2.0, "Status": "low HFD"}),
                ("LoopingExposuresStopped", "Stopped", {})):
            self.phd2.push_event(event, **fields)
            support.wait_until(lambda expected=expected: self.service().phd2_status()["state"] == expected,
                               timeout=3.0, what=f"state {expected} after {event}")

    def test_settle_done_failure_alert(self):
        self.phd2 = self.start_phd2()
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        self.server.post_json("/api/phd2/start")
        support.wait_until(lambda: self.service().phd2.connected(), timeout=3.0, what="PHD2 link")
        self.phd2.push_event("SettleDone", Status=1, Error="timeout", TotalFrames=10, DroppedFrames=2)
        support.wait_until(lambda: any(entry["kind"] == "phd2_settle"
                                       for entry in self.server.app.alerts.recent(20)), timeout=3.0,
                           what="settle alert")

    def test_phd2_state_export(self):
        self.phd2 = self.start_phd2()
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        self.server.post_json("/api/phd2/guide")
        state = adp_ekos.phd2_state(self.server.app)
        self.assertIsNotNone(state)
        self.assertTrue(state["guiding"])
        self.assertEqual(state["state"], "Guiding")

    def test_phd2_state_counts_a_lost_star_as_guiding(self):
        self.assertIs(adp_ekos.PHD2_GUIDING_STATES, adp_app.PHD2_GUIDING_STATES)
        self.phd2 = self.start_phd2()
        self.make_server(ADP_PHD2_PORT=str(self.phd2.port))
        support.wait_until(self.service().phd2.connected, timeout=3.0, what="PHD2 link")
        for state, moving in (("LostLock", True), ("Calibrating", True), ("Guiding", True),
                              ("Looping", False), ("Stopped", False)):
            self.phd2.set_app_state(state)
            support.wait_until(lambda state=state: self.service().phd2_status()["state"] == state,
                               timeout=3.0, what=state)
            self.assertIs(adp_ekos.phd2_state(self.server.app)["guiding"], moving, state)

    def test_phd2_state_none_when_down(self):
        self.make_server(ADP_PHD2_PORT="1")
        self.assertIsNone(adp_ekos.phd2_state(self.server.app))


class CoordsMatchTests(unittest.TestCase):
    """The sync read-back compares on the sky (RA x cos Dec), with a cap on the raw RA difference."""

    TOLERANCE = 0.1

    def match(self, dec, ra_offset_deg, dec_offset_deg=0.0, ra_deg=90.0):
        return adp_ekos._coords_match(((ra_deg + ra_offset_deg) % 360.0) / 15.0, dec + dec_offset_deg,
                                      ra_deg / 15.0, dec, self.TOLERANCE)

    def test_the_ra_difference_is_measured_on_the_sky(self):
        for dec, inside, outside in ((0.0, 0.09, 0.11), (45.0, 0.13, 0.15), (-45.0, 0.13, 0.15),
                                     (85.0, 1.1, 1.2), (89.0, 4.9, 5.8)):
            for sign in (1, -1):
                with self.subTest(dec=dec, sign=sign):
                    self.assertTrue(self.match(dec, sign * inside))
                    self.assertFalse(self.match(dec, sign * outside))

    def test_ra_wraps_at_24_h(self):
        for ra_deg, offset in ((0.02, -0.05), (359.98, 0.05)):
            self.assertTrue(self.match(0.0, offset, ra_deg=ra_deg))
            self.assertFalse(self.match(0.0, 4 * offset, ra_deg=ra_deg))
        self.assertTrue(self.match(89.0, -3.0, ra_deg=1.0))

    def test_next_to_the_pole_a_wrong_ra_is_still_a_mismatch(self):
        for dec in (89.0, 89.95, 90.0):
            self.assertTrue(self.match(dec, 0.05), dec)
            for offset in (15.0, 90.0, 180.0, -170.0):           # 1 h, 6 h, 12 h
                self.assertFalse(self.match(dec, offset), (dec, offset))

    def test_dec_keeps_its_own_tolerance(self):
        for dec in (0.0, 85.0, 89.0):
            self.assertTrue(self.match(dec, 0.0, 0.09))
            self.assertFalse(self.match(dec, 0.0, 0.11))
        self.assertFalse(self.match(float("nan"), 0.0))


class SyncReadbackTests(EkosTestBase):
    def test_a_sync_at_dec_89_passes_and_an_ignored_one_near_the_pole_fails(self):
        self.make_server()
        ra_h = 12.0 + 0.5 / 15.0                                 # 0.5 deg of RA: 31 arcsec on the sky
        result = adp_ekos.mount_sync_verify(FakeApp(ra_h=ra_h, dec_deg=89.0), 12.0, 89.0, timeout=2.0)
        self.assertTrue(result["success"], result)
        self.mcp.sync_applied = False                            # the mount stays at home, Dec 90
        self.mcp.mount.update(ra=0.0, dec=90.0)
        result = adp_ekos.mount_sync_verify(FakeApp(ra_h=0.0, dec_deg=90.0), 12.0, 89.95, timeout=0.5)
        self.assertFalse(result["success"], result)

    def test_sync_readback_success(self):
        self.make_server()
        app = FakeApp(ra_h=12.0, dec_deg=45.0)
        result = adp_ekos.mount_sync_verify(app, 12.0, 45.0, timeout=2.0)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["detail"], "read-back confirmed")
        self.assertEqual(self.mcp.calls("mount_sync")[0]["token"], ekos_fake_mcp.FULL_TOKEN)
        self.assertEqual(self.mcp.calls("mount_sync")[0]["args"], {"ra": 12.0, "dec": 45.0})

    def test_sync_readback_fails_when_mount_ignores_it(self):
        self.make_server()
        self.mcp.sync_applied = False
        app = FakeApp(ra_h=11.606, dec_deg=90.0)
        result = adp_ekos.mount_sync_verify(app, 12.0, 45.0, timeout=0.6)
        self.assertFalse(result["success"], result)
        self.assertIn("did not take the sync", result["detail"])
        self.assertTrue(result["attempts"] >= 1)

    def test_sync_readback_needs_both_reads(self):
        self.make_server()
        app = FakeApp(ra_h=11.606, dec_deg=90.0)      # INDI never moves
        result = adp_ekos.mount_sync_verify(app, 12.0, 45.0, timeout=0.6)
        self.assertFalse(result["success"])
        self.assertIn("indi=no", result["detail"])

    def test_sync_readback_reports_mcp_failure(self):
        self.mcp.stop()
        self.make_server()
        app = FakeApp(ra_h=12.0, dec_deg=45.0)
        result = adp_ekos.mount_sync_verify(app, 12.0, 45.0, timeout=0.5)
        self.assertFalse(result["success"])
        self.assertIn("mount_sync failed", result["detail"])

    def test_mount_coords_and_catalog_exports(self):
        self.make_server()
        self.assertEqual(adp_ekos.mount_coords()["ra"], 11.606)
        self.assertEqual(adp_ekos.catalog_search("M57")["results"][0]["name"], "M57")
        self.assertEqual(self.mcp.catalog["query"], "M57")
        self.assertTrue(adp_ekos.mcp_available())

    def test_capture_dir_override(self):
        self.make_server()
        self.assertEqual(adp_ekos.capture_dir(self.server.app), self.tmp / "capture")


if __name__ == "__main__":
    unittest.main()
