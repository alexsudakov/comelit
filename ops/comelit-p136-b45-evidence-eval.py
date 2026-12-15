#!/usr/bin/env python3
# Source: origin/ops/p136-b45-install-20261214 @ 7781e990
# SHA-256 of supplied source with the handoff header removed:
# 4944f6c48d4c92e226ebef0b011bfa5eb878fada5d2d15356598e6b36f4c3259
"""Offline evaluator for P136 b45 live observer artifacts (read-only, no HA)."""
import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

MARKER_RE = re.compile(r"Comelit canary evidence (\S+) marker=(\S+) value=(.*)$")
WSS_EVENT_RE = re.compile(r"COMELIT_MINIAPP_WEBCODECS entity=camera\.comelit_entrance event=(\w+) elapsed_ms=(\d+) units=(\d+) bytes=(\d+)")
SUMMARY_RE = re.compile(r"COMELIT_MINIAPP_WEBCODECS_SUMMARY entity=camera\.comelit_entrance units=(\d+) keyframes=(\d+) bytes=(\d+) errors=(\d+) reason=([a-z_]+)")
RING_LOG_RE = re.compile(r"Comelit ring event emitted: door=(\w+) source=")
ACT_RE = re.compile(r"output_sink_activation .*?activation_result=(\w+)")
TS_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z)\s+(.*)$")
ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[ -/]*[@-Z\\-_])")


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def load_logs(path):
    entries = []
    p = Path(path)
    if not p.is_file():
        return entries
    for raw in ANSI_RE.sub("", p.read_text(errors="replace")).splitlines():
        m = TS_RE.match(raw)
        if not m:
            continue
        inner = m.group(2)
        msg = inner
        if "[" in inner and "] " in inner:
            msg = inner.split("] ", 1)[1]
        entries.append({"utc": parse_ts(m.group(1)), "ts": m.group(1), "raw": raw, "msg": msg})
    return entries


def load_run_logs(run):
    entries = load_logs(run / "logs.txt")
    # Readback repeats a tail of the main log. Preserve multiplicity within
    # either capture so genuine duplicate terminal/owner markers still fail.
    overlap = Counter(e["raw"] for e in entries)
    for entry in load_logs(run / "post_readback_logs.txt"):
        raw = entry["raw"]
        if overlap[raw]:
            overlap[raw] -= 1
        else:
            entries.append(entry)
    return sorted(entries, key=lambda e: e["utc"])


def markers(entries):
    out = []
    for e in entries:
        m = MARKER_RE.search(e["msg"])
        if m:
            out.append({"utc": e["utc"], "criterion": m.group(1), "marker": m.group(2), "value": m.group(3)})
    return out


def wss_sessions(entries):
    opens, firsts, summaries = [], [], []
    for e in entries:
        m = WSS_EVENT_RE.search(e["msg"])
        if m:
            ev = m.group(1)
            item = {"utc": e["utc"], "event": ev, "elapsed_ms": int(m.group(2)),
                    "units": int(m.group(3)), "bytes": int(m.group(4))}
            if ev == "session_open":
                opens.append(item)
            elif ev == "first_binary":
                firsts.append(item)
            continue
        s = SUMMARY_RE.search(e["msg"])
        if s:
            summaries.append({"utc": e["utc"], "units": int(s.group(1)), "keyframes": int(s.group(2)),
                              "bytes": int(s.group(3)), "errors": int(s.group(4)), "reason": s.group(5)})
    sessions = []
    for i, o in enumerate(opens):
        end = opens[i + 1]["utc"] if i + 1 < len(opens) else float("inf")
        sm = [x for x in summaries if o["utc"] <= x["utc"] < end]
        summary = sm[0] if len(sm) == 1 else None
        sessions.append({
            "open_utc": o["utc"],
            "first_binary": bool(summary and any(o["utc"] <= x["utc"] <= summary["utc"] for x in firsts)),
            "summary": summary,
        })
    return sessions, summaries


def load_state(path):
    ticks = []
    final = None
    p = Path(path)
    if not p.is_file():
        return ticks, final
    for raw in ANSI_RE.sub("", p.read_text(errors="replace")).splitlines():
        raw = raw.strip()
        if not raw.startswith("{"):
            continue
        try:
            o = json.loads(raw)
        except Exception:
            continue
        if o.get("k") == "state":
            ticks.append(o)
        elif o.get("k") == "final":
            final = o
    return ticks, final


