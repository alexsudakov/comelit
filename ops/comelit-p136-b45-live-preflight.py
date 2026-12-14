#!/usr/bin/env python3
"""P136 b45 fresh read-only preflight/postflight over the established ssh-ha transport.

Runs on the Hermes node (uid hermes).  It never writes to HA, never opens media,
never sends protocol frames and never removes markers or reservations.  All HA
reads go through the SSH add-on -> `docker exec -i homeassistant python3` using
the add-on's ambient Supervisor token against the Supervisor Core API proxy.
The token is passed on stdin to the container and is never printed.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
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
GATEWAY_STATE = Path("/home/hermes/.hermes/gateway_state.json")
ROTATION_SECONDS = 3300
MIN_ROTATION_MARGIN = 600

LOADER = ("import sys,json;token=sys.stdin.readline().strip();"
          "cfg=json.loads(sys.stdin.readline());"
          "headers={'Authorization':'Bearer '+token};exec(sys.stdin.read())")


def fail(reason):
    raise RuntimeError(reason)


def ssh_ha(cmd, data=None, timeout=60):
    p = subprocess.run([SSH_HA, cmd], input=data, capture_output=True,
                       text=True, timeout=timeout)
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
    p = subprocess.run([SSH_HA, cmd], input=payload, capture_output=True,
                       text=True, timeout=timeout)
    if p.returncode != 0:
        err = (p.stderr or "").strip().splitlines()
        fail("REMOTE_EXEC_" + (err[-1][:60] if err else str(p.returncode)))
    return p.stdout


def expected_tree():
    out = subprocess.run(["git", "-C", REPO, "ls-tree", "-r", TREE],
                         capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        fail("EXPECTED_TREE_LOCAL")
    rows = {}
    for line in out.stdout.splitlines():
        meta, path = line.split("\t", 1)
        mode, kind, sha = meta.split()
        if kind != "blob":
            fail("EXPECTED_TREE_KIND")
        rows[path] = [sha, 0o755 if path in ("native/comelit-v4", "native/comelit-media") else 0o644]
    if len(rows) != 74:
        fail("EXPECTED_TREE_COUNT")
    return rows


def local_checks():
    res = {}
    try:
        d = json.loads(BOARD_STATE.read_text())
        res["publication"] = {
            "state": d.get("state"), "pending": d.get("pending"), "hold": d.get("hold"),
            "board": d.get("board"),
        }
        res["publication_ok"] = (d.get("board") == "dev-native-comelit" and d.get("state") == "OPEN"
                                 and d.get("pending") is None and d.get("hold") is None)
    except Exception as exc:
        res["publication_ok"] = False
        res["publication_error"] = type(exc).__name__
    try:
        con = sqlite3.connect("file:" + str(BOARD_DB) + "?mode=ro", uri=True, timeout=5)
        active = con.execute("SELECT count(*) FROM tasks WHERE status IN ('running','claimed','ready') "
                             "OR (claim_lock IS NOT NULL AND claim_lock!='')").fetchone()[0]
        open_runs = con.execute("SELECT count(*) FROM task_runs WHERE ended_at IS NULL").fetchone()[0]
        con.close()
        res["active_tasks"] = active
        res["open_runs"] = open_runs
        res["board_ok"] = (active == 0 and open_runs == 0)
    except Exception as exc:
        res["board_ok"] = False
        res["board_error"] = type(exc).__name__
    res["estop"] = os.path.lexists(ESTOP)
    res["markers"] = {
        "test_b": os.path.lexists(MARKERS / "test-b-armed"),
        "cd": os.path.lexists(MARKERS / "cd-armed"),
    }
    try:
        g = json.loads(GATEWAY_STATE.read_text())
        res["telegram"] = (g.get("platforms", {}).get("telegram", {}).get("state"))
    except Exception:
        res["telegram"] = "UNKNOWN"
    try:
        p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                            "comelit-ct120",
                            "pgrep -x comelit-v4 -c; pgrep -x comelit-media -c; true"],
                           capture_output=True, text=True, timeout=15)
        counts = [x for x in p.stdout.split() if x.isdigit()]
        res["ct120_helpers"] = sum(int(x) for x in counts[:2]) if len(counts) >= 2 else "UNKNOWN"
    except Exception:
        res["ct120_helpers"] = "UNKNOWN"
    try:
        p = subprocess.run(["pgrep", "-x", "comelit-v4", "-c"], capture_output=True, text=True, timeout=5)
        res["local_helpers"] = int(p.stdout.strip() or "0")
    except Exception:
        res["local_helpers"] = "UNKNOWN"
    return res


PRE_BODY = r'''
import hashlib, json, os, re, sqlite3, stat, time
from datetime import datetime, timezone
from pathlib import Path
import aiohttp, asyncio

BASE = "http://supervisor/core"
ROOT = Path("/config/custom_components/comelit")
MARKER = Path("/config/.storage/comelit.media-reservation")
KINDS = ("comelit_ring", "comelit_snapshot_updated", "comelit_recording_complete", "comelit_door_operation")

def pick(d, keys):
    return {k: d.get(k) for k in keys}

def proc_info():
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
            raw = open("/proc/" + name + "/stat").read().rsplit(")", 1)[1].split()
            ticks = raw[19]
            rec = {"pid": int(name), "comm": comm, "exe": exe, "ticks": ticks,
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

def count_since(db, kind, since, until=None):
    if until is None:
        return db.execute("""SELECT count(*) FROM events e JOIN event_types t
            ON t.event_type_id=e.event_type_id WHERE t.event_type=? AND e.time_fired_ts>=?""",
            (kind, since)).fetchone()[0]
    return db.execute("""SELECT count(*) FROM events e JOIN event_types t
        ON t.event_type_id=e.event_type_id WHERE t.event_type=? AND e.time_fired_ts>=? AND e.time_fired_ts<?""",
        (kind, since, until)).fetchone()[0]

async def collect():
    out = {}
    out["version"] = json.loads((ROOT / "manifest.json").read_text())["version"]
    found = {}
    bad_symlink = False
    bad_mode = False
    for p in ROOT.rglob("*"):
        rel = p.relative_to(ROOT)
        if p.is_symlink():
            bad_symlink = True
            continue
        if p.is_dir():
            continue
        if "__pycache__" in rel.parts and p.suffix == ".pyc":
            continue
        s = p.stat()
        if not stat.S_ISREG(s.st_mode):
            bad_mode = True
            continue
        b = p.read_bytes()
        found[rel.as_posix()] = [hashlib.sha1(b"blob " + str(len(b)).encode() + b"\0" + b).hexdigest(),
                                 stat.S_IMODE(s.st_mode)]
    out["files_count"] = len(found)
    out["tree_match"] = (found == cfg["expected"] and not bad_symlink and not bad_mode)
    out["symlink"] = bad_symlink
    out["bad_mode"] = bad_mode
    out["v4_file_sha"] = hashlib.sha256((ROOT / "native/comelit-v4").read_bytes()).hexdigest()
    out["media_file_sha"] = hashlib.sha256((ROOT / "native/comelit-media").read_bytes()).hexdigest()
    v4, media = proc_info()
    out["v4_procs"] = v4
    out["media_procs"] = media
    helper_sha = None
    helper_ff = None
    if len(v4) == 1:
        try:
            helper_sha = hashlib.sha256(Path("/proc/%d/exe" % v4[0]["pid"]).read_bytes()).hexdigest()
        except Exception as exc:
            helper_ff = type(exc).__name__
    out["helper_exe_sha"] = helper_sha
    out["helper_exe_error"] = helper_ff
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6),
                                     trust_env=False) as session:
        l = (await get_json(session, "sensor.comelit_listener_status"))
        c = await get_json(session, "sensor.comelit_call_state")
        cam = await get_json(session, "camera.comelit_entrance")
        sw = await get_json(session, "switch.comelit_entrance_camera")
        la = l.get("attributes", {})
        ca = c.get("attributes", {})
        ma = cam.get("attributes", {})
        sa = sw.get("attributes", {})
        out["listener"] = dict(pick(la, ["listener_ready", "runtime_running", "supervisor_running",
            "media_paused", "reconnect_count", "last_ready", "last_error",
            "attached_stop_recovery_required", "last_native_exit_code",
            "native_exit_classification", "consecutive_failures", "cycle_duration_seconds"]))
        out["call"] = {"state": c.get("state"), **pick(ca, ["event_id", "panel", "media_attached",
            "conversation_active", "last_error", "started_at"])}
        out["camera"] = {"state": cam.get("state"), **pick(ma, ["media_active", "media_phase",
            "attached_media_active", "video_forwarding", "media_recovery_admitted",
            "camera_view_owner", "attached_video_shim_running", "video_packet_count"])}
        out["switch"] = {"state": sw.get("state"), **pick(sa, ["phase", "last_error",
            "video_forwarding", "listener_paused"])}
        md = la.get("media_diagnostics") or {}
        out["media_diagnostics"] = pick(md, ["call_generation", "media_channel", "channel_source",
            "call_adoption_started", "capabilities_seen", "capabilities_call_match",
            "stop_sent", "stop_channel", "channel_closed", "cleanup_complete",
            "rtp_packet_count", "rtp_received", "rx_stalled", "h264_detected"]) 
    rc = out["listener"].get("reconnect_count")
    out["epoch"] = (hashlib.sha256(json.dumps(
        [[str(v4[0]["pid"]), v4[0]["comm"], v4[0]["exe"], str(v4[0]["ticks"])], rc]).encode()).hexdigest()
        if len(v4) == 1 and type(rc) is int else None)
    try:
        s = os.lstat(MARKER)
        out["reservation"] = {"exists": True, "size": s.st_size, "mtime": s.st_mtime, "ino": s.st_ino}
    except FileNotFoundError:
        out["reservation"] = {"exists": False}
    if os.path.lexists(MARKER) and not out["reservation"].get("exists"):
        out["reservation"]["exists"] = True
        out["reservation"]["symlink"] = True
    now = time.time()
    out["now"] = now
    with sqlite3.connect("file:/config/home-assistant_v2.db?mode=ro", uri=True, timeout=3) as db:
        out["recorder_recent_activity"] = db.execute(
            "SELECT 1 FROM states WHERE last_updated_ts>=? LIMIT 1", (now - 300,)).fetchone() is not None
        out["recorder_counts_7d"] = {k: count_since(db, k, now - 7 * 86400) for k in KINDS}
        out["recorder_counts_2h"] = {k: count_since(db, k, now - 2 * 3600) for k in KINDS}
        last_ring = db.execute("""SELECT max(e.time_fired_ts) FROM events e JOIN event_types t
            ON t.event_type_id=e.event_type_id WHERE t.event_type='comelit_ring'""").fetchone()[0]
        out["last_ring_ts"] = last_ring
        if cfg.get("since") is not None:
            out["recorder_counts_since"] = {k: count_since(db, k, float(cfg["since"])) for k in KINDS}
    if len(v4) == 1:
        out["rotation_boundary"] = v4[0]["start_epoch"] + 3300
        out["rotation_margin"] = out["rotation_boundary"] - now
    print("P136_PRE_JSON=" + json.dumps(out, default=str))

try:
    asyncio.run(asyncio.wait_for(collect(), timeout=40))
except Exception as exc:
    print("P136_PRE_JSON=" + json.dumps({"error": type(exc).__name__ + ":" + str(exc)[:80]}))
'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--post", action="store_true")
    ap.add_argument("--since", type=float, default=None)
    args = ap.parse_args()

    try:
        expected = expected_tree()
        out = remote_exec(PRE_BODY, {"expected": expected, "since": args.since}, timeout=60)
        line = [x for x in out.splitlines() if x.startswith("P136_PRE_JSON=")]
        if len(line) != 1:
            fail("PRE_REMOTE_OUTPUT")
        r = json.loads(line[0].split("=", 1)[1])
        if "error" in r:
            fail("PRE_REMOTE_" + r["error"].split(":", 1)[0])
        loc = local_checks()
        problems = []
        if r["version"] != VERSION: problems.append("VERSION")
        if not r["tree_match"] or r["files_count"] != 74: problems.append("INSTALLED_TREE")
        if r["v4_file_sha"] != V4_SHA: problems.append("NATIVE_V4_FILE")
        if r["media_file_sha"] != MEDIA_SHA: problems.append("NATIVE_MEDIA_FILE")
        if len(r["v4_procs"]) != 1 or r["media_procs"]: problems.append("HELPER_PROCESSES")
        if r["helper_exe_sha"] != V4_SHA: problems.append("RUNNING_HELPER")
        l = r["listener"]; c = r["call"]; cam = r["camera"]; sw = r["switch"]
        if not l.get("listener_ready") or not l.get("runtime_running") or not l.get("supervisor_running"):
            problems.append("LISTENER_NOT_READY")
        if l.get("media_paused") is not False: problems.append("LISTENER_PAUSED")
        if l.get("last_error") is not None or l.get("attached_stop_recovery_required") is not False:
            problems.append("LISTENER_UNCERTAIN")
        if c.get("state") != "idle" or c.get("media_attached") is not False or c.get("conversation_active") is not False:
            problems.append("CALL_NOT_IDLE")
        if c.get("last_error") is not None: problems.append("CALL_LAST_ERROR")
        if cam.get("media_phase") != "inactive" or cam.get("media_active") is not False:
            problems.append("CAMERA_NOT_IDLE")
        if cam.get("attached_media_active") is not False or cam.get("video_forwarding") is not False:
            problems.append("CAMERA_OWNERSHIP")
        if cam.get("media_recovery_admitted") not in (False, None): problems.append("MEDIA_RECOVERY")
        if cam.get("camera_view_owner") is not None: problems.append("VIEWER_OWNER")
        if sw.get("phase") != "inactive" or sw.get("last_error") is not None: problems.append("SWITCH_PHASE")
        if r["reservation"].get("exists"): problems.append("RESERVATION_PRESENT")
        if not r["recorder_recent_activity"]: problems.append("RECORDER_ACTIVITY")
        if not loc["board_ok"]: problems.append("HERMES_BOARD")
        if not loc["publication_ok"]: problems.append("PUBLICATION_HOLD")
        if loc["estop"]: problems.append("ESTOP")
        if loc["markers"]["test_b"] or loc["markers"]["cd"]: problems.append("ONE_SHOT_MARKER")
        if loc["telegram"] != "connected": problems.append("TELEGRAM_NOT_CONNECTED")
        if loc.get("ct120_helpers") not in (0,): problems.append("CT120_HELPER")
        margin = r.get("rotation_margin")
        if margin is None or margin < MIN_ROTATION_MARGIN: problems.append("ROTATION_MARGIN")

        mode = "POST" if args.post else "PRE"
        print("P136_%sFLIGHT=%s" % ("POST" if args.post else "READ_ONLY_PRE", "PASS" if not problems else "HOLD"))
        if problems:
            print("REASON=" + ",".join(problems))
        print("INSTALLED_VERSION=" + str(r["version"]))
        print("INSTALLED_TREE_MATCH=%s FILES=%s" % (r["tree_match"], r["files_count"]))
        print("NATIVE_V4_SHA256_MATCH=%s NATIVE_MEDIA_SHA256_MATCH=%s"
              % (r["v4_file_sha"] == V4_SHA, r["media_file_sha"] == MEDIA_SHA))
        print("RUNNING_HELPER_SHA256_MATCH=%s" % (r["helper_exe_sha"] == V4_SHA))
        print("HELPER_PROCESSES=v4:%d media:%d" % (len(r["v4_procs"]), len(r["media_procs"])))
        if r.get("rotation_boundary"):
            print("HELPER_START_UTC=" + datetime.fromtimestamp(r["v4_procs"][0]["start_epoch"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
            print("ROTATION_BOUNDARY_UTC=" + datetime.fromtimestamp(r["rotation_boundary"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                  + " MARGIN_SECONDS=%d" % int(margin))
        print("LISTENER_READY=%s RUNTIME=%s SUPERVISOR=%s PAUSED=%s RECONNECT_COUNT=%s READY_AGE_SECONDS=%s"
              % (l.get("listener_ready"), l.get("runtime_running"), l.get("supervisor_running"),
                 l.get("media_paused"), l.get("reconnect_count"),
                 int(time.time() - datetime.fromisoformat(l["last_ready"]).timestamp()) if l.get("last_ready") else "NA"))
        print("CALL_STATE=%s MEDIA_ATTACHED=%s CONVERSATION=%s CALL_LAST_ERROR=%s"
              % (c.get("state"), c.get("media_attached"), c.get("conversation_active"), c.get("last_error")))
        print("CAMERA_STATE=%s PHASE=%s ACTIVE=%s ATTACHED=%s FORWARDING=%s VIEWER_OWNER=%s RECOVERY=%s"
              % (cam.get("state"), cam.get("media_phase"), cam.get("media_active"),
                 cam.get("attached_media_active"), cam.get("video_forwarding"),
                 "ABSENT" if cam.get("camera_view_owner") is None else "PRESENT",
                 cam.get("media_recovery_admitted")))
        print("SWITCH_PHASE=%s SWITCH_LAST_ERROR=%s" % (sw.get("phase"), sw.get("last_error")))
        print("RESERVATION=%s" % ("PRESENT" if r["reservation"].get("exists") else "ABSENT"))
        print("EPOCH=" + str(r.get("epoch")))
        print("RECORDER_RECENT_ACTIVITY=%s" % ("YES" if r["recorder_recent_activity"] else "NO"))
        print("RECORDER_COUNTS_7D=" + json.dumps(r["recorder_counts_7d"], sort_keys=True))
        print("RECORDER_COUNTS_2H=" + json.dumps(r["recorder_counts_2h"], sort_keys=True))
        if "recorder_counts_since" in r:
            print("RECORDER_COUNTS_SINCE=" + json.dumps(r["recorder_counts_since"], sort_keys=True))
        if r.get("last_ring_ts"):
            print("LAST_RING_UTC=" + datetime.fromtimestamp(r["last_ring_ts"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        print("BOARD_CLEAR=%s ESTOP=%s PUBLICATION=%s PENDING=%s HOLD=%s"
              % (loc["board_ok"], "PRESENT" if loc["estop"] else "ABSENT",
                 loc.get("publication", {}).get("state"), loc.get("publication", {}).get("pending"),
                 loc.get("publication", {}).get("hold")))
        print("TEST_B_MARKER=%s CD_MARKER=%s"
              % ("PRESENT" if loc["markers"]["test_b"] else "ABSENT",
                 "PRESENT" if loc["markers"]["cd"] else "ABSENT"))
        print("TELEGRAM=%s CT120_HELPERS=%s" % (loc["telegram"], loc.get("ct120_helpers")))
        print("HA_MUTATION=NO MEDIA_OPEN_REQUESTS=0 RING_ACTIONS=0 DOOR_GATE_ACTIONS=0")
        return 0 if not problems else 1
    except Exception as exc:
        print("P136_%sFLIGHT=HOLD" % ("POST" if args.post else "READ_ONLY_PRE"))
        print("REASON=" + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__))
        return 1


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
