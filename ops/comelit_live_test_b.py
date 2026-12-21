#!/usr/bin/env python3
"""Run the one-shot Test B client from Proxmox or CT122."""

import argparse
import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import signal
import subprocess
import sys
import time

ENTITY = "camera.comelit_entrance"
ROOT = Path("/config/custom_components/comelit")
MARKER = Path("/config/.storage/comelit.media-reservation")
GUARD = Path(str(MARKER) + ".guard")
TOKEN_PATH = "/root/.config/comelit-live-verify/ha.token"
GUEST = "100"
CT = "122"
DEFAULT_WAIT = 86400
NOTIFY_TARGET = "telegram:-1004336513883:5"
GUEST_SETUP_ALLOWANCE = 60
# Six failed polls with a five-second pause and a status timeout of five
# seconds allow about 30–60 seconds for status recovery, plus marker I/O.
DEFERRED_POLL_FAILURE_LIMIT = 6
DEFERRED_POLL_INTERVAL = 5
DEFERRED_STATUS_TIMEOUT = 5

# Test A's root-only token reader. Its output is captured and passed via stdin.
READ_TOKEN = r"""
import os, stat, sys
p = sys.argv[1]
d = os.lstat(os.path.dirname(p))
assert stat.S_ISDIR(d.st_mode) and d.st_uid == 0 and stat.S_IMODE(d.st_mode) == 0o700
fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)
with os.fdopen(fd, "rb") as f:
    s = os.fstat(f.fileno())
    assert stat.S_ISREG(s.st_mode) and s.st_uid == 0
    assert stat.S_IMODE(s.st_mode) == 0o600 and s.st_nlink == 1
    data = f.read(4097)
assert 0 < len(data) <= 4096
sys.stdout.buffer.write(data)
"""

# Read the exact framed payload without buffering any subsequent Docker logs.
LOADER = r"""
import fcntl, json, os, sys, types
def line():
    result = bytearray()
    while (byte := os.read(0, 1)) and byte != b"\n":
        result.extend(byte)
    if not byte:
        raise EOFError
    return result
def exact(size):
    result = bytearray()
    while len(result) < size:
        chunk = os.read(0, size - len(result))
        if not chunk:
            raise EOFError
        result.extend(chunk)
    return bytes(result)
token = line().decode("ascii")
cfg, client_len, adapter_len = json.loads(line())
client = exact(client_len)
adapter = exact(adapter_len)
# Both launchers enter the same HA container. Keep the descriptor open
# until the diagnostic interpreter exits, even if its parent disappears.
lock = os.open("/run/comelit-live-test.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print('TEST_B_REPORT={"outcome":"HOLD","reason":"diagnostic_busy"}', flush=True)
    sys.exit(0)
module = types.ModuleType("comelit_test_b_client")
sys.modules[module.__name__] = module
exec(compile(client, "comelit_test_b_client.py", "exec"), module.__dict__)
adapter_ns = {"__name__": "comelit_test_b_guest"}
exec(compile(adapter, "comelit_live_test_b.py", "exec"), adapter_ns)
adapter_ns["guest_main"](module, token, cfg)
"""

# QGA buffers stdout until exit. Expose only READY via a private, per-run
# guest file. Docker's existing log stream feeds evidence over the same stdin.
GUEST_RUN = r"""
umask 077
dir=$1
docker_prefix=${4:-}
echo_ready=${3:-0}
mkdir "$dir"
feed=
cleanup() {
    if [ -n "$feed" ]; then
        kill "$feed" 2>/dev/null || true
        wait "$feed" 2>/dev/null || true
    fi
    rm -f "$dir/input" "$dir/ready" "$dir/ready.new"
    rmdir "$dir"
}
trap cleanup EXIT
mkfifo "$dir/input"
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
exec 3<&0
(cat <&3; exec 3<&-; exec $docker_prefix docker logs --timestamps --since "$since" --follow homeassistant 2>&1) >"$dir/input" &
feed=$!
exec 3<&-
$docker_prefix docker exec -i homeassistant python3 -I -B -c "$2" <"$dir/input" |
    while IFS= read -r line; do
        case "$line" in
            TEST_B_READY=*)
                printf '%s\n' "$line" >"$dir/ready.new"
                mv "$dir/ready.new" "$dir/ready"
                if [ "$echo_ready" = 1 ]; then printf '%s\n' "$line"; fi
                ;;
            TEST_B_REPORT=*) printf '%s\n' "$line" ;;
        esac
    done
"""

