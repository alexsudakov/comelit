#!/usr/bin/env python3
"""Comelit owner-authorized live Test A, run on Proxmox root@ha.

NOT an offline VERIFY command. Two explicit ordinary HA WebCodecs opens,
30 seconds decoded video each; no Ring, Door/Gate, recovery or restart.
Secrets are read from root-only CT122 storage via a captured subprocess,
sent to HA through QGA stdin, and never included in reports or arguments.
Require exact installed release/native pins supplied by the operator.
Historical b44 evidence (2026-12-13): A1 768 units/767 frames, A2
770/770; both terminal idle, same helper, reservation absent, summaries
errors=0 reason=client_close. A2 summary arrived after initial readback.
This revision waits for server completion before advancing; not yet live
qualified. A HOLD never retries or grants another live OPEN.
"""
import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time

TOKEN_PATH = "/root/.config/comelit-live-verify/ha.token"

BODY = r'''
import asyncio, hashlib, json, os, struct, time, sys
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import aiohttp
import av

ROOT = Path("/config/custom_components/comelit")
MARKER = Path("/config/.storage/comelit.media-reservation")
GUARD = Path(str(MARKER)+".guard")
BASE = "http://127.0.0.1:8123"
CAM = "camera.comelit_entrance"
CALL = "sensor.comelit_call_state"
LISTENER = "sensor.comelit_listener_status"
ENDPOINT = "/api/comelit/entrance/"+CAM+"/webcodecs"
PHASE = "INIT"
OPEN_REQUESTS = 0

class Hold(Exception):
    pass

def need(ok, reason):
    if not ok:
        raise Hold(reason)

def say(s):
    print(s, flush=True)

def helper():
    found = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            comm = (p/"comm").read_text().strip()
            if comm not in ("comelit-v4","comelit-media"):
                continue
            exe = os.readlink(p/"exe")
            ticks = (p/"stat").read_text().rsplit(")",1)[1].split()[19]
            found.append((p.name,comm,exe,ticks))
        except (FileNotFoundError, ProcessLookupError):
            continue
    need(len(found)==1,"HELPER_COUNT")
    need(found[0][1]=="comelit-v4","HELPER_KIND")
    need(found[0][2]==str(ROOT/"native/comelit-v4"),"HELPER_PATH")
    return found[0]

async def state(session, entity):
    async with session.get(BASE+"/api/states/"+entity,
                           headers=headers, allow_redirects=False) as r:
        need(r.status==200,"HA_STATE_HTTP_"+str(r.status))
        obj = await r.json()
        need(obj.get("entity_id")==entity,"ENTITY_IDENTITY")
        return obj

async def snapshot(session):
    l = (await state(session,LISTENER))["attributes"]
    call = await state(session,CALL)
    c = call["attributes"]
    m = (await state(session,CAM))["attributes"]
    need(type(l.get("reconnect_count")) is int,"RECONNECT_COUNTER")
    epoch = hashlib.sha256(json.dumps([
        helper(),l["reconnect_count"]
    ]).encode()).hexdigest()
    return {
        "ready":l.get("listener_ready") is True,
        "runtime":l.get("runtime_running") is True,
        "supervisor":l.get("supervisor_running") is True,
        "paused":l.get("media_paused"),
        "call":call["state"],
        "call_media":c.get("media_attached"),
        "conversation":c.get("conversation_active"),
        "phase":m.get("media_phase"),
        "active":m.get("media_active"),
        "attached":m.get("attached_media_active"),
        "forwarding":m.get("video_forwarding"),
        "other_viewer":m.get("camera_view_owner") is not None,
        "recovery":m.get("media_recovery_admitted"),
        "rtp":m.get("video_packet_count"),
        "marker":os.path.lexists(MARKER),
        "epoch":epoch
    }

def idle(s):
    return (
        s["ready"] and s["runtime"] and s["supervisor"]
        and s["paused"] is False
        and s["call"]=="idle"
        and s["call_media"] is False
        and s["conversation"] is False
        and s["phase"]=="inactive"
        and s["active"] is False
        and s["attached"] is False
        and s["forwarding"] is False
        and not s["other_viewer"]
        and not s["recovery"]
        and not s["marker"]
    )

async def sign_path(session):
    async with session.ws_connect(BASE+"/api/websocket") as ws:
        msg = await ws.receive_json(timeout=8)
        need(msg.get("type")=="auth_required","AUTH_REQUIRED")
        await ws.send_json({"type":"auth","access_token":token})
        msg = await ws.receive_json(timeout=8)
        need(msg.get("type")=="auth_ok","HA_WS_AUTH")
        await ws.send_json({"id":1,"type":"auth/sign_path",
                            "path":ENDPOINT,"expires":60})
        result = await ws.receive_json(timeout=8)
        need(result.get("id")==1,"SIGN_PATH_ID")
        need(result.get("success") is True,"SIGN_PATH_FAILED")
        path = result["result"]["path"]
        p = urlsplit(path)
        need(not p.scheme and not p.netloc and p.path==ENDPOINT
             and not p.fragment and set(parse_qs(p.query))=={"authSig"},
             "SIGNED_PATH_INVALID")
        return path

async def wait_terminal(session, epoch):
    deadline = time.monotonic()+40
    stable = 0
    while time.monotonic()<deadline:
        s = await snapshot(session)
        need(s["epoch"]==epoch,"LISTENER_CHANGED")
        need(s["call"]=="idle","UNEXPECTED_CALL")
        need(s["phase"]!="error","MEDIA_TEARDOWN_ERROR")
        stable = stable+1 if idle(s) else 0
        if stable>=3:
            return
        await asyncio.sleep(1)
    raise Hold("TERMINAL_NOT_CONFIRMED")

async def main():
    global PHASE, OPEN_REQUESTS
    PHASE = "VERSION_CHECK"
    need(json.loads((ROOT/"manifest.json").read_text())["version"]==cfg["version"],"VERSION")
    for name,key in (("comelit-v4","v4_sha"),("comelit-media","media_sha")):
        need(hashlib.sha256((ROOT/"native"/name).read_bytes()).hexdigest()==cfg[key],"NATIVE_HASH")
    need(GUARD.is_file() and not GUARD.is_symlink(),"GUARD_MISSING")
    need(GUARD.stat().st_size==0,"GUARD_KIND")
    PHASE = "AUTH_PREFLIGHT"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10),
                                     trust_env=False) as session:
        initial = await snapshot(session)
        need(idle(initial),"BASELINE_NOT_IDLE")
        epoch = initial["epoch"]
        if cfg["epoch"]:
            need(epoch==cfg["epoch"],"LISTENER_CHANGED_BETWEEN_TESTS")
        if cfg["mode"]=="check":
            say("BASELINE=PASS")
            say("EPOCH="+epoch)
            return
        signed = await sign_path(session)
        say("USER_AUTH=PASS")
        say("SIGNED_PATH=PASS")
        current = await snapshot(session)
        need(idle(current),"ADMISSION_DRIFT")
        need(current["epoch"]==epoch,"LISTENER_DRIFT")
        say("BASELINE=PASS")
        decoder = av.CodecContext.create("h264","r")
        units = frames = keys = changed = prev_seq = 0
        previous_image = first_frame = last_frame = None
        active_seen = hello = False
        rtp_max = last_check = max_gap = 0
        PHASE = "OPEN"
        async with session.ws_connect(BASE+signed,origin=BASE,
                                     max_msg_size=2*1024*1024,
                                     heartbeat=20) as ws:
            OPEN_REQUESTS += 1
            await ws.send_json({"type":"webcodecs","value":"h264"})
            started = time.monotonic()
            PHASE = "RECEIVE"
            try:
                while True:
                    now = time.monotonic()
                    if first_frame is not None:
                        need(now-last_frame<5,"VIDEO_STALLED")
                        if now-first_frame>=30:
                            break
                    else:
                        need(now-started<45,"VIDEO_START_TIMEOUT")
                    if now-last_check>=2:
                        s = await snapshot(session)
                        need(s["epoch"]==epoch,"LISTENER_CHANGED")
                        need(s["call"]=="idle","UNEXPECTED_RING")
                        need(s["ready"] and not s["paused"],"LISTENER_NOT_READY")
                        need(s["phase"]!="error","MEDIA_ERROR")
                        need(s["attached"] is False,"ATTACHED_CONFLICT")
                        need(not s["other_viewer"],"VIEWER_CONFLICT")
                        if s["active"] is True and s["marker"]:
                            active_seen = True
                        if type(s["rtp"]) is int:
                            rtp_max = max(rtp_max,s["rtp"])
                        last_check = now
                    try:
                        msg = await ws.receive(timeout=2)
                    except asyncio.TimeoutError:
                        continue
                    if msg.type==aiohttp.WSMsgType.TEXT:
                        obj = json.loads(msg.data)
                        kind = obj.get("type")
                        need(kind not in ("error","eos"),"SERVER_TERMINAL")
                        if kind=="hello":
                            need(not hello,"DUPLICATE_HELLO")
                            need(obj.get("protocol")==2,"PROTOCOL")
                            need(obj.get("entity_id")==CAM,"CAMERA")
                            need(obj.get("source_kind")=="comelit_entrance_rtp","WRONG_SOURCE")
                            need(obj.get("zero_transcode") is True,"TRANSCODE")
                            hello = True
                        continue
                    need(msg.type==aiohttp.WSMsgType.BINARY,"UNEXPECTED_WS_CLOSE")
                    need(hello,"FRAME_BEFORE_HELLO")
                    data = msg.data
                    need(len(data)>=36,"FRAME_HEADER")
                    ver,flags,reserved,seq,pts,source_us,send_us,size = struct.unpack(">BBHIQQQI",data[:36])
                    need(ver==2 and reserved==0,"FRAME_PROTOCOL")
                    need(not flags & ~7,"FRAME_FLAGS")
                    need(bool(flags & 1)!=bool(flags & 2),"FRAME_TYPE")
                    need(seq==prev_seq+1,"SEQUENCE_GAP")
                    need(0<size<=1024*1024,"FRAME_SIZE")
                    need(len(data)==36+size,"FRAME_LENGTH")
                    prev_seq = seq
                    units += 1
                    if flags & 1:
                        keys += 1
                    if keys==0:
                        continue
                    for frame in decoder.decode(av.Packet(data[36:])):
                        t = time.monotonic()
                        if first_frame is None:
                            first_frame = t
                        else:
                            max_gap = max(max_gap,t-last_frame)
                        last_frame = t
                        frames += 1
                        tiny = frame.reformat(width=32,height=24,format="gray")
                        plane = tiny.planes[0]
                        buf = bytes(plane)
                        pixels = b"".join(buf[i*plane.line_size:i*plane.line_size+32] for i in range(24))
                        digest = hashlib.sha256(pixels).digest()
                        if previous_image is not None and digest!=previous_image:
                            changed += 1
                        previous_image = digest
                need(active_seen,"ACTIVE_OWNER_NOT_OBSERVED")
                need(keys>0 and frames>=30,"DECODE_INSUFFICIENT")
                need(first_frame is not None and last_frame-first_frame>=25,"VIDEO_DURATION")
                need(max_gap<5,"VIDEO_GAP")
                need(changed>=2,"PIXEL_VARIATION_NOT_PROVEN")
                say("VIDEO=PASS units=%d frames=%d keyframes=%d changed=%d rtp_max=%d duration=%.1f max_gap=%.2f" % (
                    units,frames,keys,changed,rtp_max,last_frame-first_frame,max_gap))
            finally:
                await asyncio.wait_for(ws.close(),timeout=6)
        PHASE = "TERMINAL"
        await wait_terminal(session,epoch)
        say("TERMINAL=PASS")
        say("SAME_LISTENER=YES")
        say("RESERVATION=ABSENT")
        say("CALL=IDLE")
        say("EPOCH="+epoch)

async def bounded():
    async with asyncio.timeout(150):
        await main()

try:
    asyncio.run(bounded())
    say("CLIENT_RESULT=PASS")
except Exception as exc:
    say("CLIENT_RESULT=HOLD")
    say("FAILED_PHASE="+PHASE)
    if isinstance(exc,Hold):
        say("REASON="+str(exc))
    elif isinstance(exc,aiohttp.WSServerHandshakeError):
        say("REASON=WS_HANDSHAKE_HTTP_"+str(exc.status))
    else:
        say("REASON="+type(exc).__name__)
finally:
    say("OPEN_REQUESTS="+str(OPEN_REQUESTS))
'''