def parse_kv_file(path):
    out = {}
    p = Path(path)
    if not p.is_file():
        return out
    for line in ANSI_RE.sub("", p.read_text(errors="replace")).splitlines():
        for k, v in re.findall(r"([A-Z][A-Z0-9_]*)=([^\s]+)", line):
            out[k] = v
    return out


def hold(name, ok, detail=""):
    print("%s=%s%s" % (name, "PASS" if ok else "HOLD", (" " + detail) if detail else ""))
    return {"name": name, "status": "PASS" if ok else "HOLD", "detail": detail}


def eval_test_b(run):
    res = []
    obs = parse_kv_file(run / "observer.txt")
    lines = ANSI_RE.sub("", (run / "observer.txt").read_text(errors="replace")).splitlines() if (run / "observer.txt").is_file() else []
    entries = load_run_logs(run)
    mks = markers(entries)
    post_raw = (run / "post_events.txt").read_text(errors="replace") if (run / "post_events.txt").is_file() else ""
    post = {}
    for line in ANSI_RE.sub("", post_raw).splitlines():
        if line.startswith("POST_EVENTS_JSON="):
            post = json.loads(line.split("=", 1)[1])

    res.append(hold("TEST_B_OBSERVER_RESULT", "RESULT=PASS" in lines and obs.get("RING_EVENTS") == "1"
                    and obs.get("RECORDING_EVENTS") == "1" and obs.get("SNAPSHOT_EVENTS", "0") != "0",
                    "RING_EVENTS=%s SNAPSHOT_EVENTS=%s RECORDING_EVENTS=%s"
                    % (obs.get("RING_EVENTS"), obs.get("SNAPSHOT_EVENTS"), obs.get("RECORDING_EVENTS"))))
    res.append(hold("TEST_B_RINGING", "CALL_RINGING_OBSERVED=YES" in lines, ""))
    res.append(hold("TEST_B_ATTACHED", "ATTACHED_MEDIA_OBSERVED=YES" in lines, ""))
    res.append(hold("TEST_B_IDLE_SAME_LISTENER", "CALL_IDLE_SAME_LISTENER=PASS" in lines and "RESERVATION=ABSENT" in lines, ""))
    rec_ok = (obs.get("RECORDING") == "PASS" and obs.get("SNAPSHOT_FILE") == "PASS"
              and int(obs.get("RECORDING_DECODED_FRAMES", "0") or 0) > 0)
    res.append(hold("TEST_B_RECORDING_MEDIA", rec_ok,
                    "frames=%s file_duration=%s" % (obs.get("RECORDING_DECODED_FRAMES"), obs.get("RECORDING_FILE_DURATION"))))
    rings = post.get("rings", [])
    ring_ok = (len(rings) == 1 and rings[0].get("door") == "entrance" and rings[0].get("count") == 1
               and bool(rings[0].get("event_id")))
    res.append(hold("TEST_B_ONE_ENTRANCE_RING", ring_ok,
                    "rings=%d" % len(rings)))
    eid = rings[0].get("event_id") if rings else None
    snaps = post.get("snapshot", 0)
    snap_ids = post.get("snapshot_event_ids", [])
    res.append(hold("TEST_B_SNAPSHOT_ATTRIBUTION", snaps > 0 and snap_ids == [eid],
                    "snapshot_events=%s" % snaps))
    recs = post.get("recordings", [])
    rec = recs[-1] if recs else {}
    res.append(hold("TEST_B_RECORDING_EVENT", len(recs) == 1 and rec.get("state") == "completed"
                    and rec.get("duration_target_seconds") == 20
                    and isinstance(rec.get("duration_actual_seconds"), (int, float))
                    and rec["duration_actual_seconds"] >= 20,
                    json.dumps({k: rec.get(k) for k in ("state", "duration_target_seconds", "duration_actual_seconds")})))
    res.append(hold("TEST_B_NO_DOOR", post.get("door", 0) == 0, "door_events=%s" % post.get("door")))

    owner_gen = [x["value"] for x in mks if x["marker"] == "P128_ATTACHED_OWNER"]
    active_gen = [x["value"] for x in mks if x["marker"] == "P128_ATTACHED_ACTIVE"]
    released = [x["value"] for x in mks if x["marker"] == "P128_CALL_RELEASED"]
    terminal = [x["value"] for x in mks if x["marker"] == "P128_ATTACHED_TERMINAL"]
    remote = [x for x in mks if x["marker"] == "R37_REMOTE_RELEASE_OBSERVED" and x["value"] == "true"]
    res.append(hold("TEST_B_SINGLE_UPSTREAM_OWNER", len(owner_gen) == 1,
                    "P128_ATTACHED_OWNER=%s ACTIVE=%s" % (owner_gen, active_gen)))
    res.append(hold("TEST_B_REMOTE_RELEASE_PROOF",
                    bool(remote) and len(owner_gen) == 1 and released == terminal == owner_gen,
                    "R37_REMOTE_RELEASE_OBSERVED=%d P128_CALL_RELEASED=%s P128_ATTACHED_TERMINAL=%s OWNER=%s"
                    % (len(remote), released, terminal, owner_gen)))
    errs = [e["msg"] for e in entries if " ERROR " in e["raw"] and "custom_components.comelit" in e["raw"]]
    res.append(hold("TEST_B_NO_COMELIT_ERRORS", not errs, "error_lines=%d" % len(errs)))
    print("TEST_B_TELEGRAM_DELIVERY=OWNER_CONFIRMATION_REQUIRED")
    return res


