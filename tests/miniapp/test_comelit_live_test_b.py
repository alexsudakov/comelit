"""Offline tests of the Test B host adapter with stubbed host transports."""

import asyncio
import fcntl
import importlib.util
import sys
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest


path = Path(__file__).resolve().parents[2] / "ops" / "comelit_live_test_b.py"
spec = importlib.util.spec_from_file_location("comelit_live_test_b_under_test", path)
assert spec is not None and spec.loader is not None
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

PINS = ["--execute-live", "--v4-sha", "a" * 64, "--media-sha", "b" * 64]
READY = {"phase": "ready", "deferred": True, "wait_seconds": 86400,
         "ring_window_seconds": 86400, "ring_until": "2026-12-22T00:00:00+00:00"}


def test_runner_defaults_and_guest_config():
    short = runner.parse_args(PINS)
    assert (short.ring_window, short.detach, short.notify_target) == (45, False, None)
    assert runner.guest_config(short, "abc") == {
        "version": "1.8.1b3", "ring": 45, "comelit-v4": "a" * 64, "comelit-media": "b" * 64,
    }
    deferred = runner.parse_args([*PINS, "--deferred", "--detach"])
    assert (deferred.wait_window, deferred.detach, deferred.notify_target) == (
        86400, True, "telegram:-1004336513883:5")
    assert runner.guest_config(deferred, "abc") == {
        "version": "1.8.1b3", "ring": 86400, "comelit-v4": "a" * 64, "comelit-media": "b" * 64,
        "deferred": True, "cancel_path": "/run/comelit-test-b-abc.cancel",
    }
    assert runner.parse_args([*PINS, "--deferred", "--wait-window", "5"]).wait_window == 5
    for window in (5, 120):
        assert runner.parse_args([*PINS, "--ring-window", str(window)]).ring_window == window


@pytest.mark.parametrize("options", [
    ["--ring-window", "4"],
    ["--ring-window", "121"],
    ["--deferred", "--ring-window", "45"],
    ["--wait-window", "45"],
    ["--deferred", "--wait-window", "4"],
    ["--deferred", "--wait-window", "86401"],
    ["--detach", "--foreground"],
])
def test_runner_rejects_conflicting_or_out_of_range_options(options):
    with pytest.raises(SystemExit) as exc:
        runner.parse_args([*PINS, *options])
    assert exc.value.code == 2


@pytest.mark.parametrize("fails", [False, True])
def test_runner_delivers_ready_and_full_report(monkeypatch, capsys, fails):
    args = runner.parse_args([*PINS, "--deferred"])
    report = {"outcome": "EXPIRED", "reason": "wait_expired", "phases": [READY]}
    calls = []

    def subprocess_run(argv, **kwargs):
        calls.append(argv)
        assert kwargs["start_new_session"] is True
        return subprocess.CompletedProcess(argv, int(fails), b"", b"fixture-token never logged")

    def run(config, run_id, *, target, **kwargs):
        runner.publish_ready(READY, target)
        return report

    monkeypatch.setattr(runner, "parse_args", lambda: args)
    monkeypatch.setattr(runner.signal, "signal", lambda *args: None)
    monkeypatch.setattr(runner.subprocess, "run", subprocess_run)
    monkeypatch.setattr(runner, "run", run)
    assert runner.main(SimpleNamespace(call_budget=lambda: 132)) == 1
    assert len(calls) == 2
    for argv in calls:
        assert argv[:-1] == [
            "pct", "exec", "122", "--", "runuser", "-u", "hermes", "--", "env",
            "HOME=/home/hermes", "HERMES_HOME=/home/hermes/.hermes",
            "/home/hermes/.local/bin/hermes", "send", "-q", "--to",
            "telegram:-1004336513883:5", "--",
        ]
    assert READY["ring_until"] in calls[0][-1] and "86400" in calls[0][-1]
    assert "независимо от личности посетителя" in calls[0][-1]
    assert calls[1][-1].startswith("TEST_B_REPORT=")
    assert json.loads(calls[1][-1].removeprefix("TEST_B_REPORT=")) == report
    output = capsys.readouterr().out
    assert calls[1][-1] in output
    result = "FAILED:OperatorHold" if fails else "SENT"
    assert f"TEST_B_DELIVERY=READY:{result}" in output
    assert f"TEST_B_DELIVERY=REPORT:{result}" in output
    assert "fixture-token" not in output and "fixture-token" not in str(calls)