LOGSCAN = r'''
log=$(docker logs --since "$1" homeassistant 2>&1) || exit 1
printf '%s\n' "$log" | grep -oE \
'COMELIT_MINIAPP_WEBCODECS_SUMMARY entity=camera\.comelit_entrance units=[0-9]+ keyframes=[0-9]+ bytes=[0-9]+ errors=[0-9]+ reason=[a-z_]+' || true
for tag in \
    "COMELIT_MINIAPP_WEBCODECS entity=camera.comelit_entrance event=session_open " \
    "COMELIT_MINIAPP_WEBCODECS entity=camera.comelit_entrance event=session_close " \
    "P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED" \
    "Comelit preview RELEASE unconfirmed"
do
    n=$(printf '%s\n' "$log" | grep -Fc "$tag" || true)
    printf '%s count=%s\n' "$tag" "$n"
done
'''

READ_TOKEN = r'''
import os,stat,sys
p=sys.argv[1]
d=os.lstat(os.path.dirname(p))
assert stat.S_ISDIR(d.st_mode) and d.st_uid==0 and stat.S_IMODE(d.st_mode)==0o700
fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
with os.fdopen(fd,"rb") as f:
    s=os.fstat(f.fileno())
    assert stat.S_ISREG(s.st_mode) and s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o600 and s.st_nlink==1
    data=f.read(8193)
assert 0<len(data)<=8192
sys.stdout.buffer.write(data)
'''

