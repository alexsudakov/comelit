#!/usr/bin/env python3
"""P136 b45 D2a: read-only observation of one owner-operated Mini App preview.
No camera OPEN, Ring, app_exit command, restart, or recovery by this tool.
"""
import fcntl, hashlib, json, os, re, sys, time, urllib.request

def load(ref,path,expected):
    url='https://raw.githubusercontent.com/alexsudakov/comelit/'+ref+'/'+path
    with urllib.request.urlopen(url,timeout=30) as r:
        raw=r.read(1024*1024+1)
    if len(raw)>1024*1024 or hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()!=expected:
        raise RuntimeError('SOURCE_IDENTITY')
    ns={'__name__':'operator_tool'}
    exec(compile(raw,path,'exec'),ns)
    return ns

BODY_D2A=r'''
async def observe():
    first=None; last_rtp=None; changes=0; stable=0; max_rtp=0
    start=time.monotonic(); deadline=start+120
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4),trust_env=False) as session:
        while time.monotonic()<deadline:
            s=await snapshot(session)
            need(s['epoch']==cfg['epoch'],'LISTENER_CHANGED')
            need(s['call']=='idle' and s['call_media'] is False and s['conversation'] is False,'UNEXPECTED_CALL')
            need(s['ready'] and s['runtime'] and s['supervisor'] and s['paused'] is False,'LISTENER_UNREADY')
            need(s['attached'] is False and s['phase']!='error' and s['recovery'] is False,'OWNERSHIP_OR_RECOVERY_ERROR')
            if first is None and s['active'] is True and s['marker'] is True:
                first=time.monotonic()
            if first is not None:
                if s['active'] is True and s['marker'] is True:
                    n=s['rtp']
                    if type(n) is int and n>=0:
                        if last_rtp is not None and n>last_rtp: changes+=1
                        last_rtp=n
                        max_rtp=max(max_rtp,n)
                stable=stable+1 if idle(s) else 0
                if stable>=3:
                    need(changes>=2 and max_rtp>0,'RTP_PROGRESS_MISSING')
                    say('ACTIVE_PREVIEW_OBSERVED=YES')
                    say('RTP_GROWTH_SAMPLES='+str(changes))
                    say('RTP_MAX='+str(max_rtp))
                    say('IDLE_TERMINAL=PASS SAME_LISTENER=YES RESERVATION=ABSENT')
                    say('RESULT=PASS')
                    return
            await asyncio.sleep(0.7)
    raise Hold('PREVIEW_NOT_OBSERVED' if first is None else 'TERMINAL_NOT_CONFIRMED')
try:
    asyncio.run(asyncio.wait_for(observe(),timeout=135))
except Exception as exc:
    say('RESULT=HOLD')
    say('REASON='+str(exc) if isinstance(exc,Hold) else 'REASON='+type(exc).__name__)
'''

def need(ok,reason):
    if not ok: raise RuntimeError(reason)

