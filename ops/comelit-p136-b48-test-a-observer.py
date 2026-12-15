import ast, fcntl, hashlib, json, os, re, subprocess, sys, time
import urllib.request

REPO='alexsudakov/comelit'
TREE='304d4deea20470b8104db469b78405862c27aa69'
V4='fd10805ca09f58de291266de94963994d01c504e22dfd11e0a976f134bf03582'
MEDIA='b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab'
TOOL='https://raw.githubusercontent.com/'+REPO+'/569aea7cdec211fffe8fa08693caf321208b47a0/ops/comelit_live_test_a.py'
PIN='44ba75b53a9c0bc6beb6251c41f36aebac615ef8'
ATTEMPT='/root/.comelit-p136-b48-test-a-armed'
class Hold(Exception): pass
def need(ok,why):
    if not ok: raise Hold(why)
def say(s): print(s,flush=True)
def run(cmd,data=None,timeout=35):
    p=subprocess.run(cmd,input=data,capture_output=True,timeout=timeout)
    need(p.returncode==0,'COMMAND_FAILED'); return p.stdout
def qga(args,data=None,timeout=20):
    cmd=['qm','guest','exec','100','--timeout',str(timeout)]
    if data is not None: cmd+=['--pass-stdin','1']
    r=json.loads(run(cmd+['--',*args],data,timeout+10))
    need(r.get('exited') and r.get('exitcode')==0 and not r.get('out-truncated') and not r.get('err-truncated'),'QGA_UNCONFIRMED')
    return r.get('out-data','').strip()
def get(url):
    with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'comelit-b48-observer'}),timeout=30) as f: return f.read(1024*1024+1)
def blob(b): return hashlib.sha1(b'blob '+str(len(b)).encode()+bytes([0])+b).hexdigest()
BOARD='''import json,sqlite3,os
from pathlib import Path
h=Path('/home/hermes/.hermes'); b='dev-native-comelit'
p=json.loads((h/'dev-v2/publication'/b/'state.json').read_text())
assert p.get('board')==b and p.get('state')=='OPEN' and p.get('pending') is None and p.get('hold') is None
assert not os.path.lexists(h/'ESTOP')
f=h/'kanban-native-auto/kanban/boards'/b/'kanban.db'
with sqlite3.connect(f.as_uri()+'?mode=ro',uri=True,timeout=5) as c:
    assert c.execute("SELECT count(*) FROM tasks WHERE status IN ('running','claimed','ready') OR (claim_lock IS NOT NULL AND claim_lock!='')").fetchone()[0]==0
    assert c.execute('SELECT count(*) FROM task_runs WHERE ended_at IS NULL').fetchone()[0]==0
print('CLEAR')
'''
NO_HELPER='''for f in /proc/[0-9]*/comm; do
  IFS= read -r n 2>/dev/null < "$f" || continue
  case "$n" in comelit-v4|comelit-media) exit 1;; esac
done'''
def conflict():
    need(run(['pct','exec','122','--','python3','-I','-B','-c',BOARD]).strip()==b'CLEAR','BOARD_CONFLICT')
    for cid in ('120','122'):
        s=run(['pct','status',cid]).strip()
        need(s in (b'status: running',b'status: stopped'),'CT_STATUS')
        if s==b'status: running': run(['pct','exec',cid,'--','/bin/sh','-eu','-c',NO_HELPER])
    say('CONFLICT_GATE=PASS')