def need(ok,reason):
    if not ok:
        raise RuntimeError(reason)

def qga(args,data=None,timeout=30):
    cmd=["qm","guest","exec","100","--timeout",str(timeout)]
    if data is not None:
        cmd+=["--pass-stdin","1"]
    cmd+=["--",*args]
    p=subprocess.run(cmd,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout+30)
    need(p.returncode==0,"QGA_FAILED")
    r=json.loads(p.stdout)
    need(r.get("exited") and r.get("exitcode")==0,"GUEST_COMMAND_FAILED")
    need(not r.get("out-truncated") and not r.get("err-truncated"),"OUTPUT_TRUNCATED")
    return r.get("out-data","").strip()

def read_token():
    p=subprocess.run(["pct","exec","122","--","python3","-I","-B","-c",READ_TOKEN,TOKEN_PATH],
                     stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=20)
    need(p.returncode==0,"TOKEN_FILE_UNAVAILABLE")
    token=p.stdout.strip().decode("ascii")
    need(0<len(token)<=8192 and re.fullmatch(r"[A-Za-z0-9_.-]+",token) is not None,"TOKEN_FORMAT")
    return token

def client(token,cfg):
    loader=("import sys,json;"
            "token=sys.stdin.readline().strip();"
            "cfg=json.loads(sys.stdin.readline());"
            "headers={'Authorization':'Bearer '+token};"
            "exec(sys.stdin.read())")
    payload=(token+"\n"+json.dumps(cfg,separators=(",",":"))+"\n"+BODY).encode()
    return qga(["docker","exec","-i","homeassistant","python3","-I","-B","-c",loader],
               data=payload,timeout=170)

