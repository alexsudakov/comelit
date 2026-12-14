import base64, fcntl, hashlib, io, json, os, re, stat, subprocess, sys, time
import urllib.request, zipfile
from pathlib import Path

REPO='alexsudakov/comelit'
API='https://api.github.com/repos/'+REPO
COMMIT='59a7e5c5bbf5df6c076fc4d43da90a04e7c5c52e'
TREE='0555d0691b3fa2deeac06b149326540247fec3cb'
OLD='1.7.32b44'; NEW='1.7.32b45'
ZIP='comelit-'+NEW+'-HA-install.zip'
ZIP_SHA='90054cb2171fcbcf9edd237fb0e2ffd6b83635b133118857b1f71bb749d6c387'
V4={OLD:'aa486ecced2bcadfa0e011940d950a5c09f2c45f1293f225032a28593a8b8167',NEW:'d1bc8b7684165a0164c7e16d90ff6dfd63bcd4d22ecff5ae904b5936f959d917'}
MEDIA='b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab'
GUEST='/mnt/data/supervisor/homeassistant'
TARGET=GUEST+'/custom_components/comelit'
ATTEMPT='/root/.comelit-p136-b45-install-attempt'
PHASE='INIT'; deadline=None
class Hold(Exception): pass
class Uncertain(Hold): pass
class GuestFailure(Hold): pass

def need(ok,reason):
    if not ok: raise Hold(reason)
def say(s): print(s,flush=True)
def sha(b): return hashlib.sha256(b).hexdigest()
def blob(b): return hashlib.sha1(b'blob '+str(len(b)).encode()+b'\0'+b).hexdigest()
def get(url):
    with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'comelit-p136-cutover'}),timeout=30) as r:
        return r.read()
def run(cmd,data=None,timeout=60):
    try: return subprocess.run(cmd,input=data,capture_output=True,timeout=timeout)
    except subprocess.TimeoutExpired: raise Uncertain('COMMAND_TIMEOUT') from None
def qga(args,data=None,timeout=35):
    if deadline is not None:
        remaining=int(deadline-time.monotonic())
        need(remaining>15,'CUTOVER_BUDGET_EXPIRED')
        timeout=min(timeout,remaining-10)
    cmd=['qm','guest','exec','100','--timeout',str(timeout)]
    if data is not None: cmd+=['--pass-stdin','1']
    p=run(cmd+['--',*args],data,timeout+10)
    if p.returncode: raise Uncertain('QGA_TRANSPORT')
    try: r=json.loads(p.stdout)
    except Exception: raise Uncertain('QGA_RESPONSE') from None
    if not r.get('exited') or r.get('out-truncated') or r.get('err-truncated'):
        raise Uncertain('QGA_UNCONFIRMED')
    if r.get('exitcode')!=0: raise GuestFailure('GUEST_COMMAND_FAILED')
    return r.get('out-data','').strip()
def shell(code,*args,timeout=35):
    return qga(['/bin/sh','-eu','-c',code,'p136',*args],timeout=timeout)
def pct(cid,args,timeout=45):
    p=run(['pct','exec',str(cid),'--',*args],timeout=timeout)
    need(p.returncode==0,'CT_COMMAND_FAILED')
    return p.stdout

def tree(ident):
    x=json.loads(get(API+'/git/trees/'+ident+'?recursive=1'))
    need(x.get('sha')==ident and x.get('truncated') is False,'GIT_TREE')
    d={}
    for f in x['tree']:
        if f['type']!='blob': continue
        need(f.get('mode') in ('100644','100755'),'TREE_MODE')
        p=f['path']; need(re.fullmatch(r'[A-Za-z0-9_./-]+',p) and all(k not in ('','.','..') for k in p.split('/')),'TREE_PATH')
        mode=0o755 if p in ('native/comelit-v4','native/comelit-media') else 0o644
        d[p]=[f['sha'],mode]
    need(len(d)==74,'TREE_COUNT')
    return d

