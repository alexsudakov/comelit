#!/usr/bin/env python3
"""P136 b45 Test B: bounded read-only observation of one owner-initiated Ring.
No protocol writes, no camera OPEN, no restart, no automatic retry.
Only sanitized counts/state/decoded-media statistics leave HA.
"""
import fcntl, hashlib, json, os, re, sys, urllib.request

def load(ref,path,expected):
    url='https://raw.githubusercontent.com/alexsudakov/comelit/'+ref+'/'+path
    with urllib.request.urlopen(url,timeout=30) as r:
        raw=r.read(1024*1024+1)
    if len(raw)>1024*1024 or hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()!=expected:
        raise RuntimeError('SOURCE_IDENTITY')
    ns={'__name__':'operator_tool'}
    exec(compile(raw,path,'exec'),ns)
    return ns

BODY_B=r'''
import sqlite3, re
from collections import Counter

def events():
    with sqlite3.connect('file:/config/home-assistant_v2.db?mode=ro',uri=True,timeout=3) as db:
        rows=db.execute("""SELECT t.event_type,d.shared_data FROM events e
        JOIN event_types t ON t.event_type_id=e.event_type_id
        LEFT JOIN event_data d ON d.data_id=e.data_id
        WHERE e.time_fired_ts>=? AND t.event_type IN
        ('comelit_ring','comelit_snapshot_updated','comelit_recording_complete','comelit_door_operation')
        ORDER BY e.time_fired_ts,e.event_id LIMIT 2001""",(cfg['since'],)).fetchall()
    need(len(rows)<=2000,'EVENT_LIMIT')
    return [(kind,json.loads(data or '{}')) for kind,data in rows]

def retained(event,rec):
    root=Path('/media/comelit/rings')
    need(isinstance(event,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}',event) is not None,'EVENT_PATH')
    folder=root/event
    p=folder/'recording.mp4'
    snap=folder/'latest.jpg'
    need(all(not x.is_symlink() for x in (root,folder,p,snap)),'MEDIA_SYMLINK')
    need(p.is_file() and 0<p.stat().st_size<=80000000,'RECORDING_FILE')
    need(snap.is_file() and 4<=snap.stat().st_size<=8000000,'SNAPSHOT_FILE')
    need(rec.get('recording_path')==str(p),'RECORDING_PATH')
    b=snap.read_bytes()
    need(b[:2]==b'\xff\xd8' and b[-2:]==b'\xff\xd9','SNAPSHOT_JPEG')
    with av.open(str(p),format='mp4') as container:
        need(len(container.streams.video)>0,'RECORDING_VIDEO')
        stream=container.streams.video[0]
        need(stream.codec_context.name=='h264','RECORDING_CODEC')
        count=0
        for frame in container.decode(stream):
            count+=1
            need(count<=20000,'DECODE_LIMIT')
        seconds=container.duration/1e6 if container.duration else 0
    say('RECORDING_DECODED_FRAMES='+str(count))
    say('RECORDING_FILE_DURATION=%.2f'%seconds)
    need(count>0 and seconds>0,'RECORDING_DECODE')
    need(rec.get('state')=='completed' and rec.get('duration_target_seconds')==20,'RECORDING_INCOMPLETE')
    need(type(rec.get('duration_actual_seconds')) in (int,float) and rec['duration_actual_seconds']>=20 and seconds>=19,'RECORDING_DURATION')
    say('RECORDING=PASS SNAPSHOT_FILE=PASS')

async def observe():
    seen=None; observed=False; attached=False; stable=0
    start=time.monotonic(); deadline=start+45
    last='unknown'; summary=(0,0,0)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4),trust_env=False) as session:
        try:
            while time.monotonic()<deadline:
                s=await snapshot(session)
                c=await state(session,CALL)
                need(s['epoch']==cfg['epoch'],'LISTENER_CHANGED')
                need(s['ready'] and s['runtime'] and s['supervisor'] and s['paused'] is False,'LISTENER_UNREADY')
                need(not s['other_viewer'] and s['conversation'] is False,'UNEXPECTED_CONSUMER')
                last=c['state']
                ev=events()
                rings=[d for k,d in ev if k=='comelit_ring']
                snaps=[d for k,d in ev if k=='comelit_snapshot_updated']
                recs=[d for k,d in ev if k=='comelit_recording_complete']
                summary=(len(rings),len(snaps),len(recs))
                need(not any(k=='comelit_door_operation' for k,d in ev),'DOOR_EVENT')
                need(len(rings)<=1,'DUPLICATE_RING')
                if rings:
                    r=rings[0]
                    need(r.get('door')=='entrance' and not r.get('synthetic'),'UNEXPECTED_RING')
                    event=r.get('event_id')
                    need(isinstance(event,str) and bool(event),'RING_EVENT_ID')
                    if seen is None:
                        seen=event
                        deadline=time.monotonic()+180
                    need(seen==event,'RING_IDENTITY_CHANGED')
                if last=='ringing':
                    a=c['attributes']
                    need(a.get('panel')=='entrance','CALL_PANEL')
                    event=a.get('event_id')
                    need(isinstance(event,str) and bool(event),'CALL_EVENT_ID')
                    if seen is None:
                        seen=event
                        deadline=time.monotonic()+180
                    need(seen==event,'CALL_IDENTITY_CHANGED')
                    observed=True
                    attached=attached or s['call_media'] is True or s['attached'] is True
                else:
                    need(last=='idle','CALL_ERROR_OR_UNEXPECTED_STATE')
                need(s['phase']!='error' and s['recovery'] is False,'MEDIA_OR_RECOVERY_ERROR')
                if seen:
                    need(all(d.get('event_id')==seen for d in snaps+recs),'FOREIGN_MEDIA_EVENT')
                    need(len(recs)<=1,'DUPLICATE_RECORDING_COMPLETE')
                    if recs:
                        need(recs[0].get('state')=='completed','RECORDING_NOT_COMPLETED')
                    stable=stable+1 if observed and idle(s) else 0
                    if stable>=3 and len(rings)==1 and len(recs)==1 and len(snaps)>0:
                        need(attached,'ATTACHED_MEDIA_NOT_OBSERVED')
                        retained(seen,recs[0])
                        say('CALL_RINGING_OBSERVED=YES')
                        say('ATTACHED_MEDIA_OBSERVED=YES')
                        say('CALL_IDLE_SAME_LISTENER=PASS')
                        say('RESERVATION=ABSENT')
                        say('RESULT=PASS')
                        return
                await asyncio.sleep(1)
            raise Hold('RING_NOT_OBSERVED' if seen is None else 'TERMINAL_OR_MEDIA_EVIDENCE_INCOMPLETE')
        finally:
            say('RING_EVENTS=%d SNAPSHOT_EVENTS=%d RECORDING_EVENTS=%d'%summary)
            say('LAST_CALL_STATE='+last if last in ('idle','ringing','error','unknown','unavailable','answering','in_call','ending') else 'LAST_CALL_STATE=OTHER')
try:
    asyncio.run(asyncio.wait_for(observe(),timeout=235))
except Exception as exc:
    say('RESULT=HOLD')
    say('REASON='+str(exc) if isinstance(exc,Hold) else 'REASON='+type(exc).__name__)
'''