SGR_RUN = re.compile(r"(?:\x1b\[[0-9;:]*m)+")
HA_LOG = re.compile(
    r"(?P<at>\S+) .*?\[custom_components\.comelit\."
    r"(?:miniapp\.(?:views|webcodecs)|[a-z_]+)\] (?P<message>[^\r\n]+)"
)


def helper_identity(client):
    found = []
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal():
            continue
        try:
            name = (process / "comm").read_text().strip()
            if name in {"comelit-v4", "comelit-media"}:
                executable = (process / "exe").readlink()
                ticks = (process / "stat").read_text().rsplit(")", 1)[1].split()[19]
                found.append((process.name, name, executable, ticks))
        except (FileNotFoundError, ProcessLookupError):
            continue
    client.require(len(found) == 1 and found[0][1:3] == ("comelit-v4", ROOT / "native/comelit-v4"),
                   "helper_identity_unavailable")
    return found[0]


def check_install(client, config):
    manifest = json.loads((ROOT / "manifest.json").read_text())
    client.require(manifest.get("version") == config["version"], "installed_version_mismatch")
    for name in ("comelit-v4", "comelit-media"):
        digest = hashlib.sha256((ROOT / "native" / name).read_bytes()).hexdigest()
        client.require(digest == config[name], "installed_native_hash_mismatch")
    client.require(GUARD.is_file() and not GUARD.is_symlink() and GUARD.stat().st_size == 0,
                   "reservation_guard_unavailable")


LOG_LINE_LIMIT = 64 * 1024


def log_message(message):
    """Remove HA colour wrappers without joining fragments inside a marker."""
    if start := SGR_RUN.match(message):
        message = message[start.end():]
    escape = message.find("\x1b")
    if escape >= 0 and SGR_RUN.fullmatch(message, escape):
        return message[:escape].rstrip()
    return message


async def log_stream(reader, records):
    # Docker multiplexes all HA loggers. Keep at most one bounded prefix and
    # never parse a discarded line's tail as a fresh evidence record.
    line = bytearray()
    skipping = False
    while chunk := await reader.read(16384):
        parts = chunk.split(b"\n")
        for index, part in enumerate(parts):
            if not skipping:
                space = LOG_LINE_LIMIT - len(line)
                line.extend(part[:space])
                if len(part) > space:
                    if b"[custom_components.comelit." in line:
                        return "ha_log_comelit_line_too_long"
                    skipping = True
                    line.clear()
            if index == len(parts) - 1:
                break
            if not skipping:
                text = line.decode("utf-8", errors="replace").rstrip()
                if match := HA_LOG.fullmatch(text):
                    records.record(match["at"], log_message(match["message"]))
            line.clear()
            skipping = False
    # A partial final record cannot prove anything.
    return "ha_log_stream_eof"


def log_stream_status(logs):
    if not logs.done():
        return None
    if logs.cancelled() or logs.exception() is not None:
        # Never include exception text or raw HA log bytes in a report.
        return "ha_log_stream_error"
    return logs.result()