EXTRA='''
import stat, re
async def inspect():
    if cfg['full']:
        need(ROOT.is_dir() and not ROOT.is_symlink(),'ROOT_PATH')
        found={}
        for p in ROOT.rglob('*'):
            rel=p.relative_to(ROOT); need(not p.is_symlink(),'SYMLINK')
            if p.is_dir(): continue
            if '__pycache__' in rel.parts and p.suffix=='.pyc': continue
            st=p.stat(); need(stat.S_ISREG(st.st_mode),'FILE_KIND')
            b=p.read_bytes()
            found[rel.as_posix()]=[hashlib.sha1(b'blob '+str(len(b)).encode()+bytes([0])+b).hexdigest(),stat.S_IMODE(st.st_mode)]
        need(found==cfg['files'],'FILES')
        need(json.loads((ROOT/'manifest.json').read_text())['version']=='1.7.32b48','VERSION')
        need(hashlib.sha256(Path('/proc',helper()[0],'exe').read_bytes()).hexdigest()==cfg['v4'],'RUNNING_HELPER')
        need(hashlib.sha256((ROOT/'native/comelit-media').read_bytes()).hexdigest()==cfg['media'],'MEDIA_HELPER')
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4),trust_env=False) as session:
        s=await snapshot(session); l=await state(session,LISTENER)
        s['health']=l['state']=='ready' and l['attributes'].get('last_error') is None and l['attributes'].get('attached_stop_recovery_required') is False
        s['idle']=idle(s) and s['health'] and s['recovery'] is False
        print(json.dumps(s),flush=True)
try:
    asyncio.run(asyncio.wait_for(inspect(),timeout=18))
except Exception as e:
    why=str(e) if isinstance(e,Hold) else type(e).__name__
    if not re.fullmatch(r'[A-Za-z0-9_]{1,80}',why): why='READBACK_ERROR'
    print(json.dumps({'hold':True,'reason':why}),flush=True)
'''
# Filter on the guest. Never return arbitrary raw log lines.
PAT=r'COMELIT_MINIAPP_WEBCODECS entity=camera\.comelit_entrance event=[a-z_]{1,48} elapsed_ms=[0-9]{1,9} units=[0-9]{1,12} bytes=[0-9]{1,15}|COMELIT_MINIAPP_WEBCODECS_SUMMARY entity=camera\.comelit_entrance units=[0-9]{1,12} keyframes=[0-9]{1,12} bytes=[0-9]{1,15} errors=[0-9]{1,8} reason=[a-z_]{1,64}|COMELIT_MINIAPP_WEBCODECS_CLOSE_TEARDOWN entity=camera\.comelit_entrance phase=[a-z_]{1,64}|Comelit preview (first|crossed) terminal owner=[0-9]{1,20}( [A-Z_0-9]{1,32}){6}|Comelit preview terminal owner=[0-9]{1,20} cause=[A-Z_0-9]{1,32} outcome=[a-z_]{1,32}|Comelit preview teardown owner=[0-9]{1,20} failure=[A-Z_0-9]{1,32}|Comelit preview RELEASE unconfirmed|P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED|P136_LISTENER_ROTATION=(IDLE|DRAINED|DEFERRED|BOUND_EXPIRED)|PSEUDOTCP_GRACEFUL_CLOSE_(REQUESTED|COMPLETE|TIMEOUT)=(true|false)|Comelit ring listener READY for persistent 3300s cycle|Comelit WebCodecs preview owner=[0-9]{1,20} terminal_cause=[A-Za-z_0-9]{1,32}'
SCAN='''log=$(docker logs --since "$1" homeassistant 2>&1) || exit 1
printf '%s\\n' "$log" | grep -oE "$2" || test "$?" -eq 1'''
LOADER="import sys,json;token=sys.stdin.readline().strip();cfg=json.loads(sys.stdin.readline());headers={'Authorization':'Bearer '+token};exec(sys.stdin.read())"
logs=[]; since=None; token=None; body=None; files=None; epoch=None; armed=False

def scan():
    global logs
    rows=qga(['/bin/sh','-eu','-c',SCAN,'observer',since,PAT]).splitlines()
    need(len(rows)<=200 and rows[:len(logs)]==logs,'LOG_HISTORY_CHANGED')
    for row in rows[len(logs):]: say(row)
    logs=rows; return rows

def snap(full=False):
    cfg={'full':full,'files':files if full else {},'v4':V4,'media':MEDIA}
    data=(token+'\n'+json.dumps(cfg,separators=(',',':'))+'\n'+body).encode()
    s=json.loads(qga(['docker','exec','-i','homeassistant','python3','-I','-B','-c',LOADER],data,timeout=25))
    if s.get('hold'):
        reason=s.get('reason','UNKNOWN')
        need(isinstance(reason,str) and re.fullmatch(r'[A-Za-z0-9_]{1,80}',reason),'STATE_READBACK_INVALID')
        raise Hold('STATE_READBACK_'+reason)
    return s

