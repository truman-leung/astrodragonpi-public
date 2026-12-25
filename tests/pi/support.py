"""Shared helpers for the adp_app tests (stdlib unittest, no third-party packages)."""
from __future__ import annotations

import dataclasses
import http.client
import json
import socket
import sys
import textwrap
import time
from pathlib import Path

PI_DIR = Path(__file__).resolve().parents[2] / "pi"
if str(PI_DIR) not in sys.path:
    sys.path.insert(0, str(PI_DIR))

import adp_app  # noqa: E402

TEST_BOOT_ID = "test-boot"


def base_config(tmp: Path, **overrides) -> adp_app.Config:
    """A hermetic Config: temp state/bin/static dirs, localhost, ephemeral port, fake INDI off."""
    config = adp_app.Config.from_env({})
    values = dict(
        state_dir=tmp / "state",
        static_dir=tmp / "static",
        bin_dir=tmp / "bin",
        binds=("127.0.0.1",),
        port=0,
        field_state_dir=tmp / "field",
        ssd_root=tmp / "ssd",
        ssd_override=False,
        buffer_root=tmp / "buffer",
        thermal_path=tmp / "thermal",
        throttled_path=tmp / "throttled",
        vcgencmd=None,
        chronyc=None,
        boot_id=TEST_BOOT_ID,
        rtc_dev=tmp / "rtc-not-fitted",
        rtc_since=tmp / "rtc-not-fitted-since",
        usb_sysfs=tmp / "usb-sysfs-absent",  # unknown USB state unless a test builds a tree there
        feature_modules=(),
        indi_host="127.0.0.1",
        indi_port=1,                      # nothing listens: the monitor retries quietly
        mount_port=None,                  # no "is the E4 on USB" check unless a test sets a path
        bind_retry_s=0.05,
        job_cancel_grace_s=0.3,
        job_kill_after_s=0.9,
        status_interval_s=5.0,
        sse_keepalive_s=5.0,
        storage_interval_s=0.0,
        clock_interval_s=0.0,
    )
    values.update(overrides)
    return dataclasses.replace(config, **values)


def clock_marker(field_dir: Path, boot_id: str = TEST_BOOT_ID, epoch: int | None = None,
                 set_at: str = "2026-11-08T04:00:00Z") -> Path:
    """Write the dragon-settime marker that opens the clock gate."""
    field_dir = Path(field_dir)
    field_dir.mkdir(parents=True, exist_ok=True)
    epoch = int(time.time()) - 10 if epoch is None else int(epoch)
    path = field_dir / "timesync"
    path.write_text(f"boot_id={boot_id}\nepoch={epoch}\nset_at={set_at}\n", encoding="utf-8")
    return path


def write_script(directory: Path, name: str, body: str) -> Path:
    path = Path(directory) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    path.chmod(0o755)
    return path


class Server:
    """An App on 127.0.0.1:<ephemeral> with JSON/SSE request helpers."""

    def __init__(self, tmp: Path, **overrides):
        self.tmp = Path(tmp)
        for name in ("static", "bin", "field", "buffer"):
            (self.tmp / name).mkdir(parents=True, exist_ok=True)
        self.config = base_config(self.tmp, **overrides)
        self.app = adp_app.App(self.config)
        self.base = ""

    # lifecycle
    def __enter__(self):
        self.app.start()
        host, port = self.app.addresses()[0]
        self.base = f"http://{host}:{port}"
        self.host = f"{host}:{port}"
        return self

    def __exit__(self, *exc_info):
        self.app.close()

    # requests
    def request(self, method: str, path: str, body=None, *, headers=None, origin=None,
                content_type="application/json", timeout=10.0, host_header=None,
                send_host=True):
        host, port = self.app.addresses()[0]
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        data = None
        request_headers = dict(headers or {})
        if host_header is not None:
            request_headers["Host"] = host_header
        if method == "POST":
            request_headers.setdefault("Origin", self.base if origin is None else origin)
            if body is not None:
                if isinstance(body, bytes):
                    data = body
                else:
                    data = json.dumps(body).encode("utf-8")
                request_headers.setdefault("Content-Type", content_type)
        try:
            if send_host:
                conn.request(method, path, body=data, headers=request_headers)
            else:
                conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
                for name, value in request_headers.items():
                    conn.putheader(name, value)
                if data is not None:
                    conn.putheader("Content-Length", str(len(data)))
                conn.endheaders(data)
            response = conn.getresponse()
            raw = response.read()
            status = response.status
            ctype = response.getheader("Content-Type") or ""
            response_headers = dict(response.getheaders())
        finally:
            conn.close()
        parsed = None
        if raw and ctype.startswith("application/json"):
            parsed = json.loads(raw)
        return status, parsed, raw, response_headers

    def get_json(self, path: str, **kwargs):
        status, parsed, _, _ = self.request("GET", path, **kwargs)
        return status, parsed

    def post_json(self, path: str, body=None, **kwargs):
        status, parsed, _, _ = self.request("POST", path, body, **kwargs)
        return status, parsed

    def start_job(self, kind: str, argv, params=None, **kwargs) -> adp_app.Job:
        return self.app.jobs.start(kind, argv, params, **kwargs)

    def open_sse(self, last_event_id=None, timeout=5.0):
        host, port = self.app.addresses()[0]
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        headers = {}
        if last_event_id is not None:
            headers["Last-Event-ID"] = str(last_event_id)
        conn.request("GET", "/api/events", headers=headers)
        response = conn.getresponse()
        return conn, response


def wait_for_job(app: adp_app.App, job_id: str, timeout: float = 10.0) -> adp_app.Job:
    deadline = time.monotonic() + timeout
    job = app.jobs.get(job_id)
    while job is not None and job.state not in adp_app.TERMINAL_STATES:
        if time.monotonic() > deadline:
            raise AssertionError(f"job {job_id} still {job.state} after {timeout}s")
        time.sleep(0.02)
        job = app.jobs.get(job_id)
    if job is None:
        raise AssertionError(f"no job {job_id}")
    return job


def wait_until(condition, timeout: float = 5.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.02)


def read_sse_events(response, count: int, timeout: float = 5.0,
                    event_name: str | None = None) -> list[dict]:
    """Read SSE entries from an HTTPResponse until ``count`` matching entries arrive."""
    events: list[dict] = []
    current: dict = {}
    deadline = time.monotonic() + timeout
    while len(events) < count:
        if time.monotonic() > deadline:
            raise AssertionError(f"only {len(events)} SSE events arrived: {events}")
        try:
            line = response.readline()
        except (socket.timeout, TimeoutError):
            raise AssertionError(f"SSE read timed out after {len(events)} events: {events}") from None
        if not line:
            raise AssertionError(f"SSE stream closed after {len(events)} events")
        text = line.decode("utf-8").rstrip("\r\n")
        if text == "":
            if current:
                if event_name is None or current.get("event") == event_name:
                    events.append(current)
                current = {}
            continue
        if text.startswith(":"):
            continue
        field, _, value = text.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field in ("id", "event", "data"):
            if field == "data":
                current.setdefault("data", "")
                current["data"] += value
            else:
                current[field] = value
    return events