def archive(raw,expected):
    need(len(raw)==6657465 and sha(raw)==ZIP_SHA,'B45_ARCHIVE_SHA')
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        prefix='custom_components/comelit/'
        need(len(z.infolist())==74 and set(z.namelist())=={prefix+p for p in expected} and z.testzip() is None,'ZIP_SET')
        for p,(h,m) in expected.items():
            info=z.getinfo(prefix+p); data=z.read(info)
            need(blob(data)==h and stat.S_ISREG(info.external_attr>>16) and stat.S_IMODE(info.external_attr>>16)==m,'ZIP_FILE_IDENTITY')
        need(json.loads(z.read(prefix+'manifest.json'))['version']==NEW,'ZIP_VERSION')
        need(sha(z.read(prefix+'native/comelit-v4'))==V4[NEW] and sha(z.read(prefix+'native/comelit-media'))==MEDIA,'ZIP_HELPERS')

def download_candidate(expected):
    # Public immutable source archive; no gh credentials or release mutation.
    # Reproduce the original CI ZIP, accepting only its exact pinned SHA256.
    prefix='comelit-'+COMMIT+'/custom_components/comelit/'
    url='https://codeload.github.com/'+REPO+'/zip/'+COMMIT
    req=urllib.request.Request(url,headers={'User-Agent':'comelit-p136-cutover'})
    try:
        with urllib.request.urlopen(req,timeout=60) as response:
            raw=response.read(64*1024*1024+1)
    except Exception:
        raise Hold('PUBLIC_SOURCE_DOWNLOAD_FAILED') from None
    need(len(raw)<=64*1024*1024,'SOURCE_ARCHIVE_SIZE')
    target=io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as src:
        members=[f for f in src.infolist() if f.filename.startswith(prefix) and not f.is_dir()]
        need(len(members)==len(expected)==74 and {f.filename for f in members}=={prefix+p for p in expected},'SOURCE_COMPONENT_SET')
        with zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED,compresslevel=9) as dst:
            for path,(h,mode) in sorted(expected.items()):
                f=src.getinfo(prefix+path)
                need(f.file_size<=16*1024*1024,'SOURCE_FILE_SIZE')
                data=src.read(f)
                need(blob(data)==h,'SOURCE_BLOB_MISMATCH')
                e=zipfile.ZipInfo('custom_components/comelit/'+path,date_time=(2026,11,3,0,0,0))
                e.compress_type=zipfile.ZIP_DEFLATED
                e.external_attr=(0o100000|mode)<<16
                dst.writestr(e,data,compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    package=target.getvalue()
    archive(package,expected)
    say('PUBLIC_SOURCE_PACKAGE_BYTE_IDENTITY=PASS')
    return package

BOARD=r'''
import json,sqlite3,os
from pathlib import Path
h=Path('/home/hermes/.hermes')
b='dev-native-comelit'
p=json.loads((h/'dev-v2/publication'/b/'state.json').read_text())
assert p.get('board')==b and p.get('state')=='OPEN' and p.get('pending') is None and p.get('hold') is None
assert not os.path.lexists(h/'ESTOP')
f=h/'kanban-native-auto/kanban/boards'/b/'kanban.db'
assert f.is_file()
with sqlite3.connect(f.as_uri()+'?mode=ro',uri=True,timeout=5) as c:
    assert c.execute("SELECT count(*) FROM tasks WHERE status IN ('running','claimed','ready') OR (claim_lock IS NOT NULL AND claim_lock!='')").fetchone()[0]==0
    assert c.execute('SELECT count(*) FROM task_runs WHERE ended_at IS NULL').fetchone()[0]==0
print('BOARD_CLEAR')
'''
NO_HELPER=r'''
for f in /proc/[0-9]*/comm; do
  IFS= read -r n 2>/dev/null < "$f" || continue
  case "$n" in comelit-v4|comelit-media) exit 1;; esac
done
'''
def conflict_gate():
    need(pct(122,['python3','-I','-B','-c',BOARD]).strip()==b'BOARD_CLEAR','HERMES_BOARD')
    for cid in (120,122):
        p=run(['pct','status',str(cid)])
        need(p.returncode==0,'CT_STATUS_UNKNOWN')
        s=p.stdout.strip()
        if s==b'status: running': pct(cid,['/bin/sh','-eu','-c',NO_HELPER])
        else: need(s==b'status: stopped','CT_STATUS_UNKNOWN')
    say('CONFLICT_GATE=PASS')

STAGE=r'''
import hashlib,json,os,stat,sys,zipfile
from pathlib import Path
d=Path('/config')/cfg['stage']; root=Path('/config/custom_components/comelit')
def blob(b): return hashlib.sha1(b'blob '+str(len(b)).encode()+b'\0'+b).hexdigest()
def inspect(root,expected):
    assert root.is_dir() and not root.is_symlink()
    found={}; digests={}
    for p in root.rglob('*'):
        rel=p.relative_to(root); assert not p.is_symlink()
        if p.is_dir(): continue
        if '__pycache__' in rel.parts and p.suffix=='.pyc': continue
        s=p.stat(); assert stat.S_ISREG(s.st_mode)
        b=p.read_bytes(); k=rel.as_posix()
        found[k]=[blob(b),stat.S_IMODE(s.st_mode)]; digests[k]=hashlib.sha256(b).hexdigest()
    assert found==expected
    return digests
old=inspect(root,cfg['old']); p=d/'candidate.zip'
assert hashlib.sha256(p.read_bytes()).hexdigest()==cfg['sha']
n=d/'new'; n.mkdir(mode=0o755); n.chmod(0o755)
with zipfile.ZipFile(p) as z:
    for name in cfg['new']:
        data=z.read('custom_components/comelit/'+name)
        out=n/name; out.parent.mkdir(parents=True,exist_ok=True)
        out.write_bytes(data); out.chmod(cfg['new'][name][1])
for q in n.rglob('*'):
    if q.is_dir(): q.chmod(0o755)
new=inspect(n,cfg['new'])
for label,vals in [('old',old),('new',new)]:
    (d/(label+'.sha256')).write_text(''.join(v+'  '+k+'\n' for k,v in sorted(vals.items())))
print('STAGE_VERIFIED')
'''

# Exact read-only snapshot code, without WSS/sign_path or live OPEN.
TOOL_URL='https://raw.githubusercontent.com/'+REPO+'/569aea7cdec211fffe8fa08693caf321208b47a0/ops/comelit_live_test_a.py'
RUNTIME=r'''
import sqlite3,stat
from datetime import datetime

def need2(ok,reason):
    if not ok: raise Hold(reason)
def identity():
    need2(json.loads((ROOT/'manifest.json').read_text())['version']==cfg['version'],'VERSION')
    found={}
    for p in ROOT.rglob('*'):
        rel=p.relative_to(ROOT); need2(not p.is_symlink(),'SYMLINK')
        if p.is_dir(): continue
        if '__pycache__' in rel.parts and p.suffix=='.pyc': continue
        s=p.stat(); need2(stat.S_ISREG(s.st_mode),'FILE_KIND'); b=p.read_bytes()
        found[rel.as_posix()]=[hashlib.sha1(b'blob '+str(len(b)).encode()+b'\0'+b).hexdigest(),stat.S_IMODE(s.st_mode)]
    need2(found==cfg['files'],'FILES')
    pid=helper()[0]
    need2(hashlib.sha256(Path('/proc',pid,'exe').read_bytes()).hexdigest()==cfg['v4'],'RUNNING_HELPER')
    need2(hashlib.sha256((ROOT/'native/comelit-media').read_bytes()).hexdigest()==cfg['media'],'MEDIA_HELPER')

def recording_done(c):
    a=c['attributes']; event=a.get('event_id'); start=datetime.fromisoformat(a['started_at']).timestamp()
    need2(isinstance(event,str) and bool(event),'CALL_EVENT_MISSING')
    with sqlite3.connect('file:/config/home-assistant_v2.db?mode=ro',uri=True,timeout=3) as db:
        query="""SELECT json_extract(d.shared_data,'$.state') FROM events e JOIN event_types t ON t.event_type_id=e.event_type_id JOIN event_data d ON d.data_id=e.data_id WHERE t.event_type='comelit_recording_complete' AND e.time_fired_ts>=? AND json_extract(d.shared_data,'$.event_id')=? ORDER BY e.time_fired_ts DESC LIMIT 1"""
        x=db.execute(query,(start,event)).fetchone()
        need2(x is not None and x[0] in ('completed','truncated','failed'),'RECORDING_TERMINAL_UNKNOWN')
        query="""SELECT EXISTS(SELECT 1 FROM events e JOIN event_types t ON t.event_type_id=e.event_type_id LEFT JOIN event_data d ON d.data_id=e.data_id WHERE t.event_type='comelit_ring' AND e.time_fired_ts>=? AND coalesce(json_extract(d.shared_data,'$.event_id'),'')!=?)"""
        need2(db.execute(query,(start,event)).fetchone()[0]==0,'NEW_RING_EVIDENCE')

async def inspect():
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4),trust_env=False) as session:
        c=await state(session,CALL)
        # A new call/error after startup is a HOLD, not a reason to retry/restart.
        if cfg['mode']=='post' and c['state'] not in ('idle','unknown','unavailable'):
            say('RESULT=HOLD'); say('REASON=POST_CALL_NOT_IDLE'); return
        s=await snapshot(session)
        if cfg['mode']=='pre':
            want={'ready':True,'runtime':True,'supervisor':True,'paused':False,'call':'error','call_media':False,'conversation':False,'phase':'inactive','active':False,'attached':False,'forwarding':False,'other_viewer':False,'recovery':True,'marker':False}
            need2(all(type(s.get(k)) is type(v) and s[k]==v for k,v in want.items()),'PRE_STATE_CHANGED')
            a=c['attributes']; need2(a.get('last_error')=='listener_failure' and a.get('started_at')=='2026-12-13T16:43:42.620455+00:00' and c.get('last_changed')=='2026-12-13T17:19:39.627690+00:00','CALL_IDENTITY_CHANGED')
            l=(await state(session,LISTENER))['attributes']
            need2(l.get('attached_stop_recovery_required') is False and l.get('last_error') is None,'LISTENER_UNCERTAIN')
            recording_done(c)
        else:
            if s['call'] not in ('idle','unknown','unavailable') or s['active'] is True or s['attached'] is True or s['forwarding'] is True or s['marker'] or s['other_viewer']:
                say('RESULT=HOLD'); say('REASON=POST_OWNERSHIP_CHANGED'); return
            if not idle(s) or s.get('recovery') is not False: say('RESULT=WAIT'); return
            l=(await state(session,LISTENER))['attributes']
            need2(l.get('attached_stop_recovery_required') is False and l.get('last_error') is None,'LISTENER_UNCERTAIN')
        identity()
        await asyncio.sleep(2)
        t=await snapshot(session)
        need2(s==t,'SNAPSHOT_DRIFT')
        c2=await state(session,CALL)
        need2(c2['state']==c['state'] and c2.get('last_changed')==c.get('last_changed') and c2['attributes'].get('event_id')==c['attributes'].get('event_id'),'SNAPSHOT_DRIFT')
        say('RESULT=PASS'); say('EPOCH='+s['epoch'])
try:
    asyncio.run(asyncio.wait_for(inspect(),timeout=25))
except Hold as e:
    say('RESULT=HOLD' if cfg['mode']=='pre' or str(e) in ('FILES','VERSION','RUNNING_HELPER','MEDIA_HELPER','SNAPSHOT_DRIFT','LISTENER_UNCERTAIN') else 'RESULT=WAIT')
    say('REASON='+str(e) if str(e).replace('_','').isalnum() and len(str(e))<80 else 'REASON=STATE_CHECK')
except Exception:
    say('RESULT=WAIT' if cfg['mode']=='post' else 'RESULT=HOLD')
    say('REASON=READBACK_UNAVAILABLE')
'''

def runtime(ns,token,mode,version,expected):
    cfg={'mode':mode,'version':version,'files':expected,'v4':V4[version],'media':MEDIA}
    loader="import sys,json;token=sys.stdin.readline().strip();cfg=json.loads(sys.stdin.readline());headers={'Authorization':'Bearer '+token};exec(sys.stdin.read())"
    payload=(token+'\n'+json.dumps(cfg,separators=(',',':'))+'\n'+ns['BODY']).encode()
    return qga(['docker','exec','-i','homeassistant','python3','-I','-B','-c',loader],payload,timeout=35)

def gate(ns,token,old):
    out=runtime(ns,token,'pre',OLD,old).splitlines()
    if 'RESULT=PASS' not in out:
        for line in out:
            if re.fullmatch(r'REASON=[A-Z0-9_]+',line): say(line)
        raise Hold('PRE_RUNTIME_HOLD')
    ep=[x[6:] for x in out if re.fullmatch(r'EPOCH=[0-9a-f]{64}',x)]
    need(len(ep)==1,'EPOCH_MISSING'); say('PRE_RUNTIME=PASS RECORDING_TERMINAL=PASS REMOTE_RELEASE=NOT_PROVEN')
    return ep[0]

STOPPED=r'''
names=$(docker ps --format '{{.Names}}')
if printf '%s\n' "$names" | grep -Fxq homeassistant; then exit 1; fi
[ ! -e /mnt/data/supervisor/homeassistant/.storage/comelit.media-reservation ]
[ ! -L /mnt/data/supervisor/homeassistant/.storage/comelit.media-reservation ]
'''+NO_HELPER
VERIFY=r'''
verify() { (cd "$1" && sha256sum -c "$2" >/dev/null); }
'''

def main():
    global PHASE,deadline
    need(os.geteuid()==0,'ROOT_REQUIRED'); need(not os.path.lexists(ATTEMPT),'ATTEMPT_ALREADY_CONSUMED')
    PHASE='REPOSITORY'
    b=json.loads(get(API+'/branches/main'))
    need(b['commit']['sha']==COMMIT and b['commit']['commit']['tree']['sha']==TREE,'MAIN_DRIFT')
    old=tree('4433af56cedb0a6df75f1ab41e2f80206ed526ae'); new=tree('088918656d22647b743c8fcd2427153fde382453')
    tool=get(TOOL_URL); need(blob(tool)=='44ba75b53a9c0bc6beb6251c41f36aebac615ef8','TOOL_IDENTITY')
    ns={'__name__':'readonly'}; exec(compile(tool,'<pinned-tool>','exec'),ns)
    prefix,sep,_=ns['BODY'].partition('async def sign_path(session):'); need(bool(sep),'TOOL_BODY')
    ns['BODY']=prefix+RUNTIME; compile(ns['BODY'],'<read-only-runtime>','exec')
    token=ns['read_token']()
    PHASE='PRE_GATE'
    conflict_gate(); epoch=gate(ns,token,old)
    PHASE='DOWNLOAD'
    raw=download_candidate(new)
    archive(raw,new); say('B45_ARCHIVE_IDENTITY=PASS')
    PHASE='STAGE'
    d=shell('umask 077; mktemp -d "$1/.p136-b45.XXXXXXXX"',GUEST)
    need(re.fullmatch(re.escape(GUEST)+r'/\.p136-b45\.[A-Za-z0-9]+',d) is not None,'STAGE_PATH')
    say('STAGE_DIR='+d)
    for i in range(0,len(raw),128*1024):
        qga(['/bin/sh','-eu','-c','umask 077; base64 -d >> "$1/candidate.zip"','p136',d],base64.b64encode(raw[i:i+128*1024]))
    cfg={'stage':d.split('/')[-1],'old':old,'new':new,'sha':ZIP_SHA}
    loader='import sys,json;cfg=json.loads(sys.stdin.readline());exec(sys.stdin.read())'
    need(qga(['docker','exec','-i','homeassistant','python3','-I','-B','-c',loader],(json.dumps(cfg)+'\n'+STAGE).encode(),timeout=60)=='STAGE_VERIFIED','STAGE_VERIFY')
    say('STAGE_VERIFIED=PASS')
    PHASE='IMMEDIATE_GATE'
    conflict_gate(); need(gate(ns,token,old)==epoch,'TRANSPORT_CHANGED_SINCE_PRECHECK')
    fd=os.open(ATTEMPT,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w') as f: f.write(d+'\n'+ZIP_SHA+'\n'); f.flush(); os.fsync(f.fileno())
    say('INSTALL_ATTEMPT=1'); deadline=time.monotonic()+600
    PHASE='CORE_STOP'
    qga(['ha','core','stop'],timeout=90)
    shell(STOPPED); say('CORE_STOPPED=PASS')
    PHASE='SWAP'
    try:
        shell(STOPPED+VERIFY+r'''
[ -d "$1" ] && [ ! -L "$1" ] && [ -d "$2/new" ] && [ ! -e "$2/previous" ]
verify "$1" "$2/old.sha256"
verify "$2/new" "$2/new.sha256"
mv "$1" "$2/previous"
mv "$2/new" "$1"
verify "$2/previous" "$2/old.sha256"
verify "$1" "$2/new.sha256"
''',TARGET,d,timeout=50)
    except GuestFailure:
        # Only a completed failed swap, before any b45 start, is eligible.
        PHASE='SAFE_ROLLBACK'; deadline=time.monotonic()+600
        shell(STOPPED+VERIFY+r'''
if [ -d "$2/previous" ]; then
  verify "$2/previous" "$2/old.sha256"
  [ ! -e "$2/failed" ]
  if [ -e "$1" ]; then mv "$1" "$2/failed"; fi
  mv "$2/previous" "$1"
fi
verify "$1" "$2/old.sha256"
''',TARGET,d,timeout=50)
        say('ROLLBACK_B44_FILES=PASS')
        qga(['ha','core','start'],timeout=90)
        say('ROLLBACK_CORE_START_REQUEST=PASS')
        wait_ready(ns,token,OLD,old)
        say('ROLLBACK_B44_RUNTIME=PASS'); raise Hold('B45_SWAP_FAILED_ROLLBACK_PASS')
    say('BACKUP_B44=PASS'); say('SWAP_B45=PASS')
    PHASE='CORE_START'
    qga(['ha','core','start'],timeout=90)
    say('CORE_START_REQUEST=PASS')
    PHASE='POST_READBACK'
    wait_ready(ns,token,NEW,new)
    say('INSTALLED_B45_IDENTITY=PASS'); say('RUNTIME_READY_IDLE_NO_MEDIA=PASS'); say('DEPLOY=PASS')

def wait_ready(ns,token,version,expected):
    while deadline-time.monotonic()>45:
        try: lines=runtime(ns,token,'post',version,expected).splitlines()
        except GuestFailure: lines=['RESULT=WAIT']
        if 'RESULT=PASS' in lines: return
        if 'RESULT=HOLD' in lines:
            for x in lines:
                if re.fullmatch(r'REASON=[A-Z0-9_]+',x): say(x)
            raise Hold('POST_RUNTIME_HOLD')
        need('RESULT=WAIT' in lines,'POST_RESPONSE_UNKNOWN')
        time.sleep(3)
    raise Hold('POST_READBACK_TIMEOUT')

if __name__=='__main__':
    os.umask(0o077)
    try:
        with open('/run/lock/comelit-live-test-a.lock','a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB); main()
    except Exception as e:
        say('DEPLOY=HOLD'); say('PHASE='+PHASE); say('REASON='+(str(e) if isinstance(e,Hold) else type(e).__name__)); sys.exit(1)
    finally:
        say('PHYSICAL_TESTS=0 DOOR_GATE_ACTIONS=0 RESERVATION_MANUAL_CHANGES=0 P137=NOT_STARTED')