async def guest_run(client, token, config):
    check_install(client, config)
    identity = helper_identity(client)
    identity_epoch = None
    deferred = config.get("deferred", False)
    cancel_path = config.get("cancel_path")
    timing = client.Timing(ring=config["ring"])
    supervisor = config.get("supervisor", False)
    ha = client.HA("http://127.0.0.1:8123", None if supervisor else token, timing.io,
                   supervisor=supervisor)
    # Detect missing PyAV before reporting readiness.
    client.PyAVDecoder()
    records = client.LogEvidence()
    reader = asyncio.StreamReader()
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer,
    )
    logs = asyncio.create_task(log_stream(reader, records))

    def observer_alive():
        if reason := log_stream_status(logs):
            raise client.Hold(reason)
        return True

    async def probe(scope):
        nonlocal identity, identity_epoch
        observer_alive()
        current = helper_identity(client)
        if deferred and identity_epoch is not None and identity_epoch != scenario.listener_epoch:
            # A witnessed listener rotation can replace the native process.
            identity = current
        client.require(current == identity, "native_helper_changed")
        identity_epoch = scenario.listener_epoch
        try:
            MARKER.lstat()
            reserved = True
        except FileNotFoundError:
            reserved = False
        return {**records.sample(scope), "reservation": reserved}

    def emit(row):
        if row["phase"] == "ready":
            print("TEST_B_READY=" + json.dumps(row, separators=(",", ":")), flush=True)

    scenario = client.TestB(
        ha, ENTITY, client.PyAVDecoder, probe, timing, emit, deferred=deferred,
        cancel=(lambda: os.path.exists(cancel_path)) if cancel_path else None,
        observer_alive=observer_alive,
    )
    try:
        # Fixed allowance for authentication, readbacks and socket closure.
        async with asyncio.timeout(timing.run_budget() + GUEST_SETUP_ALLOWANCE):
            report = await scenario.run()
        if report["outcome"] == "PASS":
            try:
                check_install(client, config)
                client.require(helper_identity(client) == identity, "native_helper_changed")
            except (client.Hold, OSError, ValueError, KeyError) as exc:
                report.update(outcome="HOLD", reason=str(exc) if isinstance(exc, client.Hold)
                              else "postflight_install_unavailable")
        return report
    except TimeoutError:
        scenario.report.update(outcome="HOLD", reason="run_deadline_exceeded")
        return scenario.report
    finally:
        logs.cancel()
        await asyncio.gather(logs, return_exceptions=True)
        transport.close()


def guest_main(client, token, config):
    try:
        report = asyncio.run(guest_run(client, token, config))
    except client.Hold as exc:
        report = {"outcome": "HOLD", "reason": str(exc)}
    except Exception as exc:
        report = {"outcome": "HOLD", "reason": type(exc).__name__}
    finally:
        if cancel_path := config.get("cancel_path"):
            try:
                Path(cancel_path).unlink(missing_ok=True)
            except OSError:
                report["cancel_marker_cleanup_failed"] = True
    print("TEST_B_REPORT=" + json.dumps(report, separators=(",", ":")), flush=True)


class OperatorHold(Exception):
    pass


TRANSPORT_ERRORS = (OperatorHold, OSError, ValueError, subprocess.TimeoutExpired)


def command(args, data=None, timeout=25, *, isolated=False):
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout,
                            start_new_session=isolated)
    if result.returncode:
        raise OperatorHold("operator_transport_failed")
    return result.stdout


def qga(args, data=None, *, detached=False, isolated=False):
    mode = ["--synchronous", "0"] if detached else ["--timeout", "8"]
    if data is not None:
        mode += ["--pass-stdin", "1"]
    result = json.loads(command(["qm", "guest", "exec", GUEST, *mode, "--", *args],
                                data, isolated=isolated))
    if isolated and not isinstance(result, dict):
        raise ValueError("invalid_guest_result")
    if detached:
        if type(result.get("pid")) is not int:
            raise OperatorHold("guest_pid_missing")
        return result["pid"]
    return guest_output(result)


def guest_output(result):
    if (result.get("exited") != 1 or result.get("exitcode") != 0
            or result.get("out-truncated") or result.get("err-truncated")):
        raise OperatorHold("guest_result_unavailable")
    return result.get("out-data", "")


def tagged(output, tag):
    lines = [line[len(tag):] for line in output.splitlines() if line.startswith(tag)]
    if len(lines) != 1:
        raise OperatorHold("guest_evidence_unavailable")
    return json.loads(lines[0])