def checked(full=False):
    s=snap(full)
    need(s['epoch']==epoch,'LISTENER_GENERATION_CHANGED')
    need(s['call']=='idle' and s['call_media'] is False and s['conversation'] is False and s['attached'] is False,'UNEXPECTED_CALL')
    need(s['ready'] and s['runtime'] and s['supervisor'] and s['health'] and s['paused'] is False and s['recovery'] is False,'RUNTIME_NOT_IDLE_READY')
    need(s['phase'] in ('inactive','starting','active','stopping'),'MEDIA_PHASE')
    return s

def events(rows,name): return [r for r in rows if ' event='+name+' ' in r]
def number(row,key): return int(re.search(r'\b'+key+r'=(\d+)',row)[1])
def watch(n,offset,prior_owner):
    start=time.monotonic(); first=None; last_growth=None; last_rtp=None
    growth=0; close_prompt=False; close_at=None; stable=0
    while time.monotonic()-start<165:
        s=checked(); rows=scan()[offset:]; now=time.monotonic()
        opens=events(rows,'session_open'); closes=events(rows,'session_close')
        binaries=events(rows,'first_binary'); client=events(rows,'client_close')
        summaries=[r for r in rows if r.startswith('COMELIT_MINIAPP_WEBCODECS_SUMMARY')]
        causes=[r for r in rows if r.startswith('Comelit preview first terminal owner=')]
        outcomes=[r for r in rows if r.startswith('Comelit preview terminal owner=')]
        need(all(len(x)<=1 for x in (opens,closes,binaries,client,summaries,causes,outcomes)),'SESSION_COUNT_CONFLICT')
        need(not any('unconfirmed' in r or 'LOCAL_STALE_CLEARED' in r or ' outcome=uncertain' in r or ' preview teardown owner=' in r for r in rows),'TERMINAL_UNCERTAIN')
        if not opens:
            need(not closes and not binaries and not client and not summaries and not causes and not outcomes,'SESSION_WITHOUT_OPEN')
            need(s['idle'] or s['phase']=='starting','UNEXPECTED_OWNER')
            need(now-start<60,'OPEN_NOT_OBSERVED')
        elif not binaries:
            if first is None: first=now
            need(not client and not closes and not causes and not summaries,'EARLY_TERMINAL_BEFORE_VIDEO')
            need(now-first<20,'FIRST_BINARY_TIMEOUT')
        else:
            if first is None or last_growth is None:
                first=now; last_growth=now; last_rtp=None
                say('A%d_FIRST_BINARY=PASS'%n)
            if not client:
                need(not closes and not causes and not summaries,'UNEXPECTED_NATIVE_OR_WSS_TERMINAL')
                rtp=s['rtp']
                if s['active'] is True and s['forwarding'] is True and type(rtp) is int and rtp>0:
                    if last_rtp is not None and rtp>last_rtp: growth+=1; last_growth=now
                    if last_rtp is not None: need(rtp>=last_rtp,'RTP_COUNTER_REGRESSED')
                    last_rtp=rtp
                need(now-last_growth<8,'RTP_STALLED')
                if not close_prompt and now-first>=25 and growth>=8:
                    close_prompt=True; say('A%d_CLOSE_VIEWER_NOW'%n)
                need(now-first<50,'CLOSE_NOT_OBSERVED')
            else:
                if close_at is None: close_at=now
                need(close_prompt,'VIEWER_CLOSED_TOO_EARLY')
                need(number(client[0],'elapsed_ms')-number(binaries[0],'elapsed_ms')>=20000,'VIEW_DURATION')
                need(now-close_at<40,'TERMINAL_TIMEOUT')
                if summaries and closes and causes and outcomes:
                    summary=summaries[0]; cause=causes[0]; outcome=outcomes[0]
                    need(number(summary,'units')>0 and number(summary,'keyframes')>0 and number(summary,'bytes')>0 and number(summary,'errors')==0 and summary.endswith(' reason=client_close'),'WSS_SUMMARY_FAILED')
                    owner=number(cause,'owner')
                    need(owner!=prior_owner and owner==number(outcome,'owner') and outcome.endswith(' outcome=released'),'NATIVE_TERMINAL_IDENTITY')
                    match=re.search(r'owner=\d+ (LOCAL_STOP|PEER_RELEASE) ',cause)
                    need(match is not None and ' cause='+match[1]+' ' in outcome and rows.index(client[0])<rows.index(cause)<rows.index(outcome),'NATIVE_TERMINAL_CAUSE')
                    joined=events(rows,'source_task_joined'); release=events(rows,'media_release_returned')
                    stable=stable+1 if s['idle'] and len(joined)==len(release)==1 else 0
                    if stable>=3:
                        say('A%d_BACKEND=PASS RTP_GROWTH_SAMPLES=%d'%(n,growth)); return owner
        time.sleep(1)
    raise Hold('OBSERVER_DEADLINE')

