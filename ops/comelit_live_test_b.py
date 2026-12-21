#!/usr/bin/env python3
"""Run the one-shot Test B client from the owner-authorized Proxmox console."""

import argparse
import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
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
import json, os, sys, types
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
(cat <&3; exec 3<&-; exec docker logs --timestamps --since "$since" --follow homeassistant 2>&1) >"$dir/input" &
feed=$!
exec 3<&-
docker exec -i homeassistant python3 -I -B -c "$2" <"$dir/input" |
    while IFS= read -r line; do
        case "$line" in
            TEST_B_READY=*)
                printf '%s\n' "$line" >"$dir/ready.new"
                mv "$dir/ready.new" "$dir/ready"
                ;;
            TEST_B_REPORT=*) printf '%s\n' "$line" ;;
        esac
    done
"""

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


async def log_stream(reader, records):
    while line := await reader.readline():
        text = line.decode("utf-8", errors="replace").rstrip()
        if match := HA_LOG.fullmatch(text):
            records.record(match["at"], match["message"])


async def guest_run(client, token, config):
    check_install(client, config)
    identity = helper_identity(client)
    timing = client.Timing(ring=config["ring"])
    ha = client.HA("http://127.0.0.1:8123", token, timing.io)
    # Detect missing PyAV before reporting readiness.
    client.PyAVDecoder()
    records = client.LogEvidence()
    reader = asyncio.StreamReader()
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer,
    )
    logs = asyncio.create_task(log_stream(reader, records))

    async def probe(scope):
        client.require(not logs.done(), "ha_log_stream_unavailable")
        client.require(helper_identity(client) == identity, "native_helper_changed")
        try:
            MARKER.lstat()
            reserved = True
        except FileNotFoundError:
            reserved = False
        return {**records.sample(scope), "reservation": reserved}

    def emit(row):
        if row["phase"] == "ready":
            print("TEST_B_READY=" + json.dumps(row, separators=(",", ":")), flush=True)

    scenario = client.TestB(ha, ENTITY, client.PyAVDecoder, probe, timing, emit)
    try:
        # Fixed allowance for authentication, readbacks and socket closure.
        async with asyncio.timeout(timing.run_budget() + 60):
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
    print("TEST_B_REPORT=" + json.dumps(report, separators=(",", ":")), flush=True)


class OperatorHold(Exception):
    pass


def command(args, data=None, timeout=25):
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout)
    if result.returncode:
        raise OperatorHold("operator_transport_failed")
    return result.stdout


def qga(args, data=None, *, detached=False):
    mode = ["--synchronous", "0"] if detached else ["--timeout", "8"]
    if data is not None:
        mode += ["--pass-stdin", "1"]
    result = json.loads(command(["qm", "guest", "exec", GUEST, *mode, "--", *args], data))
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


def run(config):
    if os.geteuid() != 0:
        raise OperatorHold("root_required")
    # Serialize with Test A. HA's own leases still control media admission.
    with open("/run/lock/comelit-live-test-a.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        client = Path(__file__).with_name("comelit_test_b_client.py").read_bytes()
        adapter = Path(__file__).read_bytes()
        token = command(["pct", "exec", CT, "--", "python3", "-I", "-B", "-c",
                         READ_TOKEN, TOKEN_PATH]).strip()
        if re.fullmatch(rb"[A-Za-z0-9_.-]{1,4096}", token) is None:
            raise OperatorHold("token_unavailable")
        framing = json.dumps([config, len(client), len(adapter)], separators=(",", ":")).encode()
        payload = token + b"\n" + framing + b"\n" + client + adapter
        directory = "/run/comelit-test-b-" + secrets.token_hex(8)
        pid = qga(["/bin/sh", "-eu", "-c", GUEST_RUN, "test-b", directory, LOADER],
                  payload, detached=True)
        ready = False
        deadline = time.monotonic() + config["ring"] + 230
        while time.monotonic() < deadline:
            result = json.loads(command(["qm", "guest", "exec-status", GUEST, str(pid)]))
            if result.get("exited"):
                return tagged(guest_output(result), "TEST_B_REPORT=")
            if not ready:
                output = qga(["/bin/sh", "-c", 'if [ -f "$1/ready" ]; then cat "$1/ready"; fi',
                              "test-b-ready", directory])
                if output:
                    row = tagged(output, "TEST_B_READY=")
                    print("TEST_B_READY=" + json.dumps(row, separators=(",", ":")), flush=True)
                    ready = True
            time.sleep(1)
        raise OperatorHold("guest_completion_unconfirmed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-live", action="store_true", required=True)
    parser.add_argument("--ring-window", type=int, default=45, metavar="SECONDS")
    parser.add_argument("--version", default="1.8.1b3", choices=["1.8.1b3"])
    parser.add_argument("--v4-sha", required=True)
    parser.add_argument("--media-sha", required=True)
    args = parser.parse_args()
    if not 5 <= args.ring_window <= 120:
        parser.error("--ring-window must be between 5 and 120 seconds")
    if any(re.fullmatch(r"[a-f0-9]{64}", digest) is None for digest in (args.v4_sha, args.media_sha)):
        parser.error("native SHA-256 pins must contain 64 lowercase hex digits")
    config = {"version": args.version, "ring": args.ring_window,
              "comelit-v4": args.v4_sha, "comelit-media": args.media_sha}
    try:
        report = run(config)
    except OperatorHold as exc:
        report = {"outcome": "HOLD", "reason": str(exc)}
    except (Exception, KeyboardInterrupt) as exc:
        report = {"outcome": "HOLD", "reason": type(exc).__name__}
    if "operations" not in report and report["outcome"] == "HOLD":
        report["operator_action"] = (
            "If readiness was announced, wait for the bounded guest run to end. "
            "Check the current call in Home Assistant and end it with the normal controls "
            "if still active. Confirm idle and reservation clear before another run."
        )
    print("TEST_B_REPORT=" + json.dumps(report, separators=(",", ":")), flush=True)
    return 0 if report["outcome"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