def delivery(target, kind, message, *, local=False):
    args = ["pct", "exec", CT, "--", "runuser", "-u", "hermes", "--", "env",
            "HOME=/home/hermes", "HERMES_HOME=/home/hermes/.hermes",
            "/home/hermes/.local/bin/hermes", "send", "-q", "--to", target, "--", message]
    if local:
        args = [str(Path.home() / ".local/bin/hermes"), "send", "-q", "--to", target, "--", message]
    try:
        command(args, isolated=True)
    except (OperatorHold, OSError, subprocess.TimeoutExpired) as exc:
        print(f"TEST_B_DELIVERY={kind}:FAILED:{type(exc).__name__}", flush=True)
    else:
        print(f"TEST_B_DELIVERY={kind}:SENT", flush=True)


def publish_ready(row, target, *, local=False):
    print("TEST_B_READY=" + json.dumps(row, separators=(",", ":")), flush=True)
    if target is not None:
        message = (f"Comelit Test B готов. Ожидание {row['ring_window_seconds']} с, "
                   f"до {row['ring_until']} UTC.")
        if row.get("deferred"):
            message += (" Первый подходящий физический звонок запускает тест автоматически, "
                        "независимо от личности посетителя.")
        delivery(target, "READY", message, local=local)


def guest_config(args, run_id):
    config = {"version": args.version, "ring": args.wait_window if args.deferred else args.ring_window,
              "comelit-v4": args.v4_sha, "comelit-media": args.media_sha}
    if args.deferred:
        config.update(deferred=True, cancel_path=f"/run/comelit-test-b-{run_id}.cancel")
    return config