def main():
    global since,token,body,files,epoch,armed
    need(os.geteuid()==0,'ROOT_REQUIRED'); need(not os.path.lexists(ATTEMPT),'ATTEMPT_CONSUMED')
    raw=get(TOOL); need(blob(raw)==PIN,'TOOL_IDENTITY')
    vals={}
    for node in ast.parse(raw).body:
        if isinstance(node,ast.Assign) and len(node.targets)==1 and isinstance(node.targets[0],ast.Name) and node.targets[0].id in ('BODY','READ_TOKEN'):
            vals[node.targets[0].id]=ast.literal_eval(node.value)
    prefix,sep,_=vals['BODY'].partition('async def sign_path(session):')
    need(bool(sep),'READONLY_PREFIX'); body=prefix+EXTRA
    for name,code in [('BODY',body),('LOADER',LOADER),('BOARD',BOARD),('READ_TOKEN',vals['READ_TOKEN'])]: compile(code,name,'exec')
    for code in (SCAN,NO_HELPER): run(['/bin/sh','-n'],code.encode())
    say('OBSERVER_SYNTAX=PASS')
    tree=json.loads(get('https://api.github.com/repos/'+REPO+'/git/trees/'+TREE+'?recursive=1'))
    need(tree['sha']==TREE and tree['truncated'] is False,'TREE_IDENTITY')
    files={f['path']:[f['sha'],0o755 if f['path'] in ('native/comelit-v4','native/comelit-media') else 0o644] for f in tree['tree'] if f['type']=='blob'}
    need(len(files)==74,'TREE_COUNT')
    conflict()
    token=run(['pct','exec','122','--','python3','-I','-B','-c',vals['READ_TOKEN'],'/root/.config/comelit-live-verify/ha.token']).strip().decode('ascii')
    need(re.fullmatch(r'[A-Za-z0-9_.-]{1,8192}',token),'TOKEN_FORMAT')
    s=snap(True); need(s['idle'],'PRE_NOT_IDLE'); epoch=s['epoch']; time.sleep(2); need(checked()['idle'],'PRE_DRIFT')
    say('IDENTITY_AND_IDLE=PASS')
    since=qga(['date','-u','+%Y-%m-%dT%H:%M:%SZ']); say('START_UTC='+since)
    need(not scan(),'START_WINDOW_NOT_EMPTY')
    fd=os.open(ATTEMPT,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w') as f: f.write(since+'\n'); f.flush(); os.fsync(f.fileno())
    armed=True; say('FIRST_OPEN_ARMED'); owner=watch(1,0,None)
    offset=len(logs); conflict(); need(checked()['idle'],'SECOND_PRE_NOT_IDLE'); need(len(scan())==offset,'BETWEEN_SESSION_LOG_CHANGE')
    say('SECOND_OPEN_ARMED'); watch(2,offset,owner)
    offset=len(logs); need(checked(True)['idle'],'FINAL_NOT_IDLE'); need(len(scan())==offset,'FINAL_LOG_CHANGE')
    say('TEST_A_BACKEND=PASS OWNER_VIDEO_CONFIRMATION_REQUIRED=YES')

if __name__=='__main__':
    os.umask(0o077)
    try:
        with open('/run/lock/comelit-live-test-a.lock','a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            try: main()
            except BaseException as e:
                say('TEST_A=HOLD REASON='+(str(e) if isinstance(e,Hold) else type(e).__name__))
                if armed and since:
                    try:
                        scan()
                        if not isinstance(e,KeyboardInterrupt):
                            time.sleep(6); scan()
                    except Exception: say('FINAL_LOG_READBACK=UNAVAILABLE')
                sys.exit(1)
    except BlockingIOError:
        say('TEST_A=HOLD REASON=OPERATOR_LOCK_BUSY'); sys.exit(1)
    finally: say('SCRIPT_MEDIA_OPEN_REQUESTS=0 SCRIPT_RING_DOOR_GATE_ACTIONS=0 HA_MUTATIONS=0 NO_RETRY=YES')