@pytest.mark.parametrize("failure", [None, "status", "marker"])
def test_runner_sends_cancel_marker_and_waits_for_guest(monkeypatch, tmp_path, capsys, failure):
    config = runner.guest_config(runner.parse_args([*PINS, "--deferred"]), "abc")
    report = {"outcome": "CANCELLED", "reason": "cancelled_before_ring"}
    ready = "TEST_B_READY=" + json.dumps(READY)
    statuses = iter([{"exited": 0}, {"exited": 0},
                     {"exited": 1, "exitcode": 0, "out-data":
                      ready + "\nTEST_B_REPORT=" + json.dumps(report)}])
    touches = []
    sleeps = []
    status_polls = 0
    cancel_lines = []

    def command(argv, **kwargs):
        nonlocal status_polls
        if argv[:1] == ["pct"]:
            return b"fixture-token"
        assert argv == ["qm", "guest", "exec-status", "100", "321"]
        status_polls += 1
        assert touches
        cancel_lines.extend(line for line in capsys.readouterr().out.splitlines()
                            if line.startswith("TEST_B_CANCEL="))
        status = next(statuses)
        if failure == "status" and status_polls == 1:
            raise runner.OperatorHold("operator_transport_failed")
        if failure == "marker" and status_polls == 1:
            assert cancel_lines == ["TEST_B_CANCEL=UNCONFIRMED:TimeoutExpired"]
        return json.dumps(status)

    def qga(argv, payload=None, *, detached=False, isolated=False):
        assert isolated
        if detached:
            token, framing, _ = payload.split(b"\n", 2)
            assert token == b"fixture-token" and json.loads(framing)[0] == config
            return 321
        if argv[0] == "docker":
            touches.append(argv)
            if failure == "marker" and len(touches) == 1:
                raise subprocess.TimeoutExpired(argv, 25)
            return ""
        assert argv[-1] == "/run/comelit-test-b-abc"
        return ready

    monkeypatch.setattr(runner.os, "geteuid", lambda: 0)
    monkeypatch.setattr(runner, "open", lambda *args: (tmp_path / "lock").open("a"), raising=False)
    monkeypatch.setattr(runner, "command", command)
    monkeypatch.setattr(runner, "qga", qga)
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: 0, sleep=sleeps.append))
    assert runner.run(config, "abc", cancelled=lambda: True, call_budget=132) == report
    attempts = 2 if failure == "marker" else 1
    assert touches == [["docker", "exec", "homeassistant", "touch", config["cancel_path"]]] * attempts
    expected = ["TEST_B_CANCEL=UNCONFIRMED:TimeoutExpired"] if failure == "marker" else []
    assert cancel_lines == [*expected, "TEST_B_CANCEL=REQUESTED"]
    assert sleeps == [5, 5]


