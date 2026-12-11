#!/usr/bin/env python3
"""Read-only, bounded retrospective of P135 C. Run once on Proxmox root.
No API calls to Comelit, no new media, no configuration changes.
Only sanitized projections of existing records are printed.
"""
import json, os, subprocess, sys
from pathlib import Path
from datetime import datetime, timezone

os.umask(0o077)
def run(argv, timeout=100):
    p=subprocess.run(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    if p.returncode: raise RuntimeError("COMMAND_RC_"+str(p.returncode))
    return p.stdout.decode(errors="replace")
def qga(argv, timeout=100):
    result=json.loads(run(["qm","guest","exec","100","--timeout",str(timeout),"--",*argv],timeout+25))
    if result.get("exited")!=1 or result.get("exitcode")!=0 or result.get("out-truncated") or result.get("err-truncated"):
        raise RuntimeError("QGA_FAILED_OR_TRUNCATED")
    return result.get("out-data","")
def section(name,fn):
    print("\n=== "+name+" ===",flush=True)
    try: print(fn(),flush=True)
    except Exception as e: print("SECTION_UNAVAILABLE="+type(e).__name__+(":"+str(e) if isinstance(e,RuntimeError) else ""),flush=True)
START="2026-12-11T21:54:00Z"
END="2026-12-11T22:15:00Z"
COMMON=r'''
import json,re,datetime
def utc(t):
    return datetime.datetime.fromtimestamp(float(t),datetime.timezone.utc).isoformat(timespec="milliseconds")
def epoch(s):
    return datetime.datetime.fromisoformat(s.replace("Z","+00:00")).timestamp()
# No arbitrary strings, ids, paths, URLs or payloads are exported.
TOKENS=set("""idle ringing active error unknown unavailable on off inactive opening starting stopping stopped ready running connected disconnected connecting completed truncated failed released rejected uncertain no_stale local_stale_cleared blocked pass true false listener_stopped_during_call listener_failure call_state_timeout viewer_lease_expired recording_complete media_start_failed recorder_exception media_timeout media_hard_limit native_exit source_open_failed source_failed source_closed join_only preview attached webcodecs hls initial call_init open close stop release none NO_STALE LOCAL_STALE_CLEARED BLOCKED PASS INITIAL CALL_INIT""".split())
KEYS=set("""state call_state media_phase phase media_active media_attached conversation_active attached_media_active attached_media_open attached_media_busy listener_ready ready running reconnect_count consecutive_failures last_error reason failure_reason state_timeout_seconds pid start_ticks reservation reservation_inode guard media_owner owner_count helper_count upstream_owner_count rtp_in rtp_out rtp_in_packets rtp_out_packets rtp_packets_in rtp_packets_out last_rtp last_ready recording_event_count snapshot_count snapshot_sequence sequence duration_target_seconds duration_actual_seconds recording_state recording_result ring_event_count event_count viewer_count attached_viewer_count lease_count media_diagnostics protocol_native_markers safe_native_markers native_marker_tail last_native_failure_markers last_native_exit_code watchdog_seconds watchdog_elapsed_seconds""".split())
def safe_value(v):
    if v is None or isinstance(v,(bool,int,float)): return v
    if isinstance(v,str):
        if v in TOKENS:return v
        if re.fullmatch(r"[0-9]{1,20}",v):return v
        if re.fullmatch(r"20\d\d-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)?",v):return v
        if re.fullmatch(r"(?:P128_PREVIEW|P128_ATTACHED_ACTIVE|P128_ATTACHED_STOPPING|P128_ATTACHED_TERMINAL|P128_CALL_RELEASED|P130_PREVIEW_RELEASE_DIAG|P128_PREVIEW_RELEASE_TIMEOUT|P135_RESERVATION_RECOVERY|P135_TRANSPORT_GUARD|R37_REMOTE_RELEASE_OBSERVED|R58_STOP_CLOSED)=[0-9A-Za-z_ ]{1,70}",v):
            return v
    return None
def project(obj,depth=0):
    out={}
    if depth>7:return out
    if isinstance(obj,dict):
        for k,v in obj.items():
            if isinstance(v,dict):
                a=project(v,depth+1)
                if a and re.fullmatch(r"[a-zA-Z_]{1,48}",str(k)):
                    # Preserve only known or purely structural parent labels.
                    if k in KEYS or k in ("data","attributes","status","listener","camera","call","media","diagnostics","snapshot","recording","runtime","ring","helpers","reservation","entities","sample"):
                        out[k]=a
                    else:
                        for ak,av in a.items():out.setdefault(ak,av)
            elif k in KEYS:
                if isinstance(v,list):
                    a=[safe_value(x) if not isinstance(x,dict) else project(x,depth+1) for x in v[:100]]
                    out[k]=[x for x in a if x is not None and x!={}]
                else:
                    a=safe_value(v)
                    if a is not None or v is None:out[k]=a
    return out
SEMANTIC=set("""state call_state media_phase phase media_active media_attached conversation_active attached_media_active attached_media_open attached_media_busy listener_ready ready running reconnect_count consecutive_failures last_error reason failure_reason pid start_ticks reservation reservation_inode guard media_owner owner_count helper_count upstream_owner_count recording_state last_native_exit_code""".split())
def transitions_only(v):
    if not isinstance(v,dict):return {}
    out={}
    for k,x in v.items():
        if isinstance(x,dict):
            y=transitions_only(x)
            if y:out[k]=y
        elif k in SEMANTIC:
            if isinstance(x,list):
                out[k]=[transitions_only(i) if isinstance(i,dict) else i for i in x[:8]]
            else:out[k]=x
        elif k=="helpers" and isinstance(x,list):
            out[k]=[transitions_only(i) for i in x[:8] if isinstance(i,dict)]
    return out
def dump(x):return json.dumps(x,ensure_ascii=True,separators=(",",":"))
'''
HA=COMMON+r'''
import hashlib,os,sqlite3,sys,stat,subprocess,shutil
from pathlib import Path
a,b=map(epoch,sys.argv[1:3])
print("WINDOW="+sys.argv[1]+".."+sys.argv[2])
root=Path("/config/custom_components/comelit")
binary=root/"native/comelit-v4"
print("VERSION="+json.loads((root/"manifest.json").read_text())["version"])
print("NATIVE_SHA256="+hashlib.sha256(binary.read_bytes()).hexdigest())
p=Path("/config/.storage/comelit.media-reservation")
helpers=[]
for d in Path("/proc").iterdir():
    if not d.name.isdigit():continue
    try:
        if (d/"comm").read_text().strip() in ("comelit-v4","comelit-media"):
            helpers.append({"pid":int(d.name),"start_ticks":(d/"stat").read_text().rsplit(")",1)[1].split()[19]})
    except (OSError,IndexError):continue
print("CURRENT_LOCAL="+dump({"utc":utc(datetime.datetime.now(datetime.timezone.utc).timestamp()),"reservation":os.path.lexists(p),"guard":os.path.lexists(str(p)+".guard"),"helpers":helpers}))
db=Path("/config/home-assistant_v2.db")
if not db.is_file():
    print("RECORDER=LOCAL_DB_UNAVAILABLE");sys.exit(0)
c=sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=3)
c.execute("PRAGMA query_only=ON")
def cols(t):return {r[1] for r in c.execute("PRAGMA table_info("+t+")")}
def decoded(s):
    try:return json.loads(s or "{}")
    except (ValueError,TypeError):return {}
entities=("sensor.comelit_call_state","sensor.comelit_listener_status","camera.comelit_entrance","switch.comelit_entrance_camera")
if {"metadata_id","last_updated_ts","attributes_id"}<=cols("states") and "shared_attrs" in cols("state_attributes"):
    for entity in entities:
        rows=c.execute("""SELECT s.last_updated_ts,s.state,a.shared_attrs FROM states s
        JOIN states_meta m ON m.metadata_id=s.metadata_id
        LEFT JOIN state_attributes a ON a.attributes_id=s.attributes_id
        WHERE m.entity_id=? AND s.last_updated_ts>=? AND s.last_updated_ts<=?
        ORDER BY s.last_updated_ts,s.state_id LIMIT 12000""",(entity,a,b)).fetchall()
        before=c.execute("""SELECT s.last_updated_ts,s.state,a.shared_attrs FROM states s
        JOIN states_meta m ON m.metadata_id=s.metadata_id LEFT JOIN state_attributes a ON a.attributes_id=s.attributes_id
        WHERE m.entity_id=? AND s.last_updated_ts<? ORDER BY s.last_updated_ts DESC LIMIT 1""",(entity,a)).fetchall()
        prev=None; count=0; last=None
        for t,state,attr in before+rows:
            data=project(decoded(attr))
            # Counters are summarized by first/last/change; avoid per-frame dumps.
            slim=transitions_only(data)
            record={"state":safe_value(state),"attrs":slim}
            if record!=prev:
                count+=1
                if count<=24:print("STATE "+entity+" "+utc(t)+" "+dump(record))
                last=(t,record);prev=record
        if count>24 and last:print("STATE_LAST "+entity+" "+utc(last[0])+" "+dump(last[1]))
        print("STATE_COUNTS "+entity+" rows="+str(len(rows))+" transitions="+str(count))
else:print("RECORDER_STATES=SCHEMA_UNSUPPORTED")
eventnames=("comelit_ring","comelit_snapshot_updated","comelit_recording_complete","comelit_ring_interaction","call_service")
aliases={}; recordings=[]
if {"event_type_id","data_id","time_fired_ts"}<=cols("events") and "shared_data" in cols("event_data"):
    for name in eventnames:
        rows=c.execute("""SELECT e.time_fired_ts,d.shared_data FROM events e
        JOIN event_types t ON t.event_type_id=e.event_type_id LEFT JOIN event_data d ON d.data_id=e.data_id
        WHERE t.event_type=? AND e.time_fired_ts>=? AND e.time_fired_ts<=? ORDER BY e.time_fired_ts LIMIT 30000""",(name,a,b)).fetchall()
        grouped={}
        for t,raw in rows:
            v=decoded(raw)
            if not isinstance(v,dict):continue
            if name=="call_service":
                domain=v.get("domain");service=v.get("service")
                if domain not in ("telegram_bot","notify"):continue
                allowed=("send_message","send_photo","send_video","edit_message","edit_caption","edit_message_media","edit_replymarkup","send_document","notify")
                if service not in allowed:service="other"
                k=domain+"/"+service
            else:
                eid=v.get("event_id")
                if isinstance(eid,str) and eid:
                    if eid not in aliases:aliases[eid]="R"+str(len(aliases)+1)
                    k=aliases[eid]
                else:k="unattributed"
            g=grouped.setdefault(k,{"count":0,"first":utc(t),"last":utc(t)})
            g["count"]+=1;g["last"]=utc(t)
            if name=="comelit_recording_complete":
                print("RECORDING_EVENT "+k+" "+utc(t)+" "+dump(project(v)))
                path=v.get("recording_path")
                if isinstance(path,str):recordings.append((k,path))
        print("EVENT "+name+" "+dump(grouped))
    print("TELEGRAM_SERVICE_HISTORY_NOTE=absence_does_not_prove_no_delivery")
else:print("RECORDER_EVENTS=SCHEMA_UNSUPPORTED")
c.close()
# Only recordings actually referenced by recorder events, in known ring media root.
for label,raw in recordings[:8]:
    p=Path(raw)
    base=Path("/media/comelit/rings")
    try:
        real=p.resolve(strict=True)
        if not real.is_relative_to(base.resolve()) or real.name!="recording.mp4" or not real.is_file():
            print("RECORDING_FILE "+label+" PATH_NOT_ALLOWLISTED");continue
        print("RECORDING_FILE "+label+" bytes="+str(real.stat().st_size))
        probe=shutil.which("ffprobe")
        if not probe:
            print("RECORDING_PROBE "+label+" FFPROBE_UNAVAILABLE");continue
        r=subprocess.run([probe,"-v","error","-select_streams","v:0","-count_frames","-show_entries","stream=codec_name,width,height,nb_read_frames,duration:format=duration","-of","json",str(real)],capture_output=True,timeout=25)
        if r.returncode==0:
            obj=json.loads(r.stdout)
            out={}
            for s in obj.get("streams",[])[:1]:
                for k in ("width","height","nb_read_frames","duration"):
                    if re.fullmatch(r"\d+(?:\.\d+)?",str(s.get(k,""))):out[k]=s[k]
                if s.get("codec_name") in ("h264","hevc","mpeg4","vp8","vp9","av1"):out["codec"]=s["codec_name"]
            print("RECORDING_PROBE "+label+" "+dump(out))
        else:print("RECORDING_PROBE "+label+" FAILED")
    except (OSError,ValueError,subprocess.TimeoutExpired):print("RECORDING_PROBE "+label+" UNAVAILABLE")
# Search only HA configuration text for route indicators; never export contents.
terms=("comelit_ring","comelit_snapshot_updated","comelit_recording_complete","telegram_bot.send_photo","telegram_bot.send_video","telegram_bot.edit_message","telegram_bot.edit_caption","Звонок завершён с ошибкой")
paths=[Path("/config/configuration.yaml"),Path("/config/automations.yaml"),Path("/config/scripts.yaml")]
for d in (Path("/config/packages"),Path("/config/blueprints/automation")):
    if d.is_dir():paths.extend(d.rglob("*.yaml"))
for i,f in enumerate(paths[:300]):
    if not f.is_file() or f.is_symlink() or f.stat().st_size>4*1024*1024:continue
    s=f.read_text(errors="replace")
    matches={t:s.count(t) for t in terms if t in s}
    if matches:
        # Fixed root names only, arbitrary filenames are not exported.
        print("CONFIG_ROUTE "+(f.name if f in paths[:3] else "package_or_blueprint_"+str(i))+" "+dump(matches))
'''
CT=COMMON+r'''
import os,sys,hashlib,subprocess
from pathlib import Path
root=Path("/home/hermes/evidence")
dirs=sorted(p for p in root.glob("P135-BC-2026*") if p.is_dir() and not p.is_symlink())
print("EVIDENCE_SESSIONS="+str(len(dirs)))
for d in dirs[-3:]:
    print("SESSION="+d.name if re.fullmatch(r"P135-BC-[0-9TZ_.-]+",d.name) else "SESSION=redacted_name")
    files=[f for f in d.rglob("*") if f.is_file() and not f.is_symlink()]
    print("FILE_COUNT="+str(len(files)))
    for f in files[:50]:
        if f.suffix not in (".json",".jsonl",".ndjson",".log",".txt",".tsv"):continue
        size=f.stat().st_size
        # Paths may contain identifiers: export ordinal, suffix, size and digest.
        label="file"+str(files.index(f)+1)+f.suffix
        if size>64*1024*1024:
            print("EVIDENCE "+label+" SKIP_SIZE="+str(size));continue
        data=f.read_bytes()
        print("EVIDENCE "+label+" bytes="+str(size)+" sha256="+hashlib.sha256(data).hexdigest())
        if f.suffix not in (".json",".jsonl",".ndjson"):continue
        rows=[]
        try:
            v=json.loads(data)
            rows=v if isinstance(v,list) else [v]
        except (ValueError,UnicodeError):
            for line in data.splitlines()[:20000]:
                try:rows.append(json.loads(line))
                except (ValueError,UnicodeError):continue
        prev=None;transitions=0;last=None
        for row in rows[:20000]:
            if not isinstance(row,dict):continue
            v=project(row)
            if not v:continue
            # retain timestamps only from explicitly known time fields
            stamp=next((safe_value(row.get(k)) for k in ("utc","ts","timestamp","time","time_utc") if safe_value(row.get(k)) is not None),None)
            semantic=transitions_only(v)
            if semantic and semantic!=prev:
                transitions+=1;last={"time":stamp,"data":semantic}
                if transitions<=24:print("OBS "+label+" "+dump(last))
                prev=semantic
        if transitions>24 and last:print("OBS_LAST "+label+" "+dump(last))
        print("OBS_COUNTS "+label+" rows="+str(len(rows))+" transitions="+str(transitions))
# Exact immutable checkout: locate relevant implementation without dumping source.
s=Path("/var/tmp/comelit-p135-local-20261210/p135-qualification.w3k7bmyl/src")
def git(*a):return subprocess.check_output(["git","-C",str(s),*a],text=True,timeout=15).strip()
if git("rev-parse","HEAD")=="07bf3b97e4a78a67533d0500e8fba005f5e5f846" and git("rev-parse","HEAD^{tree}")=="6573c7d4abebfc94d7cb7249e612fe979712dc23":
    print("CANDIDATE_IDENTITY=PASS")
    terms=("Звонок завершён с ошибкой","Показать камеру","listener_stopped_during_call","viewer_lease_expired","P135_RESERVATION_RECOVERY","telegram_bot.send_photo","telegram_bot.send_video","telegram_bot.edit_caption","join_only","media_phase")
    for folder in ("custom_components/comelit","examples","docs/codex-completion"):
        for f in (s/folder).rglob("*"):
            if not f.is_file() or f.is_symlink() or f.suffix not in (".py",".js",".html",".yaml",".yml",".md") or f.stat().st_size>2*1024*1024:continue
            lines=f.read_text(errors="replace").splitlines()
            for term in terms:
                hits=[i+1 for i,line in enumerate(lines) if term in line]
                if hits:print("SOURCE "+str(f.relative_to(s))+" "+term+" lines="+",".join(map(str,hits[:20])))
else:print("CANDIDATE_IDENTITY=NOT_CONFIRMED")
# No termination of processes, only count known temporary observer scripts.
count=0
for d in Path("/proc").iterdir():
    if not d.name.isdigit():continue
    try:
        a=(d/"cmdline").read_bytes().split(b"\0")
        if any(Path(os.fsdecode(x)).name in ("p135_watch.py","physical_acceptance_capture.py","acceptance_gate_watch.py") for x in a if x):count+=1
    except (OSError,ValueError):continue
print("KNOWN_OBSERVER_PROCESS_COUNT="+str(count))
'''
LOG=r'''
import re,sys,subprocess,json
a,b=sys.argv[1:3]
p=subprocess.run(["docker","logs","--since",a,"--until",b,"--timestamps","homeassistant"],capture_output=True,timeout=35)
if p.returncode:print("LOG_READ=UNAVAILABLE");sys.exit(0)
patterns={
"listener_ready":r"Comelit ring listener READY",
"listener_stopped":r"Comelit ring listener stopped",
"watchdog":r"Comelit call-state watchdog",
"guard_pass":r"P135_TRANSPORT_GUARD=PASS",
"guard_blocked":r"P135_TRANSPORT_GUARD=BLOCKED",
"stale_cleared":r"P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED",
"no_stale":r"P135_RESERVATION_RECOVERY=NO_STALE",
"recovery_blocked":r"P135_RESERVATION_RECOVERY=BLOCKED",
"preview_release_unconfirmed":r"Comelit preview RELEASE unconfirmed",
"attached_active":r"Comelit attached inbound media ACTIVE",
"attached_closed":r"Comelit attached inbound media CLOSED",
"listener_stopped_during_call":r"listener_stopped_during_call",
"viewer_lease_expired":r"viewer_lease_expired",
"telegram_error":r"(?:telegram_bot|Telegram).*(?:ERROR|Error|failed|Failed)",
"call_error_caption":r"Звонок завершён с ошибкой",
"scoped_release":r"P128_CALL_RELEASED=\d+",
"remote_release":r"R37_REMOTE_RELEASE_OBSERVED=true",
"stop_closed":r"R58_STOP_CLOSED=true",
}
hits={k:[] for k in patterns}
for line in (p.stdout+p.stderr).decode(errors="replace").splitlines():
    t=re.match(r"^20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z",line)
    for k,pattern in patterns.items():
        if re.search(pattern,line):hits[k].append(t.group() if t else "timestamp_unavailable")
for k,values in hits.items():
    print(k+" count="+str(len(values))+" first="+(values[0] if values else "-")+" last="+(values[-1] if values else "-"))
print("LOG_LINES_SCANNED="+str(len((p.stdout+p.stderr).splitlines())))
'''
if __name__=="__main__":
    for name,code in (("HA",HA),("CT",CT),("LOG",LOG)):compile(code,name,"exec")
    print("PROJECT=Comelit P135; OPERATION=BC_RETROSPECTIVE_READ_ONLY",flush=True)
    section("HA RECORDER AND LOCAL STATE",lambda:qga(["docker","exec","homeassistant","python3","-I","-c",HA,START,END],120))
    # HA OS host may not have Python. Use docker logs on the host and a
    # sanitized projection on Proxmox instead of requiring a host interpreter.
    # Run a fixed grep/count pipeline in the HAOS shell; no raw output.
    shell='''logs=$(docker logs --since "$1" --until "$2" --timestamps homeassistant 2>&1) || { echo LOG_READ_UNAVAILABLE; exit 0; }
for tag in "Comelit ring listener READY" "Comelit ring listener stopped" "Comelit call-state watchdog" "P135_TRANSPORT_GUARD=PASS" "P135_TRANSPORT_GUARD=BLOCKED" "P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED" "P135_RESERVATION_RECOVERY=NO_STALE" "P135_RESERVATION_RECOVERY=BLOCKED" "Comelit preview RELEASE unconfirmed" "Comelit attached inbound media ACTIVE" "Comelit attached inbound media CLOSED" "listener_stopped_during_call" "viewer_lease_expired" "Звонок завершён с ошибкой" "P128_CALL_RELEASED=" "R37_REMOTE_RELEASE_OBSERVED=true" "R58_STOP_CLOSED=true"; do
  printf "%s " "$tag"; printf "%s\n" "$logs" | grep -F "$tag" | awk 'BEGIN{n=0} {n++; if(n==1)first=$1;last=$1} END{printf "count=%d first=%s last=%s\n",n,first,last}'
done'''
    section("HA LOG MARKERS",lambda:qga(["/bin/sh","-c",shell,"p135",START,END]))
    section("CT122 RETAINED EVIDENCE AND SOURCE",lambda:run(["pct","exec","122","--","runuser","-u","hermes","--","python3","-I","-c",CT],120))
    print("\nCOLLECTION_COMPLETE=YES; inspect any SECTION_UNAVAILABLE or missing evidence")
    print("LIVE_ACTIONS=NONE; HA_CONFIG_CHANGED=NO; CANDIDATE_CHANGED=NO")