def parse_logs(logs,units,keys):
    summaries=re.findall(r"COMELIT_MINIAPP_WEBCODECS_SUMMARY entity=camera\.comelit_entrance units=(\d+) keyframes=(\d+) bytes=(\d+) errors=(\d+) reason=([a-z_]+)",logs)
    counts={}
    for line in logs.splitlines():
        if " count=" in line:
            k,v=line.rsplit(" count=",1)
            need(k not in counts and v.isdecimal(),"LOG_COUNTS")
            counts[k]=int(v)
    prefix="COMELIT_MINIAPP_WEBCODECS entity=camera.comelit_entrance event="
    opened=counts.get(prefix+"session_open ")
    closed=counts.get(prefix+"session_close ")
    stale=counts.get("P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED")
    uncertain=counts.get("Comelit preview RELEASE unconfirmed")
    need(opened==1 and closed in (0,1) and stale==0 and uncertain==0 and len(summaries)<=1,"SERVER_EVIDENCE_CONFLICT")
    if summaries:
        u,k,b,e,reason=summaries[0]
        need(int(u)==units and int(k)==keys and int(b)>0 and int(e)==0 and reason=="client_close","SERVER_SUMMARY_MISMATCH")
    return len(summaries)==1 and closed==1

def show_client(result,opens):
    lines=result.splitlines()
    for line in lines:
        if not line.startswith("EPOCH="):
            print(line,flush=True)
    need("CLIENT_RESULT=PASS" in lines and "OPEN_REQUESTS="+str(opens) in lines,"CLIENT_HOLD")
    epochs=[x.split("=",1)[1] for x in lines if x.startswith("EPOCH=")]
    need(len(epochs)==1 and re.fullmatch(r"[a-f0-9]{64}",epochs[0]) is not None,"EPOCH_MISSING")
    return epochs[0]