@pytest.mark.parametrize("cancel_status", ["not_requested", "confirmed", "unconfirmed"])
def test_runner_delivers_hold_after_status_loss(monkeypatch, tmp_path, capsys, cancel_status):
    args = runner.parse_args([*PINS, "--deferred"])
    now = 0
    status_polls = 0
    signal_handlers = {}
    deliveries = []
    touches = []
    marker = ["docker", "exec", "homeassistant", "touch", "/run/comelit-test-b-abc.cancel"]

    def sleep(seconds):
        nonlocal now
        now += seconds

    def subprocess_run(argv, **kwargs):
        nonlocal status_polls
        if argv[:3] == ["qm", "guest", "exec-status"]:
            assert argv == ["qm", "guest", "exec-status", "100", "321"]
            status_polls += 1
            if status_polls == 1:
                return subprocess.CompletedProcess(argv, 0, b'{"exited": 0}')
            if status_polls == 2 and cancel_status != "not_requested":
                signal_handlers[runner.signal.SIGINT](runner.signal.SIGINT, None)
            if status_polls % 2:
                return subprocess.CompletedProcess(argv, 0, b"{")
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if argv[3:5] == ["--", "python3"]:
            return subprocess.CompletedProcess(argv, 0, b"fixture-token")
        assert "send" in argv and args.notify_target in argv
        deliveries.append(argv[-1])
        return subprocess.CompletedProcess(argv, 0, b"")

    def qga(argv, payload=None, *, detached=False, isolated=False):
        assert isolated
        if detached:
            return 321
        if argv == marker:
            touches.append(argv)
            if cancel_status == "unconfirmed":
                raise OSError("QGA unavailable")
            return ""
        assert argv[-1] == "/run/comelit-test-b-abc"
        return "TEST_B_READY=" + json.dumps(READY)

    monkeypatch.setattr(runner, "parse_args", lambda: args)
    monkeypatch.setattr(runner.secrets, "token_hex", lambda _: "abc")
    monkeypatch.setattr(runner.signal, "signal", signal_handlers.__setitem__)
    monkeypatch.setattr(runner.os, "geteuid", lambda: 0)
    monkeypatch.setattr(runner, "open", lambda *args: (tmp_path / "lock").open("a"), raising=False)
    monkeypatch.setattr(runner.subprocess, "run", subprocess_run)
    monkeypatch.setattr(runner, "qga", qga)
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))

    assert runner.main(SimpleNamespace(call_budget=lambda: 132)) == 1
    assert status_polls == 1 + runner.DEFERRED_POLL_FAILURE_LIMIT
    assert len(deliveries) == 2
    report_line = deliveries[-1]
    assert report_line.startswith("TEST_B_REPORT=")
    report = json.loads(report_line.removeprefix("TEST_B_REPORT="))
    assert report["outcome"] == "HOLD"
    assert report["reason"] == "guest_poll_unavailable"
    assert report["guest_may_remain_armed"] is True
    assert report["run_id"] == "abc"
    assert report["cancel_status"] == cancel_status
    recovery = "qm guest exec 100 -- docker exec homeassistant touch /run/comelit-test-b-abc.cancel"
    assert recovery in report["operator_action"]
    output = capsys.readouterr().out
    assert report_line in output
    assert "TEST_B_DELIVERY=REPORT:SENT" in output
    if cancel_status == "unconfirmed":
        assert len(touches) == runner.DEFERRED_POLL_FAILURE_LIMIT
        assert output.count("TEST_B_CANCEL=UNCONFIRMED:OSError") == 1
        assert "TEST_B_CANCEL=REQUESTED" not in output
    else:
        assert len(touches) == int(cancel_status == "confirmed")


def test_ct122_requires_deferred():
    with pytest.raises(SystemExit):
        runner.parse_args([*PINS, "--ct122"])


@pytest.mark.parametrize("failure", [None, "disconnect", "no_report", "duplicate", "launch"])
def test_ct122_exchange(monkeypatch, failure):
    args = runner.parse_args([*PINS, "--ct122", "--deferred", "--detach"])
    config = runner.guest_config(args, "abc")
    sent = []
    launches = []
    report = {"outcome": "EXPIRED", "phases": [READY]}

    class Input:
        def write(self, payload):
            token, header, body = payload.split(b"\n", 2)
            guest, client_size, adapter_size = json.loads(header)
            assert not token and guest["supervisor"] is True
            assert len(body) == client_size + adapter_size

        async def drain(self):
            pass

        def close(self):
            pass

    async def launch(*argv, **kwargs):
        launches.append(argv)
        assert argv[0].endswith("/bin/ssh-ha")
        assert "sudo -n" in argv[1] and "docker exec -i" in argv[1]
        if failure == "launch":
            raise OSError
        stream = asyncio.StreamReader()
        stream.feed_data(b"TEST_B_READY=" + json.dumps(READY).encode() + b"\n")
        if failure != "no_report":
            line = b"TEST_B_REPORT=" + json.dumps(report).encode() + b"\n"
            stream.feed_data(line * (2 if failure == "duplicate" else 1))
        stream.feed_eof()

        async def wait():
            return 255 if failure == "disconnect" else 0

        return SimpleNamespace(stdin=Input(), stdout=stream, wait=wait, returncode=0)

    def send(argv, **kwargs):
        assert argv[0].endswith("/.local/bin/hermes")
        assert args.notify_target in argv
        sent.append(argv[-1])

    monkeypatch.setattr(runner, "command", send)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    result = asyncio.run(runner.run_ssh(config, "abc", args.notify_target, lambda: False, 132))
    assert len(launches) == 1
    assert len(sent) == int(failure != "launch")
    if failure:
        assert result["outcome"] == "HOLD" and result["guest_may_remain_armed"]
        assert "comelit-test-b-abc.cancel" in result["operator_action"]
    else:
        assert result == report


