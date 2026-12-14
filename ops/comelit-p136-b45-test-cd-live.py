#!/usr/bin/env python3
"""P136 b45 unified Test C / D1 / D2b read-only observer.

One bounded invocation captures a single physical sequence:
  C   owner opens Entrance preview in Telegram Mini App, then presses the
      physical Ring once while the preview stays open.
  D1  owner joins the attached viewer once (initial), closes the viewer
      normally, then joins the attached viewer once more (repeated).
  D2b while the call is active and the attached viewer is current, owner
      presses the built-in Mini App Close ("Закрыть") button once.

The observer only reads: HA states through the Supervisor Core API proxy
(using the SSH add-on's ambient token passed on stdin), the Recorder DB
read-only, the reservation path stat, helper /proc entries, and Docker logs
through the SSH add-on (read-only `docker logs`).  It never writes to HA,
never opens media, never sends protocol frames, never removes markers or
reservations and never retries a physical action.

Artifacts per run: state.jsonl (one JSON tick per sample), logs.txt (filtered
comelit log lines, docker UTC timestamps), media_check.json, meta.json,
status.log.  No tokens, camera URLs or raw media leave the host.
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

VERSION = "1.7.32b45"
TREE = "088918656d22647b743c8fcd2427153fde382453"
V4_SHA = "d1bc8b7684165a0164c7e16d90ff6dfd63bcd4d22ecff5ae904b5936f959d917"
MEDIA_SHA = "b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab"
REPO = "/home/hermes/repos/comelit-dev"
BOARD_STATE = Path("/home/hermes/.hermes/dev-v2/publication/dev-native-comelit/state.json")
BOARD_DB = Path("/home/hermes/.hermes/kanban-native-auto/kanban/boards/dev-native-comelit/kanban.db")
ESTOP = Path("/home/hermes/.hermes/ESTOP")

PINNED = [
    ("094fc02a8faa5ee86d6cf46c338e68fd7532a0af", "ops/comelit-p136-b45-test-b.py",
     "60dcd38911d5f4040b7bbe004d8d32e754abeb16"),
    ("0543fa1a113a39b95c5d4a31d1f5915c6998032e", "ops/comelit-p136-b45-preflight-b.py",
     "778389370eb238be3795c1d31334bff5118cba0b"),
    ("f1f4579303c13f58edbfbb6e44e91274638144da", "ops/comelit-p136-b45-test-d2a.py",
     "d500801f5600e319045ab7c95db339d6f60fecde"),
    ("b565796f9a00373604b7a4da60b308b0f1d69573", "ops/comelit-p136-b45-install.py",
     "04263bf4f2b7c2c756ded403c93d11c54c10b5e1"),
    ("569aea7cdec211fffe8fa08693caf321208b47a0", "ops/comelit_live_test_a.py",
     "44ba75b53a9c0bc6beb6251c41f36aebac615ef8"),
]

LOADER = ("import sys,json;token=sys.stdin.readline().strip();"
          "cfg=json.loads(sys.stdin.readline());"
          "headers={'Authorization':'Bearer '+token};exec(sys.stdin.read())")

BODY_CD = r'''
import hashlib, json, os, re, sqlite3, stat, time
from datetime import datetime, timezone
from pathlib import Path
import aiohttp, asyncio

BASE = "http://supervisor/core"
ROOT = Path("/config/custom_components/comelit")
MARKER = Path("/config/.storage/comelit.media-reservation")
CAM = "camera.comelit_entrance"
CALL = "sensor.comelit_call_state"
LISTENER = "sensor.comelit_listener_status"
SWITCH = "switch.comelit_entrance_camera"
KINDS = ("comelit_ring", "comelit_snapshot_updated", "comelit_recording_complete", "comelit_door_operation")

def emit(obj):
    print(json.dumps(obj, separators=(",", ":"), default=str), flush=True)

def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()

def procs():
    btime = int([l for l in open("/proc/stat") if l.startswith("btime")][0].split()[1])
    hz = os.sysconf("SC_CLK_TCK")
    v4, media = [], []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            comm = open("/proc/" + name + "/comm").read().strip()
            if comm not in ("comelit-v4", "comelit-media"):
                continue
            exe = os.readlink("/proc/" + name + "/exe")
            ticks = open("/proc/" + name + "/stat").read().rsplit(")", 1)[1].split()[19]
            rec = {"pid": int(name), "ticks": str(ticks), "exe": exe,
                   "start_epoch": btime + int(ticks) // hz}
            (v4 if comm == "comelit-v4" else media).append(rec)
        except (FileNotFoundError, ProcessLookupError, PermissionError, IndexError):
            continue
    return v4, media

async def get_json(session, entity):
    async with session.get(BASE + "/api/states/" + entity, headers=headers,
                           allow_redirects=False) as r:
        if r.status != 200:
            raise RuntimeError("HA_HTTP_" + str(r.status))
        obj = await r.json()
        if obj.get("entity_id") != entity:
            raise RuntimeError("ENTITY_IDENTITY")
        return obj

def pick(d, keys):
    return {k: d.get(k) for k in keys}

def events_since(since):
    with sqlite3.connect("file:/config/home-assistant_v2.db?mode=ro", uri=True, timeout=3) as db:
        rows = db.execute("""SELECT t.event_type, d.shared_data, e.time_fired_ts FROM events e
            JOIN event_types t ON t.event_type_id=e.event_type_id
            LEFT JOIN event_data d ON d.data_id=e.data_id
            WHERE e.time_fired_ts>=? AND t.event_type IN
            ('comelit_ring','comelit_snapshot_updated','comelit_recording_complete','comelit_door_operation')
            ORDER BY e.time_fired_ts, e.event_id LIMIT 4001""", (since,)).fetchall()
    rings = {}
    recordings = []
    snaps = 0
    snap_events = set()
    doors = 0
    for kind, data, ts in rows:
        try:
            obj = json.loads(data or "{}")
        except Exception:
            obj = {}
        if kind == "comelit_ring":
            eid = obj.get("event_id")
            entry = rings.setdefault(str(eid), {
                "event_id": eid, "door": obj.get("door"), "kind": obj.get("kind"),
                "direction": obj.get("direction"), "count": 0,
                "first_ts": ts, "last_ts": ts, "data_ts": obj.get("timestamp"),
            })
            entry["count"] += 1
            entry["last_ts"] = max(entry["last_ts"], ts)
        elif kind == "comelit_snapshot_updated":
            snaps += 1
            eid = obj.get("event_id")
            if isinstance(eid, str):
                snap_events.add(eid)
        elif kind == "comelit_recording_complete":
            recordings.append({
                "event_id": obj.get("event_id"), "door": obj.get("door"),
                "state": obj.get("state"), "duration_target_seconds": obj.get("duration_target_seconds"),
                "duration_actual_seconds": obj.get("duration_actual_seconds"),
                "data_ts": obj.get("timestamp"), "time_fired_ts": ts,
            })
        elif kind == "comelit_door_operation":
            doors += 1
    return {
        "window_rows": len(rows),
        "ring": sum(v["count"] for v in rings.values()),
        "rings": list(rings.values()),
        "snapshot": snaps,
        "snapshot_event_ids": sorted(snap_events)[:6],
        "recording": len(recordings),
        "recordings": recordings[-6:],
        "door": doors,
    }

def reservation_state():
    try:
        s = os.lstat(MARKER)
        return {"exists": True, "size": s.st_size, "mtime": s.st_mtime, "ino": s.st_ino}
    except FileNotFoundError:
        return {"exists": False}
    except Exception as exc:
        return {"exists": True, "error": type(exc).__name__}

async def sample(session, since):
    l = (await get_json(session, LISTENER))
    c = await get_json(session, CALL)
    cam = await get_json(session, CAM)
    sw = await get_json(session, SWITCH)
    la, ca, ma, sa = (x.get("attributes", {}) for x in (l, c, cam, sw))
    v4, media = procs()
    rc = la.get("reconnect_count")
    epoch = None
    if len(v4) == 1 and type(rc) is int:
        epoch = hashlib.sha256(json.dumps(
            [[str(v4[0]["pid"]), "comelit-v4", v4[0]["exe"], str(v4[0]["ticks"])], rc]).encode()).hexdigest()
    md = la.get("media_diagnostics") or {}
    return {
        "k": "state", "t": iso(time.time()), "epoch": epoch,
        "v4_procs": len(v4), "media_procs": len(media),
        "helper_pid": v4[0]["pid"] if len(v4) == 1 else None,
        "listener": pick(la, ["listener_ready", "runtime_running", "supervisor_running",
            "media_paused", "reconnect_count", "last_ready", "last_error",
            "attached_stop_recovery_required", "last_native_exit_code",
            "native_exit_classification", "consecutive_failures"]),
        "call": {"state": c.get("state"), **pick(ca, ["event_id", "panel", "media_attached",
            "conversation_active", "last_error", "started_at"])},
        "camera": {"state": cam.get("state"), **pick(ma, ["media_active", "media_phase",
            "attached_media_active", "video_forwarding", "media_recovery_admitted",
            "attached_video_shim_running", "video_recovery_shim_running",
            "attached_video_input_packets", "attached_video_output_packets",
            "attached_video_last_rtp_at", "attached_video_first_rtp_at",
            "attached_video_last_error", "video_packet_count", "native_transport",
            "hard_limit_seconds", "remaining_seconds", "listener_paused"]),
            "viewer_owner_present": ma.get("camera_view_owner") is not None},
        "switch": {"state": sw.get("state"), **pick(sa, ["phase", "last_error", "started_at",
            "expires_at", "remaining_seconds", "listener_paused"])},
        "reservation": reservation_state(),
        "media_diagnostics": pick(md, ["call_generation", "media_channel", "channel_source",
            "call_adoption_started", "capabilities_seen", "capabilities_call_match",
            "stop_sent", "stop_channel", "channel_closed", "cleanup_complete",
            "rtp_packet_count", "rtp_received", "rx_stalled", "h264_detected",
            "video_width", "video_height", "last_video_rtp_monotonic_ms"]),
        "events": events_since(since),
    }

def base_ok(s):
    l, c, cam, sw = s["listener"], s["call"], s["camera"], s["switch"]
    return (
        s["epoch"] is not None and s["v4_procs"] == 1 and s["media_procs"] == 0
        and l.get("listener_ready") is True and l.get("runtime_running") is True
        and l.get("supervisor_running") is True and l.get("media_paused") is False
        and l.get("last_error") is None and l.get("attached_stop_recovery_required") is False
        and c.get("state") == "idle" and c.get("media_attached") is False
        and c.get("conversation_active") is False and c.get("last_error") is None
        and cam.get("media_phase") == "inactive" and cam.get("media_active") is False
        and cam.get("attached_media_active") is False and cam.get("video_forwarding") is False
        and cam.get("media_recovery_admitted") in (False, None)
        and cam.get("viewer_owner_present") is False
        and sw.get("phase") == "inactive" and sw.get("last_error") is None
        and not s["reservation"].get("exists")
        and s["events"]["ring"] == 0 and s["events"]["door"] == 0
        and s["events"]["recording"] == 0 and s["events"]["snapshot"] == 0
    )

BASELINE_CHECKS = ["epoch", "helpers", "listener", "call", "camera", "switch", "reservation", "events"]

def base_reason(s):
    l, c, cam, sw = s["listener"], s["call"], s["camera"], s["switch"]
    if s["epoch"] is None or s["v4_procs"] != 1 or s["media_procs"] != 0:
        return "HELPERS"
    if not (l.get("listener_ready") is True and l.get("runtime_running") is True
            and l.get("supervisor_running") is True and l.get("media_paused") is False
            and l.get("last_error") is None and l.get("attached_stop_recovery_required") is False):
        return "LISTENER"
    if c.get("state") != "idle" or c.get("media_attached") is not False or c.get("conversation_active") is not False:
        return "CALL"
    if c.get("last_error") is not None:
        return "CALL_LAST_ERROR"
    if (cam.get("media_phase") != "inactive" or cam.get("media_active") is not False
            or cam.get("attached_media_active") is not False or cam.get("video_forwarding") is not False
            or cam.get("media_recovery_admitted") not in (False, None)
            or cam.get("viewer_owner_present") is not False):
        return "CAMERA"
    if sw.get("phase") != "inactive" or sw.get("last_error") is not None:
        return "SWITCH"
    if s["reservation"].get("exists"):
        return "RESERVATION"
    ev = s["events"]
    if ev["ring"] or ev["door"] or ev["recording"] or ev["snapshot"]:
        return "BASELINE_EVENTS"
    return None

async def observe():
    duration = float(cfg["duration"])
    start_wall = float(cfg["since"])
    start = time.monotonic()
    deadline = start + duration
    ticks = 0
    ring_seen = False
    idle_streak = 0
    errors = 0
    epochs = set()
    end_reason = "BOUND"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5), trust_env=False) as session:
        first = None
        while time.monotonic() < start + 1.5 and first is None:
            try:
                first = await sample(session, start_wall)
            except Exception as exc:
                errors += 1
                await asyncio.sleep(0.4)
        if first is None:
            print("OBSERVER_HOLD=SAMPLE_FAILED", flush=True)
            return
        reason = base_reason(first)
        if reason is not None:
            emit(first)
            print("OBSERVER_HOLD=NOT_IDLE_" + reason, flush=True)
            return
        print("OBSERVER_READY", flush=True)
        emit(first)
        ticks = 1
        epochs.add(first["epoch"])
        last_tick = time.monotonic()
        while True:
            if time.monotonic() >= deadline:
                end_reason = "BOUND"
                break
            try:
                s = await sample(session, start_wall)
                errors = 0
            except Exception as exc:
                errors += 1
                await asyncio.sleep(0.5)
                if errors >= 20:
                    end_reason = "SAMPLE_ERRORS"
                    break
                continue
            s["mono"] = round(time.monotonic() - start, 3)
            emit(s)
            ticks += 1
            if s["epoch"]:
                epochs.add(s["epoch"])
            if s["events"]["ring"] > 0:
                ring_seen = True
            if (ring_seen and s["call"].get("state") == "idle"
                    and s["call"].get("media_attached") is False
                    and s["camera"].get("attached_media_active") is False
                    and s["camera"].get("media_active") is False
                    and not s["reservation"].get("exists")):
                idle_streak += 1
                if idle_streak >= 5:
                    end_reason = "IDLE_AFTER_RING"
                    break
            else:
                idle_streak = 0
            await asyncio.sleep(0.7)
        emit({"k": "final", "t": iso(time.time()), "end_reason": end_reason,
              "ticks": ticks, "epochs": sorted(epochs), "ring_seen": ring_seen,
              "sample_errors_last": errors, "elapsed": round(time.monotonic() - start, 2)})
        print("OBSERVER_END=" + end_reason, flush=True)

try:
    asyncio.run(asyncio.wait_for(observe(), timeout=float(cfg["duration"]) + 25))
except Exception as exc:
    print("OBSERVER_HOLD=EXCEPTION_" + type(exc).__name__, flush=True)
'''

MEDIA_CHECK = r'''
import hashlib, json, os, re, stat, sys
from pathlib import Path
event = cfg["event_id"]
if not isinstance(event, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", event) is None:
    print("MEDIA_CHECK_JSON=" + json.dumps({"error": "EVENT_ID"}))
    raise SystemExit(0)
root = Path("/media/comelit/rings")
folder = root / event
mp4 = folder / "recording.mp4"
jpg = folder / "latest.jpg"
out = {"event": event}
try:
    if any(x.is_symlink() for x in (root, folder, mp4, jpg)):
        out["error"] = "SYMLINK"
    out["mp4_exists"] = mp4.is_file()
    out["mp4_size"] = mp4.stat().st_size if mp4.is_file() else 0
    out["jpg_exists"] = jpg.is_file()
    out["jpg_size"] = jpg.stat().st_size if jpg.is_file() else 0
    if out["jpg_exists"]:
        b = jpg.read_bytes()
        out["jpeg_magic"] = (b[:2] == b"\xff\xd8" and b[-2:] == b"\xff\xd9")
    if out["mp4_exists"] and not out.get("error"):
        import av
        with av.open(str(mp4), format="mp4") as container:
            streams = container.streams.video
            out["video_streams"] = len(streams)
            if streams:
                st = streams[0]
                out["codec"] = st.codec_context.name
                out["width"] = st.codec_context.width
                out["height"] = st.codec_context.height
                count = 0
                for frame in container.decode(st):
                    count += 1
                    if count > 20000:
                        out["error"] = "DECODE_LIMIT"
                        break
                out["decoded_frames"] = count
            out["duration_s"] = round(container.duration / 1e6, 3) if container.duration else 0
except Exception as exc:
    out["error"] = type(exc).__name__
print("MEDIA_CHECK_JSON=" + json.dumps(out))
'''


def fail(reason):
    raise RuntimeError(reason)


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


REMOTE_CMD = 'sudo -n docker exec -i homeassistant python3 -I -B -c "' + LOADER + '"'


def remote_exec(code, cfg, timeout=60):
    token = read_token()
    payload = token + "\n" + json.dumps(cfg, separators=(",", ":")) + "\n" + code
    p = subprocess.run([SSH_HA, REMOTE_CMD], input=payload, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        err = (p.stderr or "").strip().splitlines()
        fail("REMOTE_EXEC_" + (err[-1][:80] if err else str(p.returncode)))
    return p.stdout


def pinned_integrity():
    results = []
    urls = []
    for ref, path, expected in PINNED:
        urls.append("https://raw.githubusercontent.com/alexsudakov/comelit/" + ref + "/" + path)
    for (ref, path, expected), url in zip(PINNED, urls):
        with urllib.request.urlopen(url, timeout=30) as r:
            raw = r.read(1024 * 1024 + 1)
        ok = (len(raw) <= 1024 * 1024
              and hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == expected)
        if not ok:
            fail("PINNED_BLOB_" + path)
        results.append(path.split("/")[-1] + ":MATCH")
    print("PINNED_BLOBS=" + ",".join(results), flush=True)


def local_checks():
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


def run_observer(outdir, duration, selfcheck=False):
    outdir.mkdir(parents=True, exist_ok=True)
    state_path = outdir / "state.jsonl"
    status_path = outdir / "status.log"
    logs_path = outdir / "logs.txt"
    start_ts = time.time()
    cfg = {"duration": duration, "since": start_ts}
    token = read_token()
    payload = token + "\n" + json.dumps(cfg, separators=(",", ":")) + "\n" + BODY_CD

    stop = threading.Event()
    poller = threading.Thread(target=log_poller, args=(stop, logs_path, start_ts), daemon=True)
    poller.start()

    proc = subprocess.Popen([SSH_HA, REMOTE_CMD], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
    proc.stdin.write(payload)
    proc.stdin.close()

    result = {"ready": False, "end": None, "hold": None, "ticks": 0, "lines": 0}
    with open(state_path, "w", buffering=1) as sf, open(status_path, "a", buffering=1) as stf:
        def emit_status(line):
            stf.write(line + "\n")
            print(line, flush=True)
        deadline = time.time() + duration + 40
        for line in proc.stdout:
            line = line.rstrip("\n")
            if not line:
                continue
            if line.startswith("{"):
                sf.write(line + "\n")
                result["lines"] += 1
                if '"k":"state"' in line:
                    result["ticks"] += 1
                if '"k":"final"' in line:
                    try:
                        result["end"] = json.loads(line).get("end_reason")
                    except Exception:
                        pass
            elif line == "OBSERVER_READY":
                result["ready"] = True
                emit_status("OBSERVER_READY")
            elif line.startswith("OBSERVER_HOLD="):
                result["hold"] = line.split("=", 1)[1]
                emit_status(line)
            elif line.startswith("OBSERVER_END="):
                result["end"] = line.split("=", 1)[1]
                emit_status(line)
            else:
                stf.write(line + "\n")
            if time.time() > deadline:
                proc.kill()
                break
        try:
            proc.wait(timeout=15)
        except Exception:
            proc.kill()
    stop.set()
    poller.join(timeout=10)

    # Retained media validation for the observed call event (read-only).
    ring_ids = []
    try:
        for line in open(state_path):
            o = json.loads(line)
            if o.get("k") == "state":
                for r in o.get("events", {}).get("rings", []):
                    if r.get("event_id") and r["event_id"] not in ring_ids:
                        ring_ids.append(r["event_id"])
    except Exception:
        pass
    if ring_ids and not selfcheck:
        out = remote_exec(MEDIA_CHECK, {"event_id": ring_ids[0]}, timeout=60)
        med = [x for x in out.splitlines() if x.startswith("MEDIA_CHECK_JSON=")]
        if med:
            (outdir / "media_check.json").write_text(med[0].split("=", 1)[1] + "\n")
    meta = {
        "start_utc": datetime.fromtimestamp(start_ts, timezone.utc).isoformat(),
        "duration_requested": duration, "selfcheck": selfcheck,
        "observer_ready": result["ready"], "end_reason": result["end"], "hold": result["hold"],
        "ticks": result["ticks"], "lines": result["lines"],
        "ring_event_ids": ring_ids,
        "sha256": {},
    }
    for name in ("state.jsonl", "logs.txt", "status.log", "media_check.json"):
        p = outdir / name
        if p.is_file():
            meta["sha256"][name] = hashlib.sha256(p.read_bytes()).hexdigest()
    meta["sha256"]["observer_module"] = hashlib.sha256(BODY_CD.encode()).hexdigest()
    (outdir / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    return result, meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--duration", type=int, default=540)
    ap.add_argument("--selfcheck", action="store_true")
    ap.add_argument("--outdir", default=None)
    args = ap.parse_args()

    compile(BODY_CD, "<p136-cd-observer>", "exec")
    compile(MEDIA_CHECK, "<p136-media-check>", "exec")
    compile(LOADER, "<loader>", "exec")
    print("OBSERVER_SYNTAX=PASS", flush=True)
    pinned_integrity()
    local_checks()

    if args.selfcheck:
        outdir = Path(args.outdir) if args.outdir else (STATE_DIR / "selfcheck-cd")
        res, meta = run_observer(outdir, 2, selfcheck=True)
        ok = res["ready"] and res["hold"] is None and meta["ticks"] >= 1
        print("SELFCHECK=%s OBSERVER_READY=%s TICKS=%d END=%s HOLD=%s"
              % ("PASS" if ok else "HOLD", res["ready"], meta["ticks"], res["end"], res["hold"]))
        print("OUTDIR=" + str(outdir))
        print("HA_MUTATION=NO MEDIA_OPEN_REQUESTS=0 RING_ACTIONS=0 DOOR_GATE_ACTIONS=0")
        return 0 if ok else 1

    MARKERS.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = MARKERS / "cd-armed"
    if os.path.lexists(marker):
        fail("CD_ALREADY_ARMED")
    outdir = Path(args.outdir) if args.outdir else (RUNS / datetime.now(timezone.utc).strftime("cd-%Y%m%dT%H%M%SZ"))
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") + "\n")
        f.flush()
        os.fsync(f.fileno())
    print("CD_OBSERVER_ARMED=YES OUTDIR=" + str(outdir), flush=True)
    res, meta = run_observer(outdir, args.duration)
    print("CD_OBSERVER_RESULT=" + json.dumps(res, sort_keys=True))
    if not res["ready"]:
        print("CD_OBSERVER=HOLD")
        print("REASON=" + (res["hold"] or "NOT_READY"))
        return 1
    print("CD_OBSERVER=PASS")
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    try:
        with (STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True) or open(STATE_DIR / "runner.lock", "a")) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code = main()
    except BlockingIOError:
        print("CD_OBSERVER=HOLD")
        print("REASON=RUNNER_LOCKED")
        code = 1
    except Exception as exc:
        print("CD_OBSERVER=HOLD")
        print("REASON=" + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__))
        code = 1
    finally:
        print("MEDIA_OPEN_REQUESTS=0 SCRIPT_RING_ACTIONS=0 DOOR_GATE_ACTIONS=0 HA_MUTATION=NO P137=NOT_STARTED")
    sys.exit(code)