def reservation_gaps(ticks, owner_at, terminal_at, preview_end_at, ring_ts):
    """Count gaps during ownership and the observed preview handoff gap."""
    premature = handoff = 0
    for tick in ticks:
        at = parse_ts(tick["t"])
        if tick["reservation"].get("exists") is True:
            continue
        camera = tick["camera"]
        if camera.get("attached_media_active") or owner_at <= at < terminal_at:
            premature += 1
        elif (
            preview_end_at is not None
            and max(preview_end_at, ring_ts) <= at < owner_at
            and tick["call"].get("state") == "ringing"
        ):
            handoff += 1
        elif camera.get("media_active") or tick["call"].get("state") == "ringing":
            premature += 1
    return premature, handoff


def eval_cd(run, expected_attached_joins):
    res = []
    ticks, final = load_state(run / "state.jsonl")
    entries = load_run_logs(run)
    mks = markers(entries)
    sessions, _ = wss_sessions(entries)
    if not ticks:
        res.append(hold("CD_STATE_CAPTURE", False, "no_state_ticks"))
        return res
    base, last = ticks[0], ticks[-1]
    res.append(hold("CD_BASELINE_IDLE", base.get("call", {}).get("state") == "idle"
                    and bool(final) and final.get("end_reason") in ("IDLE_AFTER_RING", "BOUND"),
                    "ticks=%d end=%s" % (len(ticks), final.get("end_reason") if final else None)))
    epochs = {t.get("epoch") for t in ticks}
    pids = {t.get("helper_pid") for t in ticks}
    reconnect_counts = {t.get("listener", {}).get("reconnect_count") for t in ticks}
    same_listener = (
        len(ticks) >= 3 and len(epochs) == len(pids) == 1
        and all(epochs) and all(pids) and reconnect_counts == {0}
    )
    res.append(hold("CD_SAME_LISTENER_EPOCH", same_listener,
                    "epochs=%d helper_processes=%d reconnect_count_zero=%s"
                    % (len(epochs), len(pids), reconnect_counts == {0})))

    ring_ids = {}
    door = 0
    snaps = 0
    recs = []
    for t in ticks:
        ev = t.get("events", {})
        door = max(door, ev.get("door", 0))
        snaps = max(snaps, ev.get("snapshot", 0))
        for r in ev.get("rings", []):
            ring_ids.setdefault(r["event_id"], r)
        for r in ev.get("recordings", []):
            if r not in recs:
                recs.append(r)
    ring_list = list(ring_ids.values())
    ring_ok = len(ring_list) == 1 and ring_list[0].get("door") == "entrance" and ring_list[0].get("count") == 1
    ring_ev = ring_list[0] if ring_list else {}
    eid = ring_ev.get("event_id")
    ring_ts = ring_ev.get("first_ts")
    res.append(hold("C_ONE_ENTRANCE_RING", ring_ok,
                    "rings=%d" % len(ring_list)))
    res.append(hold("C_NO_DOOR_EVENTS", door == 0, "door_events=%d" % door))

    ringing_ticks = [t for t in ticks if t.get("call", {}).get("state") == "ringing"]
    idle_after = False
    seen_ringing = False
    for t in ticks:
        st = t.get("call", {}).get("state")
        if st == "ringing":
            seen_ringing = True
        elif seen_ringing and st == "idle":
            idle_after = True
    call_event_ids = sorted({t["call"].get("event_id") for t in ringing_ticks if t["call"].get("event_id")})
    res.append(hold("C_AUTHORITATIVE_RINGING",
                    bool(ringing_ticks) and call_event_ids == ([eid] if eid else []) and idle_after,
                    "ringing_ticks=%d call_event_ids=%d idle_after=%s"
                    % (len(ringing_ticks), len(call_event_ids), idle_after)))

    preview_ticks = []
    if ring_ts:
        preview_ticks = [t for t in ticks if t.get("events", {}).get("ring", 0) == 0
                         and t.get("camera", {}).get("media_active") is True]
    packet_vals = [t["camera"].get("video_packet_count") for t in preview_ticks
                   if isinstance(t["camera"].get("video_packet_count"), int)]
    res.append(hold("C_INITIAL_PREVIEW_ACTIVE",
                    bool(preview_ticks) and any(t["reservation"].get("exists") for t in preview_ticks)
                    and len(packet_vals) >= 2 and packet_vals[-1] > packet_vals[0],
                    "preview_ticks=%d packet_growth=%s"
                    % (len(preview_ticks), (packet_vals[-1] - packet_vals[0]) if len(packet_vals) >= 2 else None)))

    preview_sessions = [s for s in sessions if ring_ts and s["open_utc"] < ring_ts]
    attached_sessions = [s for s in sessions if ring_ts and s["open_utc"] >= ring_ts]
    if preview_sessions:
        ps = preview_sessions[0]
        sm = ps.get("summary") or {}
        res.append(hold("C_PREVIEW_WSS_MOVING",
                        ps["first_binary"] and sm.get("units", 0) > 0 and sm.get("keyframes", 0) > 0
                        and sm.get("errors", 1) == 0,
                        "sessions=%d summary=%s" % (len(preview_sessions),
                        json.dumps(sm, sort_keys=True) if sm else None)))
    else:
        res.append(hold("C_PREVIEW_WSS_MOVING", False, "preview_session_not_found"))
    res.append(hold("C_PREVIEW_BUDGET", len(preview_sessions) == 1, "preview_sessions=%d" % len(preview_sessions)))

    def mvals(name):
        return [x["value"] for x in mks if x["marker"] == name]

    owner_gen = mvals("P128_ATTACHED_OWNER")
    active_gen = mvals("P128_ATTACHED_ACTIVE")
    res.append(hold("C_SINGLE_UPSTREAM_HANDOFF",
                    len(owner_gen) == 1 and active_gen == owner_gen,
                    "OWNER=%s ACTIVE=%s" % (owner_gen, active_gen)))
    attached_active_ticks = [t for t in ticks if t.get("camera", {}).get("attached_media_active") is True]
    res.append(hold("C_ATTACHED_MEDIA_ACTIVE", bool(attached_active_ticks) and bool(ringing_ticks),
                    "attached_ticks=%d" % len(attached_active_ticks)))
    rec_ok = (len(recs) == 1 and recs[0].get("state") == "completed"
              and recs[0].get("event_id") == eid
              and recs[0].get("duration_target_seconds") == 20
              and isinstance(recs[0].get("duration_actual_seconds"), (int, float))
              and recs[0]["duration_actual_seconds"] >= 20)
    res.append(hold("C_RECORDING_EVENT", rec_ok, "recordings=%d" % len(recs)))
    snap_ok = snaps > 0 and all(t.get("events", {}).get("snapshot_event_ids", []) in ([], [eid]) for t in ticks)
    res.append(hold("C_SNAPSHOT_UPDATES", snap_ok, "snapshot_events=%d" % snaps))

    # D1 attached viewer sessions
    ok_attached = [s for s in attached_sessions
                   if s["first_binary"] and (s.get("summary") or {}).get("units", 0) > 0
                   and (s.get("summary") or {}).get("keyframes", 0) > 0
                   and (s.get("summary") or {}).get("errors", 1) == 0]
    res.append(hold("D1_ATTACHED_SESSIONS_MOVING",
                    len(attached_sessions) == len(ok_attached) == expected_attached_joins,
                    "expected=%d attached_sessions=%d moving_ok=%d summaries=%s"
                    % (expected_attached_joins, len(attached_sessions), len(ok_attached),
                       json.dumps([s.get("summary") for s in attached_sessions], sort_keys=True)[:400])))
    # All admitted sessions belong to the same call and upstream owner.
    same_owner = (len(owner_gen) == 1 and len({t["call"].get("event_id") for t in ringing_ticks}) == 1)
    res.append(hold("D1_SAME_CALL_SAME_OWNER", same_owner,
                    "owners=%d call_event_ids=%d" % (len(owner_gen), len(call_event_ids))))

    # recording completion independent of viewer close: recording event exists while call ringing
    rec_ticks = [t for t in ticking_after(ticks, ring_ts) if t.get("events", {}).get("recording", 0) >= 1
                 and t.get("call", {}).get("state") == "ringing"]
    res.append(hold("D1_RECORDING_INDEPENDENT_OF_VIEWER", bool(rec_ticks) or bool(rec_ok),
                    "recording_seen_while_ringing=%s" % bool(rec_ticks)))

    # Release evidence for D2b
    def count_marker(name):
        return sum(1 for x in mks if x["marker"] == name)

    released = mvals("P128_CALL_RELEASED")
    terminal = mvals("P128_ATTACHED_TERMINAL")
    remote_rel = [x for x in mks if x["marker"] == "R37_REMOTE_RELEASE_OBSERVED" and x["value"] == "true"]
    call_ended = [x for x in mks if x["marker"] == "P134_ATTACHED_CALL_ENDED"]
    unconfirmed = [e for e in entries if "Comelit explicit app exit unconfirmed" in e["msg"]]
    exit_unconfirmed = mvals("P136_ATTACHED_EXIT_UNCONFIRMED")
    exit_writes = mvals("P136_ATTACHED_EXIT_TX") + mvals("P136_ATTACHED_EXIT_SENT")
    exit_acks = mvals("P136_ATTACHED_EXIT_ACK")
    stop_flush = count_marker("P134_ATTACHED_STOP_FLUSHED")
    close_conf = count_marker("P134_ATTACHED_CLOSE_CONFIRMED")
    stop_ack = count_marker("P134_ATTACHED_STOP_ACK")
    p137_term = count_marker("P137_RELDIAG_TERMINAL")
    p137_close = [x["value"] for x in mks if x["marker"] == "P137_RELDIAG_CLOSE"]
    stop_sent = [x["value"] for x in mks if x["marker"] == "R42_ATTACHED_MEDIA_STOP_SENT"]
    res.append(hold("D2B_EXPLICIT_APP_EXIT_NO_UNCONFIRMED", not unconfirmed and not exit_unconfirmed,
                    "unconfirmed_lines=%d" % (len(unconfirmed) + len(exit_unconfirmed))))
    res.append(hold("D2B_SCOPED_RELEASE_SINGLE",
                    len(released) == 1 and len(terminal) == 1 and len(owner_gen) == 1
                    and released[0] == terminal[0] == owner_gen[0]
                    and not remote_rel and not call_ended,
                    "P128_CALL_RELEASED=%s TERMINAL=%s OWNER=%s REMOTE_RELEASE_OBSERVED=%d CALL_ENDED=%d"
                    % (released, terminal, owner_gen, len(remote_rel), len(call_ended))))
    res.append(hold("D2B_MEDIA_STOP_CLOSE_TERMINAL",
                    stop_flush >= 1 and close_conf >= 1 and stop_ack >= 1 and bool(p137_close and p137_close[-1] == "CONFIRMED")
                    and p137_term >= 1,
                    "STOP_FLUSHED=%d CLOSE_CONFIRMED=%d STOP_ACK=%d STOP_SENT=%s P137_CLOSE=%s P137_TERMINAL=%d"
                    % (stop_flush, close_conf, stop_ack, stop_sent, p137_close, p137_term)))
    owner_at = next((x["utc"] for x in mks if x["marker"] == "P128_ATTACHED_OWNER"), float("inf"))
    terminal_at = next((x["utc"] for x in mks if x["marker"] == "P128_ATTACHED_TERMINAL"), float("inf"))
    stop_proofs = [
        next((x["utc"] for x in mks if x["marker"] == name and [x["value"]] == owner_gen), float("inf"))
        for name in ("P134_ATTACHED_STOP_FLUSHED", "P134_ATTACHED_CLOSE_CONFIRMED", "P134_ATTACHED_STOP_ACK")
    ]
    release_at = next((x["utc"] for x in mks if x["marker"] == "P128_CALL_RELEASED"), float("inf"))
    # b45 logs a refresh summary at preview retirement, including an
    # uncertain retirement. Require a later admitted owner on the same
    # helper, whose native admission requires the preview reservation clear.
    preview_end_at = next((e["utc"] for e in entries
                           if "Comelit preview refresh summary" in e["msg"] and e["utc"] < owner_at), None)
    handoff_proved = (
        same_listener and ring_ts and owner_at < terminal_at
        and len(owner_gen) == 1 and active_gen == owner_gen
        and any(t["reservation"].get("exists") is True for t in attached_active_ticks)
        and not any("Comelit preview RELEASE unconfirmed" in e["msg"] for e in entries)
    )
    premature, handoff = reservation_gaps(
        ticks, owner_at, terminal_at, preview_end_at if handoff_proved else None, ring_ts
    )
    res.append(hold("D2B_NO_PREMATURE_RESERVATION_CLEAR", premature == 0,
                    "premature_ticks=%d handoff_ticks=%d" % (premature, handoff)))
    final_ok = (owner_at < terminal_at <= parse_ts(last["t"])
                and owner_at <= min(release_at, *stop_proofs)
                and max(release_at, *stop_proofs) <= terminal_at
                and last.get("call", {}).get("state") == "idle"
                and last.get("call", {}).get("media_attached") is False
                and last.get("camera", {}).get("attached_media_active") is False
                and last.get("camera", {}).get("media_active") is False
                and last.get("camera", {}).get("viewer_owner_present") is False
                and last.get("reservation", {}).get("exists") is False
                and last.get("listener", {}).get("listener_ready") is True
                and last.get("listener", {}).get("runtime_running") is True
                and last.get("listener", {}).get("last_error") is None
                and last.get("camera", {}).get("media_phase") == "inactive"
                and last.get("switch", {}).get("phase") == "inactive")
    res.append(hold("D2B_FINAL_IDLE_LISTENER_READY", final_ok,
                    "call=%s attached=%s reservation=%s"
                    % (last.get("call", {}).get("state"), last.get("camera", {}).get("attached_media_active"),
                       last.get("reservation", {}).get("exists"))))
    res.append(hold("D2B_NO_RETRY",
                    len(released) <= 1 and len(owner_gen) <= 1 and len(ring_list) <= 1
                    and exit_writes in ([], owner_gen) and exit_acks in ([], owner_gen),
                    "released=%d owner=%d rings=%d surfaced_writes=%d surfaced_acks=%d"
                    % (len(released), len(owner_gen), len(ring_list), len(exit_writes), len(exit_acks))))
    print("CD_P136_EXIT_RAW_MARKERS=" + ("SURFACED" if exit_writes and exit_acks else "NOT_SURFACED"))
    print("CD_MINIAPP_AUTOCLOSE=OWNER_CONFIRMATION_REQUIRED")
    print("CD_OWNER_VIDEO_CONFIRMATION=OWNER_CONFIRMATION_REQUIRED")
    if (run / "media_check.json").is_file():
        media = json.loads((run / "media_check.json").read_text())
        print("CD_MEDIA_CHECK=" + json.dumps({
            key: media.get(key) for key in ("decoded_frames", "duration_s", "jpeg_magic")
        }))
    return res


def ticking_after(ticks, ring_ts):
    if not ring_ts:
        return ticks
    for i, t in enumerate(ticks):
        if t.get("events", {}).get("ring", 0) > 0:
            return ticks[i:]
    return ticks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--kind", choices=["test-b", "cd"], required=True)
    ap.add_argument("--expected-attached-joins", type=int, default=1,
                    help="C/D1/D2b scenario join budget (default: saved b45 run)")
    args = ap.parse_args()
    if args.expected_attached_joins < 1:
        ap.error("--expected-attached-joins must be positive")
    run = Path(args.run_dir)
    res = eval_test_b(run) if args.kind == "test-b" else eval_cd(run, args.expected_attached_joins)
    bad = [r for r in res if r["status"] != "PASS"]
    print("EVAL_RESULT=%s FAILED_CHECKS=%s" % ("PASS" if not bad else "HOLD", [r["name"] for r in bad]))
    print("EVAL_JSON=" + json.dumps({"kind": args.kind, "run_dir": run.name, "checks": res,
                                     "failed": [r["name"] for r in bad]}, sort_keys=True))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