@pytest.mark.parametrize("recover", [True, False])
def test_ssh_cancel_retry(monkeypatch, recover):
    attempts = []
    status = {}

    def send(argv, **kwargs):
        attempts.append(argv)
        if not recover or len(attempts) == 1:
            raise OSError

    monkeypatch.setattr(runner, "command", send)
    monkeypatch.setattr(runner, "DEFERRED_POLL_INTERVAL", 0)
    if recover:
        asyncio.run(runner.request_ssh_cancel(["marker"], status))
        assert status["cancel_status"] == "requested"
        assert len(attempts) == 2
    else:
        with pytest.raises(runner.OperatorHold, match="ssh_cancel_unconfirmed"):
            asyncio.run(runner.request_ssh_cancel(["marker"], status))
        assert status["cancel_status"] == "unconfirmed"
        assert len(attempts) == runner.DEFERRED_POLL_FAILURE_LIMIT


def test_guest_refuses_concurrent_diagnostic(tmp_path):
    lock = tmp_path / "common.lock"
    loader = runner.LOADER.replace("/run/comelit-live-test.lock", str(lock))
    with lock.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for token in (b"fixture", b""):
            output = subprocess.check_output(
                [sys.executable, "-I", "-B", "-c", loader],
                input=token + b"\n[{},0,0]\n", timeout=5,
            )
            assert runner.tagged(output.decode(), "TEST_B_REPORT=") == {
                "outcome": "HOLD", "reason": "diagnostic_busy",
            }


LOG_PREFIX = b"2026-12-21T18:55:10Z INFO (MainThread) [custom_components.comelit.runtime] "
RECORDER = b"2026-12-21T18:55:10Z DEBUG (Recorder) [homeassistant.components.recorder.statistics] "


async def feed_logs(data, rows):
    reader = asyncio.StreamReader()
    records = SimpleNamespace(record=lambda at, message: rows.append((at, message)))
    task = asyncio.create_task(runner.log_stream(reader, records))
    assert runner.log_stream_status(task) is None
    for start in range(0, len(data), 8191):
        reader.feed_data(data[start:start + 8191])
        await asyncio.sleep(0)
    reader.feed_eof()
    await asyncio.wait({task}, timeout=2)
    assert task.done()
    return runner.log_stream_status(task)


def test_log_stream_survives_recorder_burst_and_preserves_framing():
    rows = []
    data = (LOG_PREFIX + b"before\n"
            + RECORDER.ljust(91388, b"x") + b"\n"
            + RECORDER.ljust(2 ** 20, b"y") + LOG_PREFIX + b"false evidence\n"
            + LOG_PREFIX + "после\r\n".encode()
            + LOG_PREFIX + b"incomplete")
    assert asyncio.run(feed_logs(data, rows)) == "ha_log_stream_eof"
    assert rows == [("2026-12-21T18:55:10Z", "before"), ("2026-12-21T18:55:10Z", "после")]


def test_log_stream_comelit_limit_is_inclusive_and_loss_fails_closed():
    rows = []
    full = LOG_PREFIX.ljust(65536, b"x")
    data = full + b"\n" + full + b"y\n" + LOG_PREFIX + b"untrusted\n"
    assert asyncio.run(feed_logs(data, rows)) == "ha_log_comelit_line_too_long"
    assert rows == [("2026-12-21T18:55:10Z", "x" * (65536 - len(LOG_PREFIX)))]


def test_log_stream_reader_error_is_sanitized():
    async def broken():
        reader = asyncio.StreamReader()
        reader.set_exception(OSError("private detail"))
        task = asyncio.create_task(runner.log_stream(reader, None))
        await asyncio.wait({task})
        return runner.log_stream_status(task)

    assert asyncio.run(broken()) == "ha_log_stream_error"


