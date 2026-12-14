#!/usr/bin/env python3
"""P136 b45 fresh preflight only. No arming, media OPEN, Ring or HA mutation."""
import fcntl, hashlib, json, os, re, sys, urllib.request

def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)

def load(ref, path, expected):
    url = 'https://raw.githubusercontent.com/alexsudakov/comelit/'+ref+'/'+path
    with urllib.request.urlopen(url, timeout=30) as response:
        raw = response.read(1024*1024+1)
    require(len(raw)<=1024*1024 and hashlib.sha1(
        b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()==expected,
        'SOURCE_IDENTITY')
    ns = {'__name__':'operator_tool'}
    exec(compile(raw,path,'exec'),ns)
    return ns

BODY = r'''
import sqlite3, re
from datetime import datetime, timezone

async def preflight():
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4),trust_env=False) as session:
        s=await snapshot(session)
        need(idle(s) and s['recovery'] is False and s['epoch']==cfg['epoch'],'BASELINE_DRIFT')
        l=(await state(session,LISTENER))['attributes']
        need(l.get('attached_stop_recovery_required') is False and l.get('last_error') is None,'LISTENER_UNCERTAIN')
        now=time.time()
        say('BASELINE=IDLE_READY_NO_OWNER_NO_RESERVATION')
        say('RECONNECT_COUNT='+str(l['reconnect_count']))
        say('RTP_COUNTER='+str(s['rtp']) if type(s['rtp']) is int else 'RTP_COUNTER=NA')
        ready=datetime.fromisoformat(l['last_ready']).timestamp()
        need(0<=now-ready,'LISTENER_CLOCK')
        say('LISTENER_READY_AGE_SECONDS='+str(int(now-ready)))
        start=datetime(2026,12,14,12,45,53,tzinfo=timezone.utc).timestamp()
        end=datetime(2026,12,14,12,49,0,tzinfo=timezone.utc).timestamp()
        need(now>=end,'D2A_WINDOW_NOT_COMPLETE')
        query="""SELECT count(*) FROM events e JOIN event_types t ON t.event_type_id=e.event_type_id
                 WHERE t.event_type=? AND e.time_fired_ts>=? AND e.time_fired_ts<?"""
        kinds=('comelit_ring','comelit_snapshot_updated','comelit_recording_complete','comelit_door_operation')
        with sqlite3.connect('file:/config/home-assistant_v2.db?mode=ro',uri=True,timeout=3) as db:
            db.execute('SELECT e.event_id,d.shared_data FROM events e LEFT JOIN event_data d ON d.data_id=e.data_id LIMIT 0')
            need(db.execute('SELECT 1 FROM states WHERE last_updated_ts>=? LIMIT 1',(now-300,)).fetchone() is not None,'RECORDER_RECENT_ACTIVITY_MISSING')
            history=[db.execute(query,(k,now-7*86400,now)).fetchone()[0] for k in kinds]
            d2a=[db.execute(query,(k,start,end)).fetchone()[0] for k in kinds]
            covered=db.execute('SELECT 1 FROM states WHERE last_updated_ts>=? AND last_updated_ts<? LIMIT 1',(start,end)).fetchone() is not None
        say('RECORDER_RECENT_ACTIVITY=YES')
        for k,n in zip(kinds,history):
            say('HISTORY_7D_'+k.upper()+'='+str(n))
        say('D2A_RECORDER_WINDOW_ACTIVITY='+('YES' if covered else 'NOT_OBSERVED'))
        say('D2A_RECORDED_RING='+str(d2a[0])+' SNAPSHOT='+str(d2a[1])+' RECORDING='+str(d2a[2])+' DOOR='+str(d2a[3]))
        need(covered,'D2A_RECORDER_COVERAGE_UNKNOWN')
        need(not any(d2a),'D2A_UNEXPECTED_RECORDED_EVENT')
        need(all(n>0 for n in history[:3]),'RING_MEDIA_RECORDER_HISTORY_MISSING')
        t=await snapshot(session)
        need(idle(t) and t['recovery'] is False and t['epoch']==cfg['epoch'],'FINAL_BASELINE_DRIFT')
        say('RECORDER_HISTORY=PASS EFFECTIVE_FILTERS=NOT_PROVEN')
        say('RESULT=PASS')
try:
    asyncio.run(asyncio.wait_for(preflight(),timeout=25))
except Hold as e:
    say('RESULT=HOLD')
    say('REASON='+str(e) if re.fullmatch(r'[A-Z0-9_]{1,100}',str(e)) else 'REASON=STATE_CHECK')
except Exception as e:
    say('RESULT=HOLD')
    say('REASON='+type(e).__name__)
'''

def main():
    require(os.geteuid()==0,'ROOT_REQUIRED')
    b=load('094fc02a8faa5ee86d6cf46c338e68fd7532a0af','ops/comelit-p136-b45-test-b.py','60dcd38911d5f4040b7bbe004d8d32e754abeb16')
    i=b['load']('b565796f9a00373604b7a4da60b308b0f1d69573','ops/comelit-p136-b45-install.py','04263bf4f2b7c2c756ded403c93d11c54c10b5e1')
    t=b['load']('569aea7cdec211fffe8fa08693caf321208b47a0','ops/comelit_live_test_a.py','44ba75b53a9c0bc6beb6251c41f36aebac615ef8')
    prefix,sep,_=t['BODY'].partition('async def sign_path(session):')
    require(bool(sep),'TOOL_BODY')
    ro=dict(t); ro['BODY']=prefix+i['RUNTIME']
    compile(ro['BODY'],'<runtime-readback>','exec')
    compile(prefix+b['BODY_B'],'<test-b-observer>','exec')
    code=prefix+BODY
    compile(code,'<preflight>','exec')
    loader='import sys,json;token=sys.stdin.readline().strip();cfg=json.loads(sys.stdin.readline());headers={"Authorization":"Bearer "+token};exec(sys.stdin.read())'
    compile(loader,'<loader>','exec')
    with open('/run/lock/comelit-live-test-a.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(not os.path.lexists('/root/.comelit-p136-b45-test-b-armed'),'TEST_B_ALREADY_ARMED')
        head=json.loads(i['get'](i['API']+'/commits/main'))
        require(head.get('sha')==i['COMMIT'] and head['commit']['tree']['sha']==i['TREE'],'MAIN_IDENTITY')
        print('MAIN_AND_TREE=PASS',flush=True)
        i['conflict_gate']()
        expected=i['tree']('088918656d22647b743c8fcd2427153fde382453')
        token=t['read_token']()
        result=i['runtime'](ro,token,'post','1.7.32b45',expected).splitlines()
        for line in result:
            if re.fullmatch(r'(?:RESULT|REASON)=[A-Z0-9_]+',line):
                print('RUNTIME_'+line,flush=True)
        epochs=[v[6:] for v in result if re.fullmatch(r'EPOCH=[0-9a-f]{64}',v)]
        require('RESULT=PASS' in result and len(epochs)==1,'PRE_RUNTIME_HOLD')
        print('B45_FILES_AND_RUNNING_HELPER=PASS EPOCH='+epochs[0],flush=True)
        data=(token+'\n'+json.dumps({'epoch':epochs[0]})+'\n'+code).encode()
        out=i['qga'](['docker','exec','-i','homeassistant','python3','-I','-B','-c',loader],data,timeout=35)
        print(out,flush=True)
        require('RESULT=PASS' in out.splitlines(),'READBACK_HOLD')
        print('TEST_B_MARKER=ABSENT TEST_B_OBSERVER_SYNTAX=PASS',flush=True)
        print('P136_READ_ONLY_PREFLIGHT=PASS',flush=True)

if __name__=='__main__':
    os.umask(0o077)
    try:
        main()
    except Exception as e:
        print('P136_READ_ONLY_PREFLIGHT=HOLD')
        msg=str(e)
        print('REASON='+msg if re.fullmatch(r'[A-Z0-9_]{1,100}',msg) else 'REASON='+type(e).__name__)
        sys.exit(1)
    finally:
        print('TEST_B_NOT_ARMED_BY_PREFLIGHT=YES MEDIA_OPEN_REQUESTS=0 SCRIPT_RING_ACTIONS=0 DOOR_GATE_ACTIONS=0 HA_MUTATION=NO P137=NOT_STARTED')
