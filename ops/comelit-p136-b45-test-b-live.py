#!/usr/bin/env python3
"""P136 b45 Test B live runner over the established ssh-ha transport.

The observer body is the exact pinned ops/comelit-p136-b45-test-b.py BODY_B
(blob 60dcd38911d5f4040b7bbe004d8d32e754abeb16) on the pinned prefix from
comelit_live_test_a.py (blob 44ba75b53a9c0bc6beb6251c41f36aebac615ef8) and the
pinned RUNTIME readback from comelit-p136-b45-install.py (blob
04263bf4f2b7c2c756ded403c93d11c54c10b5e1).  The only transport change is the
HA API base URL: the observer runs inside the Home Assistant container and
uses the add-on's ambient Supervisor token through the Supervisor Core API
proxy instead of a CT122 long-lived token.  It remains read-only: no media
OPEN, no protocol write, no restart, no retry, one owner-initiated Ring.

Use --selfcheck during preparation: it validates pinned identities, nested
syntax, runtime identity/idle and recorder schema without creating the
one-shot marker or inviting the physical Ring.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SSH_HA = str(Path.home() / "bin" / "ssh-ha")
STATE_DIR = Path.home() / ".hermes" / "p136-b45-live"
MARKERS = STATE_DIR / "markers"
RUNS = STATE_DIR / "runs"
LOCK = STATE_DIR / "runner.lock"

VERSION = "1.7.32b45"
TREE = "088918656d22647b743c8fcd2427153fde382453"
V4_SHA = "d1bc8b7684165a0164c7e16d90ff6dfd63bcd4d22ecff5ae904b5936f959d917"
MEDIA_SHA = "b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab"
REPO = "/home/hermes/repos/comelit-dev"
BOARD_STATE = Path("/home/hermes/.hermes/dev-v2/publication/dev-native-comelit/state.json")
BOARD_DB = Path("/home/hermes/.hermes/kanban-native-auto/kanban/boards/dev-native-comelit/kanban.db")
ESTOP = Path("/home/hermes/.hermes/ESTOP")

PIN_TEST_B = ("094fc02a8faa5ee86d6cf46c338e68fd7532a0af",
              "ops/comelit-p136-b45-test-b.py",
              "60dcd38911d5f4040b7bbe004d8d32e754abeb16")
PIN_INSTALL = ("b565796f9a00373604b7a4da60b308b0f1d69573",
               "ops/comelit-p136-b45-install.py",
               "04263bf4f2b7c2c756ded403c93d11c54c10b5e1")
PIN_TOOL = ("569aea7cdec211fffe8fa08693caf321208b47a0",
            "ops/comelit_live_test_a.py",
            "44ba75b53a9c0bc6beb6251c41f36aebac615ef8")

OVERRIDE = '\nBASE = "http://supervisor/core"\n'
LOADER = ("import sys,json;token=sys.stdin.readline().strip();"
          "cfg=json.loads(sys.stdin.readline());"
          "headers={'Authorization':'Bearer '+token};exec(sys.stdin.read())")

POST_BODY = r'''
import json, sqlite3
KINDS = ("comelit_ring", "comelit_snapshot_updated", "comelit_recording_complete", "comelit_door_operation")
with sqlite3.connect("file:/config/home-assistant_v2.db?mode=ro", uri=True, timeout=3) as db:
    rows = db.execute("""SELECT t.event_type, d.shared_data, e.time_fired_ts FROM events e
        JOIN event_types t ON t.event_type_id=e.event_type_id
        LEFT JOIN event_data d ON d.data_id=e.data_id
        WHERE e.time_fired_ts>=? AND t.event_type IN
        ('comelit_ring','comelit_snapshot_updated','comelit_recording_complete','comelit_door_operation')
        ORDER BY e.time_fired_ts, e.event_id LIMIT 4001""", (float(cfg["since"]),)).fetchall()
rings = {}
recordings = []
snaps = 0
snap_ids = set()
doors = 0
for kind, data, ts in rows:
    try:
        obj = json.loads(data or "{}")
    except Exception:
        obj = {}
    if kind == "comelit_ring":
        eid = str(obj.get("event_id"))
        e = rings.setdefault(eid, {"event_id": obj.get("event_id"), "door": obj.get("door"),
            "kind": obj.get("kind"), "direction": obj.get("direction"), "count": 0,
            "data_ts": obj.get("timestamp"), "first_ts": ts, "last_ts": ts})
        e["count"] += 1
        e["last_ts"] = max(e["last_ts"], ts)
    elif kind == "comelit_snapshot_updated":
        snaps += 1
        if isinstance(obj.get("event_id"), str):
            snap_ids.add(obj["event_id"])
    elif kind == "comelit_recording_complete":
        recordings.append({"event_id": obj.get("event_id"), "door": obj.get("door"),
            "state": obj.get("state"), "duration_target_seconds": obj.get("duration_target_seconds"),
            "duration_actual_seconds": obj.get("duration_actual_seconds"),
            "data_ts": obj.get("timestamp"), "time_fired_ts": ts})
    elif kind == "comelit_door_operation":
        doors += 1
print("POST_EVENTS_JSON=" + json.dumps({"rows": len(rows), "rings": list(rings.values()),
    "snapshot": snaps, "snapshot_event_ids": sorted(snap_ids)[:8], "recording": len(recordings),
    "recordings": recordings[-4:], "door": doors}))
'''


def log_poller(stop, out_path, start_ts):
    seen = set()
    last = datetime.fromtimestamp(start_ts - 2, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(out_path, "a", buffering=1) as f:
        while not stop.is_set():
            try:
                cmd = ("sudo -n docker logs --since " + last + " --timestamps homeassistant 2>&1 | "
                       "grep -a -E '\\[custom_components\\.comelit'")
                p = subprocess.run([SSH_HA, cmd], capture_output=True, text=True, timeout=30)
                for line in (p.stdout or "").splitlines():
                    if "HLS diagnostics" in line:
                        continue
                    if line not in seen:
                        seen.add(line)
                        f.write(line + "\n")
                last = datetime.fromtimestamp(max(start_ts - 2, time.time() - 3), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except Exception:
                pass
            stop.wait(2.0)


def fail(reason):
    raise RuntimeError(reason)


def load_pinned(ref, path, expected):
    url = "https://raw.githubusercontent.com/alexsudakov/comelit/" + ref + "/" + path
    with urllib.request.urlopen(url, timeout=30) as r:
        raw = r.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        fail("SOURCE_SIZE")
    if hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() != expected:
        fail("SOURCE_IDENTITY_" + path)
    ns = {"__name__": "operator_tool"}
    exec(compile(raw, path, "exec"), ns)
    return ns


def ssh_ha(cmd, data=None, timeout=60):
    p = subprocess.run([SSH_HA, cmd], input=data, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError("SSH_HA_FAILED_" + str(p.returncode))
    return p.stdout


def read_token():
    out = ssh_ha('sudo -n /command/with-contenv sh -c \'printf %s "$SUPERVISOR_TOKEN"\'', timeout=30)
    token = out.strip()
    if not (0 < len(token) <= 8192 and re.fullmatch(r"[A-Za-z0-9_.\-]+", token)):
        fail("SUPERVISOR_TOKEN_FORMAT")
    return token


def remote_exec(code, cfg, timeout=60):
    token = read_token()
    payload = token + "\n" + json.dumps(cfg, separators=(",", ":")) + "\n" + code
    cmd = 'sudo -n docker exec -i homeassistant python3 -I -B -c "' + LOADER + '"'
    p = subprocess.run([SSH_HA, cmd], input=payload, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        err = (p.stderr or "").strip().splitlines()
        fail("REMOTE_EXEC_" + (err[-1][:80] if err else str(p.returncode)))
    return p.stdout


def expected_tree():
    out = subprocess.run(["git", "-C", REPO, "ls-tree", "-r", TREE], capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        fail("EXPECTED_TREE_LOCAL")
    rows = {}
    for line in out.stdout.splitlines():
        meta, path = line.split("\t", 1)
        _, kind, sha = meta.split()
        if kind != "blob":
            fail("EXPECTED_TREE_KIND")
        rows[path] = [sha, 0o755 if path in ("native/comelit-v4", "native/comelit-media") else 0o644]
    if len(rows) != 74:
        fail("EXPECTED_TREE_COUNT")
    return rows


def conflict_gate():
    d = json.loads(BOARD_STATE.read_text())
    if not (d.get("board") == "dev-native-comelit" and d.get("state") == "OPEN"
            and d.get("pending") is None and d.get("hold") is None):
        fail("PUBLICATION_HOLD")
    if os.path.lexists(ESTOP):
        fail("ESTOP")
    con = sqlite3.connect("file:" + str(BOARD_DB) + "?mode=ro", uri=True, timeout=5)
    active = con.execute("SELECT count(*) FROM tasks WHERE status IN ('running','claimed','ready') "
                         "OR (claim_lock IS NOT NULL AND claim_lock!='')").fetchone()[0]
    open_runs = con.execute("SELECT count(*) FROM task_runs WHERE ended_at IS NULL").fetchone()[0]
    con.close()
    if active or open_runs:
        fail("HERMES_BOARD")
    print("CONFLICT_GATE=PASS", flush=True)


def build(install_ns, tool_ns):
    prefix, sep, _ = tool_ns["BODY"].partition("async def sign_path(session):")
    if not sep:
        fail("TOOL_BODY")
    test_b_ns = load_pinned(*PIN_TEST_B)
    body_b = test_b_ns["BODY_B"]
    if "async def observe():" not in body_b or "RECORDER_READY" in body_b:
        fail("TEST_B_BODY_SHAPE")
    observer = prefix + OVERRIDE + body_b
    compile(observer, "<test-b-observer>", "exec")
    runtime_ns = dict(tool_ns)
    runtime_ns["BODY"] = prefix + OVERRIDE + install_ns["RUNTIME"]
    compile(runtime_ns["BODY"], "<runtime-readback>", "exec")
    dry = (prefix + OVERRIDE + body_b.split("async def observe():", 1)[0]
           + "\nprint('RECORDER_READY' if not events() else 'EVENTS_ALREADY_PRESENT')\n")
    compile(dry, "<test-b-recorder-schema>", "exec")
    compile(LOADER, "<loader>", "exec")
    return prefix, body_b, observer, runtime_ns, dry


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selfcheck", action="store_true")
    args = ap.parse_args()

    install_ns = load_pinned(*PIN_INSTALL)
    tool_ns = load_pinned(*PIN_TOOL)
    prefix, body_b, observer, runtime_ns, dry = build(install_ns, tool_ns)
    print("PINNED_TEST_B_BLOB=MATCH PINNED_INSTALL_BLOB=MATCH PINNED_TOOL_BLOB=MATCH", flush=True)

    expected = expected_tree()
    cfg_runtime = {"mode": "post", "version": VERSION, "files": expected,
                   "v4": V4_SHA, "media": MEDIA_SHA}
    result = remote_exec(runtime_ns["BODY"], cfg_runtime, timeout=45).splitlines()
    epochs = [v[6:] for v in result if re.fullmatch(r"EPOCH=[0-9a-f]{64}", v)]
    if "RESULT=PASS" not in result or len(epochs) != 1:
        raise RuntimeError("PRE_RUNTIME_HOLD")
    epoch = epochs[0]
    print("B45_READ_ONLY_PREFLIGHT=PASS EPOCH=" + epoch, flush=True)

    now_out = remote_exec("import time\nprint('NOW=%.6f' % time.time())\n", {}, timeout=25).splitlines()
    now_line = [x for x in now_out if x.startswith("NOW=")]
    if len(now_line) != 1:
        fail("REMOTE_TIME")
    since = float(now_line[0].split("=", 1)[1])
    cfg = {"since": since, "epoch": epoch}
    dry_out = remote_exec(dry, cfg, timeout=30).strip()
    if dry_out != "RECORDER_READY":
        fail("RECORDER_PREFLIGHT")

    if args.selfcheck:
        print("SELFCHECK=PASS OBSERVER_SYNTAX=PASS RECORDER_SCHEMA=PASS MARKER_ABSENT=YES ARMED=NO")
        print("HA_MUTATION=NO MEDIA_OPEN_REQUESTS=0 RING_ACTIONS=0 DOOR_GATE_ACTIONS=0")
        return 0

    conflict_gate()
    MARKERS.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = MARKERS / "test-b-armed"
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") + "\n" + str(since) + "\n")
        f.flush()
        os.fsync(f.fileno())
    outdir = RUNS / datetime.now(timezone.utc).strftime("test-b-%Y%m%dT%H%M%SZ")
    outdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    stop = threading.Event()
    poller = threading.Thread(target=log_poller, args=(stop, str(outdir / "logs.txt"), since), daemon=True)
    poller.start()
    print("B45_READ_ONLY_PREFLIGHT=PASS", flush=True)
    print("TEST_B_ARMED=YES PRESS_ENTRANCE_RING_ONCE_NOW", flush=True)
    print("OUTDIR=" + str(outdir), flush=True)
    try:
        out = remote_exec(observer, cfg, timeout=260)
        (outdir / "observer.txt").write_text(out)
        print(out, flush=True)
        post = remote_exec(POST_BODY, {"since": since}, timeout=30)
        (outdir / "post_events.txt").write_text(post)
        print(post, flush=True)
    finally:
        stop.set()
        poller.join(timeout=10)
    if "RESULT=PASS" not in out.splitlines():
        raise RuntimeError("OBSERVER_HOLD")
    print("TEST_B_BACKEND=PASS OWNER_TELEGRAM_OBSERVATION_REQUIRED", flush=True)
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    try:
        with LOCK.parent.mkdir(mode=0o700, parents=True, exist_ok=True) or open(LOCK, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code = main()
    except BlockingIOError:
        print("TEST_B=HOLD")
        print("REASON=RUNNER_LOCKED")
        code = 1
    except Exception as exc:
        print("TEST_B=HOLD")
        print("REASON=" + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__))
        code = 1
    finally:
        print("MEDIA_OPEN_REQUESTS=0 SCRIPT_RING_ACTIONS=0 DOOR_GATE_ACTIONS=0 HA_MUTATION=NO P137=NOT_STARTED")
    sys.exit(code)