def run(config, run_id, *, target=None, cancelled=None, call_budget=None):
    if os.geteuid() != 0:
        raise OperatorHold("root_required")
    # Serialize with Test A. HA's own leases still control media admission.
    with open("/run/lock/comelit-live-test-a.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        client = Path(__file__).with_name("comelit_test_b_client.py").read_bytes()
        adapter = Path(__file__).read_bytes()
        deferred = config.get("deferred", False)
        token = command(["pct", "exec", CT, "--", "python3", "-I", "-B", "-c",
                         READ_TOKEN, TOKEN_PATH], isolated=deferred).strip()
        if re.fullmatch(rb"[A-Za-z0-9_.-]{1,4096}", token) is None:
            raise OperatorHold("token_unavailable")
        framing = json.dumps([config, len(client), len(adapter)], separators=(",", ":")).encode()
        payload = token + b"\n" + framing + b"\n" + client + adapter
        directory = "/run/comelit-test-b-" + run_id
        launch = ["/bin/sh", "-eu", "-c", GUEST_RUN, "test-b", directory, LOADER]
        if deferred:
            launch.append("1")
            cancel_args = ["docker", "exec", "homeassistant", "touch", config["cancel_path"]]
        allowance = call_budget + GUEST_SETUP_ALLOWANCE + 60 if deferred else 230
        hold_reason = "guest_completion_unconfirmed"
        try:
            pid = qga(launch, payload, detached=True, isolated=deferred)
        except TRANSPORT_ERRORS:
            if not deferred:
                raise
            # The guest may have accepted the launch before QGA lost the reply.
            pid = None
            hold_reason = "guest_launch_unconfirmed"
        ready = False
        cancel_status = "not_requested"
        last_cancel_error = None
        poll_failures = 0
        deadline = time.monotonic() + config["ring"] + allowance
        while deferred or time.monotonic() < deadline:
            if deferred and cancel_status != "confirmed" and (
                    cancelled() or cancel_status == "unconfirmed"):
                cancel_status = "unconfirmed"
                try:
                    qga(cancel_args, isolated=True)
                except TRANSPORT_ERRORS as exc:
                    error = str(exc) if isinstance(exc, OperatorHold) else type(exc).__name__
                    if error != last_cancel_error:
                        print(f"TEST_B_CANCEL=UNCONFIRMED:{error}", flush=True)
                        last_cancel_error = error
                else:
                    cancel_status = "confirmed"
                    print("TEST_B_CANCEL=REQUESTED", flush=True)
            if deferred and (pid is None or time.monotonic() >= deadline):
                break
            if poll_failures >= DEFERRED_POLL_FAILURE_LIMIT:
                hold_reason = "guest_poll_unavailable"
                break
            try:
                result = json.loads(command(
                    ["qm", "guest", "exec-status", GUEST, str(pid)],
                    timeout=DEFERRED_STATUS_TIMEOUT if deferred else 25, isolated=deferred,
                ))
                if deferred and (not isinstance(result, dict) or result.get("exited") not in (0, 1)):
                    raise ValueError("invalid_guest_status")
                if result.get("exited"):
                    output = guest_output(result)
                    if deferred and not ready and any(line.startswith("TEST_B_READY=")
                                                     for line in output.splitlines()):
                        publish_ready(tagged(output, "TEST_B_READY="), target)
                    report = tagged(output, "TEST_B_REPORT=")
                    if deferred and (not isinstance(report, dict) or "outcome" not in report):
                        raise ValueError("invalid_guest_report")
                    return report
                if not ready:
                    output = qga(["/bin/sh", "-c", 'if [ -f "$1/ready" ]; then cat "$1/ready"; fi',
                                  "test-b-ready", directory], isolated=deferred)
                    if output:
                        row = tagged(output, "TEST_B_READY=")
                        publish_ready(row, target)
                        ready = True
            except TRANSPORT_ERRORS:
                if not deferred:
                    raise
                poll_failures += 1
            else:
                poll_failures = 0
            time.sleep(DEFERRED_POLL_INTERVAL if deferred and (
                poll_failures or ready or cancel_status == "unconfirmed") else 1)
        if not deferred:
            raise OperatorHold(hold_reason)
        cancel_command = " ".join(["qm", "guest", "exec", GUEST, "--", *cancel_args])
        return {
            "outcome": "HOLD",
            "reason": hold_reason,
            "guest_may_remain_armed": True,
            "run_id": run_id,
            "cancel_status": cancel_status,
            "operator_action": (
                f"The guest may still be armed. To request cancellation from the Proxmox "
                f"host, run: {cancel_command}\n"
                "Check the current call in Home Assistant and end it with the normal controls "
                "if still active. Wait for the guest deadline, then confirm idle and reservation "
                "clear before another run."
            ),
        }


def ssh_command(*args):
    # ssh-ha forwards one shell command. Only fixed commands and a locally
    # generated hex run ID are used. Python sources travel over stdin.
    return [str(Path.home() / "bin/ssh-ha"), shlex.join(args)]


async def request_ssh_cancel(argv, status):
    for attempt in range(DEFERRED_POLL_FAILURE_LIMIT):
        status["cancel_status"] = "unconfirmed"
        try:
            await asyncio.to_thread(command, argv, timeout=8, isolated=True)
        except TRANSPORT_ERRORS:
            print("TEST_B_CANCEL=UNCONFIRMED", flush=True)
            if attempt + 1 < DEFERRED_POLL_FAILURE_LIMIT:
                await asyncio.sleep(DEFERRED_POLL_INTERVAL)
        else:
            status["cancel_status"] = "requested"
            print("TEST_B_CANCEL=REQUESTED", flush=True)
            return
    raise OperatorHold("ssh_cancel_unconfirmed")


async def ssh_exchange(proc, payload, config, target, started):
    proc.stdin.write(payload)
    await proc.stdin.drain()
    proc.stdin.close()
    ready = report = None
    async for line in proc.stdout:
        if line.startswith(b"TEST_B_READY="):
            if ready is not None or report is not None:
                raise OperatorHold("unexpected_ready")
            ready = tagged(line.decode(), "TEST_B_READY=")
            if (not isinstance(ready, dict) or ready.get("phase") != "ready"
                    or ready.get("deferred") is not True
                    or ready.get("ring_window_seconds") != config["ring"]
                    or not isinstance(ready.get("ring_until"), str)):
                raise OperatorHold("invalid_ready")
            started.set()
            await asyncio.to_thread(publish_ready, ready, target, local=True)
        elif line.startswith(b"TEST_B_REPORT="):
            if report is not None:
                raise OperatorHold("duplicate_report")
            report = tagged(line.decode(), "TEST_B_REPORT=")
    if await proc.wait() != 0 or not isinstance(report, dict):
        raise OperatorHold("ssh_completion_unconfirmed")
    outcome = report.get("outcome")
    if outcome not in ("PASS", "FAIL", "HOLD", "CANCELLED", "EXPIRED"):
        raise OperatorHold("invalid_guest_report")
    if outcome in ("PASS", "FAIL", "EXPIRED"):
        phases = report.get("phases")
        if not ready or not isinstance(phases, list) or not phases or phases[0] != ready:
            raise OperatorHold("missing_ready_evidence")
    return report


async def run_ssh(config, run_id, target, cancelled, call_budget):
    config = dict(config, supervisor=True)
    client = Path(__file__).with_name("comelit_test_b_client.py").read_bytes()
    adapter = Path(__file__).read_bytes()
    framing = json.dumps([config, len(client), len(adapter)], separators=(",", ":")).encode()
    payload = b"\n" + framing + b"\n" + client + adapter
    launch = ssh_command("/bin/sh", "-eu", "-c", GUEST_RUN, "test-b",
                         "/tmp/comelit-test-b-" + run_id, LOADER, "1", "sudo -n")
    cancel = ssh_command("sudo", "-n", "docker", "exec", "homeassistant",
                         "touch", config["cancel_path"])
    status = {"cancel_status": "not_requested"}
    started = asyncio.Event()
    proc = exchange = marker = None
    try:
        async with asyncio.timeout(config["ring"] + call_budget + GUEST_SETUP_ALLOWANCE + 60):
            proc = await asyncio.create_subprocess_exec(
                *launch, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True,
            )
            ready_by = time.monotonic() + GUEST_SETUP_ALLOWANCE
            exchange = asyncio.create_task(ssh_exchange(proc, payload, config, target, started))
            while not exchange.done():
                if cancelled() and marker is None:
                    marker = asyncio.create_task(request_ssh_cancel(cancel, status))
                if not started.is_set() and time.monotonic() >= ready_by:
                    raise OperatorHold("ssh_ready_unconfirmed")
                if marker is not None and marker.done():
                    marker.result()
                await asyncio.wait({exchange}, timeout=0.5)
            return exchange.result()
    except (OperatorHold, OSError, ValueError, TimeoutError, TypeError, KeyError) as exc:
        # Even a failed launch reply can follow successful remote admission.
        if marker is None and (cancelled() or (proc is not None and not started.is_set())):
            marker = asyncio.create_task(request_ssh_cancel(cancel, status))
        if marker is not None:
            await asyncio.gather(marker, return_exceptions=True)
        return {
            "outcome": "HOLD", "reason": str(exc) if isinstance(exc, OperatorHold)
            else "ssh_completion_unconfirmed", "run_id": run_id, **status,
            "guest_may_remain_armed": True,
            "operator_action": (
                "Guest may still be armed. Request cancellation on CT122 with "
                + shlex.join(cancel) + ". Check HA and end any active test call using normal "
                "controls. Wait for the guest deadline and verify idle and reservation clear."
            ),
        }
    finally:
        tasks = [task for task in (exchange, marker) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if proc is not None and proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except TimeoutError:
                pass


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-live", action="store_true", required=True)
    parser.add_argument("--ring-window", type=int, metavar="SECONDS")
    parser.add_argument("--deferred", action="store_true")
    parser.add_argument("--ct122", action="store_true", help="SSH to HA with Supervisor socket")
    parser.add_argument("--wait-window", type=int, metavar="SECONDS")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--detach", action="store_true")
    mode.add_argument("--foreground", dest="detach", action="store_false")
    parser.set_defaults(detach=False)
    parser.add_argument("--notify-target")
    parser.add_argument("--version", default="1.8.1b3", choices=["1.8.1b3"])
    parser.add_argument("--v4-sha", required=True)
    parser.add_argument("--media-sha", required=True)
    args = parser.parse_args(argv)
    if args.ct122 and not args.deferred:
        parser.error("--ct122 requires --deferred")
    if args.deferred:
        if args.ring_window is not None:
            parser.error("--ring-window cannot be used with --deferred")
        if args.wait_window is None:
            args.wait_window = DEFAULT_WAIT
        if not 5 <= args.wait_window <= DEFAULT_WAIT:
            parser.error("--wait-window must be between 5 and 86400 seconds")
        if args.notify_target is None:
            args.notify_target = NOTIFY_TARGET
    elif args.wait_window is not None:
        parser.error("--wait-window requires --deferred")
    if args.ring_window is None:
        args.ring_window = 45
    if not 5 <= args.ring_window <= 120:
        parser.error("--ring-window must be between 5 and 120 seconds")
    if any(re.fullmatch(r"[a-f0-9]{64}", digest) is None for digest in (args.v4_sha, args.media_sha)):
        parser.error("native SHA-256 pins must contain 64 lowercase hex digits")
    return args


def detach(run_id, ring, *, deferred=False, local=False):
    base = Path.home() / ".local/state" if local else Path("/run")
    if local:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = base / f"comelit-test-b-{run_id}"
    directory.mkdir(mode=0o700)
    log = directory / "run.log"
    with os.fdopen(os.open(log, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        sys.stdout.flush()
        sys.stderr.flush()
        pid = os.fork()
        if pid:
            run = f" run_id={run_id}" if deferred else ""
            print(f"TEST_B_DETACHED pid={pid} log={log} wait_seconds={ring}{run}", flush=True)
            return True
        os.setsid()
        with open(os.devnull, "rb") as stdin:
            os.dup2(stdin.fileno(), 0)
        os.dup2(stream.fileno(), 1)
        os.dup2(stream.fileno(), 2)
    with os.fdopen(os.open(directory / "pid", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                   "w") as pid_file:
        pid_file.write(f"{os.getpid()}\n")
    return False


def main(timing):
    args = parse_args()
    run_id = secrets.token_hex(8)
    config = guest_config(args, run_id)
    cancel_requested = False

    def request_cancel(signum, frame):
        nonlocal cancel_requested
        cancel_requested = True

    if args.deferred:
        signal.signal(signal.SIGINT, request_cancel)
        signal.signal(signal.SIGTERM, request_cancel)
    try:
        if args.detach:
            if not args.ct122 and os.geteuid() != 0:
                raise OperatorHold("root_required")
            if detach(run_id, config["ring"], deferred=args.deferred, local=args.ct122):
                return 0
        if args.ct122:
            report = asyncio.run(run_ssh(config, run_id, args.notify_target,
                                           lambda: cancel_requested, timing.call_budget()))
        else:
            report = run(config, run_id, target=args.notify_target, cancelled=lambda: cancel_requested,
                         call_budget=timing.call_budget())
    except OperatorHold as exc:
        report = {"outcome": "HOLD", "reason": str(exc)}
    except (Exception, KeyboardInterrupt) as exc:
        report = {"outcome": "HOLD", "reason": type(exc).__name__}
    if "operations" not in report and report["outcome"] == "HOLD" and "operator_action" not in report:
        report["operator_action"] = (
            "If readiness was announced, wait for the bounded guest run to end. "
            "Check the current call in Home Assistant and end it with the normal controls "
            "if still active. Confirm idle and reservation clear before another run."
        )
    message = "TEST_B_REPORT=" + json.dumps(report, separators=(",", ":"))
    print(message, flush=True)
    if args.notify_target is not None:
        delivery(args.notify_target, "REPORT", message, local=args.ct122)
    return 0 if report["outcome"] == "PASS" else 1


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    from comelit_test_b_client import Timing

    sys.exit(main(Timing()))