@pytest.fixture
def evidence_client(monkeypatch):
    client_spec = importlib.util.spec_from_file_location(
        "test_b_log_client", path.with_name("comelit_test_b_client.py"))
    module = importlib.util.module_from_spec(client_spec)
    monkeypatch.setitem(sys.modules, client_spec.name, module)
    client_spec.loader.exec_module(module)
    return module


def replay(data, client):
    rows = []
    assert asyncio.run(feed_logs(data, rows)) == "ha_log_stream_eof"
    records = client.LogEvidence()
    for at, message in rows:
        records.record(at, message)
    return records


@pytest.mark.parametrize("colour,reset", [
    (b"", b""), (b"\x1b[32m", b"\x1b[0m"), (b"\x1b[1;32m", b"\x1b[39m\x1b[m"),
])
def test_docker_log_audio_evidence(evidence_client, colour, reset):
    def row(marker, logger=b"runtime"):
        return (b"2026-12-21T19:42:13.447Z " + colour
                + b"2026-12-21 22:42:13 INFO (MainThread) [custom_components.comelit."
                + logger + b"] Comelit audio scope=a2 " + marker + reset + b"\r\n")

    before = (row(b"native_ipc=available") + row(b"native_rx=pending")
              + row(b"viewer_action=listen subscribed=True backend_mic=off", b"miniapp.views")
              + row(b"native_rx=ready reason=bound"))
    # Split the first reset across reader feeds, after an unrelated long line.
    padding = 12 * 8191 - len(row(b"native_ipc=available")) + len(reset)
    data = RECORDER.ljust(padding, b"x") + b"\n" + before
    records = replay(data, evidence_client)
    early = records.sample("a2")
    assert early["native_ipc"] and early["native_rx_packets"] == 0
    assert early["first_ws_rx"] is False and early["native_tx_packets"] == 0
    assert early["binding"] is None
    assert "native_rx_packets" not in records.sample("a1")

    # Synthetic continuation checks strict fullmatch markers after Answer.
    data += (row(b"native_tx=bound revision=1 reason=bound")
             + row(b"native_rx_packets=37")
             + row(b"viewer=first_ws_rx", b"miniapp.views")
             + row(b"revision=1 native_tx_packets=100 state=flushed")
             + row(b"viewer=closed ws_rx_frames=37 ipc_rx_frames=37", b"miniapp.views"))
    records = replay(data, evidence_client)
    late = records.sample("a2")
    assert late["binding"] == 1 and late["tx_stopped"]
    assert late["native_tx_packets"] == 100 and late["first_ws_rx"]
    assert late["native_rx_packets"] == late["ipc_rx_frames"] == late["ws_rx_frames"] == 37
    with pytest.raises(evidence_client.Hold, match="duplicate_audio_viewer_close"):
        records.record("unused", "Comelit audio scope=a2 viewer=closed ws_rx_frames=0 ipc_rx_frames=0")


@pytest.mark.parametrize("marker", [
    b"native_ipc=avail\x1b[0mable", b"native_ipc=available\x1b[2K",
    b"native_ipc=available\x1b[0mextra", b"native_ipc=available\x1b[",
])
def test_invalid_log_marker_cannot_supply_evidence(evidence_client, marker):
    records = replay(LOG_PREFIX + b"Comelit audio scope=a1 " + marker + b"\n", evidence_client)
    assert "native_rx_packets" not in records.sample("a1")


def test_coloured_terminal_evidence_and_ambiguous_open(evidence_client):
    start = b"COMELIT_MINIAPP_WEBCODECS entity=camera.test event=session_open elapsed_ms=1 units=0 bytes=0"
    data = (LOG_PREFIX + b"\x1b[32m" + start + b"\x1b[0m\n" + LOG_PREFIX
            + b"Comelit native admission: P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED\x1b[0m\n")
    at = evidence_client.timestamp("2026-12-21T18:55:09Z")
    sample = replay(data, evidence_client).sample(None)
    assert sample["release_uncertain"]
    assert evidence_client.open_timeline(sample["open_logs"], "camera.test", at)[0]["marker"] == "session_open"
    both = replay(data + data, evidence_client).sample(None)
    assert evidence_client.open_timeline(both["open_logs"], "camera.test", at) == []