def main():
    need(os.geteuid()==0,'ROOT_REQUIRED')
    i=load('b565796f9a00373604b7a4da60b308b0f1d69573','ops/comelit-p136-b45-install.py','04263bf4f2b7c2c756ded403c93d11c54c10b5e1')
    t=load('569aea7cdec211fffe8fa08693caf321208b47a0','ops/comelit_live_test_a.py','44ba75b53a9c0bc6beb6251c41f36aebac615ef8')
    prefix,sep,_=t['BODY'].partition('async def sign_path(session):')
    need(bool(sep),'TOOL_BODY')
    observer=prefix+BODY_D2A
    compile(observer,'<d2a-observer>','exec')
    loader='import sys,json;token=sys.stdin.readline().strip();cfg=json.loads(sys.stdin.readline());headers={"Authorization":"Bearer "+token};exec(sys.stdin.read())'
    with open('/run/lock/comelit-live-test-a.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        marker='/root/.comelit-p136-b45-test-d2a-armed'
        need(not os.path.lexists(marker),'D2A_ALREADY_ARMED')
        i['conflict_gate']()
        expected=i['tree']('088918656d22647b743c8fcd2427153fde382453')
        token=t['read_token']()
        ro=dict(t); ro['BODY']=prefix+i['RUNTIME']
        result=i['runtime'](ro,token,'post','1.7.32b45',expected).splitlines()
        epochs=[v[6:] for v in result if re.fullmatch(r'EPOCH=[0-9a-f]{64}',v)]
        need('RESULT=PASS' in result and len(epochs)==1,'PRE_RUNTIME_HOLD')
        cfg={'epoch':epochs[0]}
        since=i['qga'](['date','-u','+%Y-%m-%dT%H:%M:%SZ'])
        need(re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ',since) is not None,'TIME_FORMAT')
        fd=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'w') as f:
            f.write(since+'\n'); f.flush(); os.fsync(f.fileno())
        print('B45_READ_ONLY_PREFLIGHT=PASS',flush=True)
        print('START_UTC='+since,flush=True)
        print('D2A_ARMED=YES OPEN_MINIAPP_PREVIEW_ONCE_NOW',flush=True)
        payload=(token+'\n'+json.dumps(cfg)+'\n'+observer).encode()
        out=i['qga'](['docker','exec','-i','homeassistant','python3','-I','-B','-c',loader],payload,timeout=150)
        print(out,flush=True)
        need('RESULT=PASS' in out.splitlines(),'OBSERVER_HOLD')
        logscan=t['LOGSCAN']+r'''
n=$(printf '%s\n' "$log" | grep -Fc 'Comelit explicit app exit unconfirmed' || true)
printf '%s count=%s\n' 'Comelit explicit app exit unconfirmed' "$n"
'''
        deadline=time.monotonic()+30
        while True:
            logs=i['qga'](['/bin/sh','-eu','-c',logscan,'d2a',since])
            print_ready=re.findall(r'^COMELIT_MINIAPP_WEBCODECS_SUMMARY entity=camera\.comelit_entrance units=(\d+) keyframes=(\d+) bytes=(\d+) errors=(\d+) reason=([a-z_]+)$',logs,re.M)
            need(len(print_ready)<=1,'MULTIPLE_SUMMARIES')
            need('Comelit explicit app exit unconfirmed count=0' in logs.splitlines(),'APP_EXIT_UNCONFIRMED')
            if print_ready:
                u,k,b,e,reason=print_ready[0]
                print(logs,flush=True)
                need(int(u)>0 and int(k)>0 and int(b)>0 and int(e)==0 and reason=='client_close','SERVER_SUMMARY_HOLD')
                if t['parse_logs'](logs,int(u),int(k)): break
            need(time.monotonic()<deadline,'SERVER_SUMMARY_TIMEOUT')
            time.sleep(2)
        final=i['runtime'](ro,token,'post','1.7.32b45',expected).splitlines()
        need('RESULT=PASS' in final and 'EPOCH='+epochs[0] in final,'FINAL_RUNTIME_HOLD')
        # Recorder is supplementary: do not infer a native call ID.
        eventcheck=prefix+r'''
import sqlite3
from datetime import datetime
with sqlite3.connect('file:/config/home-assistant_v2.db?mode=ro',uri=True,timeout=3) as db:
    count=db.execute("SELECT count(*) FROM events e JOIN event_types t ON t.event_type_id=e.event_type_id WHERE e.time_fired_ts>=? AND t.event_type IN ('comelit_ring','comelit_door_operation')",(datetime.fromisoformat(cfg['since']).timestamp(),)).fetchone()[0]
print('RECORDED_RING_OR_DOOR_EVENTS='+str(count))
'''
        cfg['since']=since
        payload=(token+'\n'+json.dumps(cfg)+'\n'+eventcheck).encode()
        check=i['qga'](['docker','exec','-i','homeassistant','python3','-I','-B','-c',loader],payload,timeout=25)
        print(check,flush=True)
        need(check=='RECORDED_RING_OR_DOOR_EVENTS=0','UNEXPECTED_RECORDED_EVENT')
        print('D2A_BACKEND=PASS OWNER_EXPLICIT_CLOSE_OBSERVATION_REQUIRED',flush=True)

if __name__=='__main__':
    os.umask(0o077)
    try: main()
    except Exception as exc:
        print('D2A=HOLD')
        print('REASON='+str(exc) if type(exc) is RuntimeError else 'REASON='+type(exc).__name__)
        sys.exit(1)
    finally:
        print('SCRIPT_MEDIA_OPEN_REQUESTS=0 SCRIPT_RING_ACTIONS=0 DOOR_GATE_ACTIONS=0 HA_MUTATION=NO P137=NOT_STARTED')