def main():
    if os.geteuid()!=0: raise RuntimeError('ROOT_REQUIRED')
    i=load('b565796f9a00373604b7a4da60b308b0f1d69573','ops/comelit-p136-b45-install.py','04263bf4f2b7c2c756ded403c93d11c54c10b5e1')
    t=load('569aea7cdec211fffe8fa08693caf321208b47a0','ops/comelit_live_test_a.py','44ba75b53a9c0bc6beb6251c41f36aebac615ef8')
    prefix,sep,_=t['BODY'].partition('async def sign_path(session):')
    if not sep: raise RuntimeError('TOOL_BODY')
    observer=prefix+BODY_B
    compile(observer,'<test-b-observer>','exec')
    loader='import sys,json;token=sys.stdin.readline().strip();cfg=json.loads(sys.stdin.readline());headers={"Authorization":"Bearer "+token};exec(sys.stdin.read())'
    with open('/run/lock/comelit-live-test-a.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        marker='/root/.comelit-p136-b45-test-b-armed'
        if os.path.lexists(marker): raise RuntimeError('TEST_B_ALREADY_ARMED')
        i['conflict_gate']()
        expected=i['tree']('088918656d22647b743c8fcd2427153fde382453')
        token=t['read_token']()
        ro=dict(t); ro['BODY']=prefix+i['RUNTIME']
        result=i['runtime'](ro,token,'post','1.7.32b45',expected).splitlines()
        epochs=[v[6:] for v in result if re.fullmatch(r'EPOCH=[0-9a-f]{64}',v)]
        if 'RESULT=PASS' not in result or len(epochs)!=1: raise RuntimeError('PRE_RUNTIME_HOLD')
        since=float(i['qga'](['docker','exec','homeassistant','python3','-I','-B','-c','import time;print(time.time())']))
        # Validate recorder schema before inviting the physical action.
        dry=prefix+BODY_B.split('async def observe():',1)[0]+"\nprint('RECORDER_READY' if not events() else 'EVENTS_ALREADY_PRESENT')\n"
        cfg={'since':since,'epoch':epochs[0]}
        def payload(code): return (token+'\n'+json.dumps(cfg)+'\n'+code).encode()
        cmd=['docker','exec','-i','homeassistant','python3','-I','-B','-c',loader]
        if i['qga'](cmd,payload(dry),timeout=25)!='RECORDER_READY': raise RuntimeError('RECORDER_PREFLIGHT')
        fd=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'w') as f:
            f.write(str(since)+'\n'); f.flush(); os.fsync(f.fileno())
        print('B45_READ_ONLY_PREFLIGHT=PASS',flush=True)
        print('TEST_B_ARMED=YES PRESS_ENTRANCE_RING_ONCE_NOW',flush=True)
        out=i['qga'](cmd,payload(observer),timeout=250)
        print(out,flush=True)
        if 'RESULT=PASS' not in out.splitlines(): raise RuntimeError('OBSERVER_HOLD')
        print('TEST_B_BACKEND=PASS OWNER_TELEGRAM_OBSERVATION_REQUIRED',flush=True)

if __name__=='__main__':
    os.umask(0o077)
    try: main()
    except Exception as exc:
        print('TEST_B=HOLD')
        print('REASON='+str(exc) if type(exc) is RuntimeError else 'REASON='+type(exc).__name__)
        sys.exit(1)
    finally:
        print('MEDIA_OPEN_REQUESTS=0 SCRIPT_RING_ACTIONS=0 DOOR_GATE_ACTIONS=0 HA_MUTATION=NO P137=NOT_STARTED')