def run(args):
    need(os.geteuid()==0,"ROOT_REQUIRED")
    # Local operator serialization only. Does not grant media admission.
    with open("/run/lock/comelit-live-test-a.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        token=read_token()
        cfg={"version":args.version,"v4_sha":args.v4_sha,"media_sha":args.media_sha,"epoch":"","mode":"check"}
        cfg["epoch"]=show_client(client(token,cfg),0)
        if args.preflight:
            print("PREFLIGHT=PASS MEDIA_OPEN_REQUESTS=0")
            return
        for number in (1,2):
            print("=== A%d ==="%number,flush=True)
            since=qga(["date","-u","+%Y-%m-%dT%H:%M:%SZ"])
            print("START_UTC="+since,flush=True)
            cfg["mode"]="live"
            result=client(token,cfg)
            epoch=show_client(result,1)
            need(epoch==cfg["epoch"] and "TERMINAL=PASS" in result.splitlines(),"TERMINAL_OR_EPOCH")
            match=re.search(r"^VIDEO=PASS units=(\d+) frames=\d+ keyframes=(\d+) ",result,re.M)
            need(match is not None,"VIDEO_EVIDENCE")
            units,keys=map(int,match.groups())
            deadline=time.monotonic()+30
            while True:
                logs=qga(["/bin/sh","-eu","-c",LOGSCAN,"live-a",since])
                if parse_logs(logs,units,keys):
                    break
                need(time.monotonic()<deadline,"SERVER_SUMMARY_TIMEOUT")
                time.sleep(2)
            print("=== SERVER EVIDENCE ===\n"+logs,flush=True)
            cfg["mode"]="check"
            need(show_client(client(token,cfg),0)==epoch,"POST_SUMMARY_EPOCH")
            # No extra OPEN: read back the same time window after idle check.
            logs=qga(["/bin/sh","-eu","-c",LOGSCAN,"live-a",since])
            need(parse_logs(logs,units,keys),"FINAL_SERVER_EVIDENCE")
            print("A%d=PASS"%number,flush=True)
            if number==1:
                time.sleep(3)
        print("TEST_A=PASS COMPLETED_PREVIEWS=2 RECONNECT_DELTA=0")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight",action="store_true")
    mode.add_argument("--execute-live",action="store_true")
    p.add_argument("--version",required=True)
    p.add_argument("--v4-sha",required=True)
    p.add_argument("--media-sha",required=True)
    args=p.parse_args()
    try:
        need(re.fullmatch(r"[0-9A-Za-z.]+",args.version) is not None,"VERSION_FORMAT")
        for value in (args.v4_sha,args.media_sha):
            need(re.fullmatch(r"[0-9a-f]{64}",value) is not None,"PIN_FORMAT")
        run(args)
    except Exception as exc:
        print("TEST_A=HOLD")
        print("REASON="+(str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__))
        print("DO_NOT_REPEAT_AUTOMATICALLY=YES")
        return 1
    finally:
        print("RING_ACTIONS=0 DOOR_GATE_ACTIONS=0 MANUAL_RESERVATION_CHANGES=0")
    return 0

if __name__=="__main__":
    sys.exit(main())
