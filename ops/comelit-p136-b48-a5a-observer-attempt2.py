#!/usr/bin/env python3
"""P136 b48 A5a attempt 2: passive, one-shot, owner-operated observer. Not product VERIFY.

--selftest is offline. --preflight is read-only and never arms.
--run-authorized is ONLY for a separately authorized A5a. No scripted media opens.
The host TTY is used to confirm manual actions; no secrets are printed.
"""
import argparse
import ast
import base64
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
import re
import select
import signal
import stat
import subprocess
import sys
import time
import zlib

V2_SHA = '870c465d47c9470aac258fac19717478054feff1aa26513bf4bb1feb39c32d86'
V2_BLOB = '3f883fe7f3f1b8e4333d770ba9039800c544b942'
TOOL_BLOB = '44ba75b53a9c0bc6beb6251c41f36aebac615ef8'
TOOL_SHA = '800ba06407365f49e19dee868ee75dc18b2e7488f40bccdac20ad7980f22d8b6'
TREE = '304d4deea20470b8104db469b78405862c27aa69'
V4 = 'fd10805ca09f58de291266de94963994d01c504e22dfd11e0a976f134bf03582'
MEDIA = 'b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab'
PRIOR_ATTEMPT = '/root/.comelit-p136-b48-test-a5a-armed'
PRIOR_ATTEMPT_SHA256 = '8e6bb8a2aab9eb2d4b3b9b319b4ade11dde1037fb0c35a53a6534915d5372e52'
ATTEMPT = '/root/.comelit-p136-b48-test-a5a-attempt2-armed'
BG_CONFIRM_SECONDS = 45
BG_DWELL_SECONDS = 125
LOCK = '/run/lock/comelit-live-test-a.lock'
MAX_ARMED_SECONDS = 480
# Embedded byte-exact public GitHub inputs. The launcher's SHA-256 pins
# this one-shot observer; independent V2/tool identities and reconstructed
# Git tree hashes are verified again before the host preflight. There is
# no public-network source download during the actual observer run.
EMBEDDED_V2=(
    'eNqtW3t32kiy/9+fQpu7uS3G4mnANo4yB4OccIKRF3A8Xo+PjpAaow1IjCTssLG/+62qbj14ZWb3XJ8TQP2orq6ux69KHW+xDMJY'
    'saNYU6aOH881ZWZHs7k30ZR/RYGvKUGkKSHXlGg1WYaBwyN4jtbwEXsLfuSJ+atwDlNKIf9jxaP46Gho3Jg6s+f8e7Ry7W/Bc9kJ'
    'FnzuxexoPDQMnZ1U6m7d5dyuVeqnlclZFZ4n9eb55PSsXmmcNWtO7dS2m+fs6GtdZ1O3WjmrNBy7cj5tnLm8dl6tNZsuP6+fN0/O'
    'z+tupeo0KnVeq7kwtMor9vlpc1o9qU+mlZPGWY0dXRvdXltnk0q9yRuViXN+Xjt1zs7rp/z8rFp1OK9VaqdN97zecM7Pzk/Ozu0J'
    'b9jOyand5LzetBv1atO1J8C+afZ1NovjZdQql0P7pfTkxbPVZBXx0An8mPtxCfZaZscog2NWbjTPbW6fOi53atXqdDrlZ1O7ctY8'
    'P3Hs6UmtWqucTeqndqUcLKNEStbce+ZWDKK07NJyzY5uegOd1esT+7QxaZzY5w5soTnhk2atUXXq1elJ0+YT22lWG3x6xo7a47Fx'
    'fTPWWTkMgrhckmSLy+pJszipnxWRdNEu2uGCu+zImdtRpHwO5q5qfHf4MvYCv9BSltB65PKp4nPuqsE37WW2LrSOFPjzoDGIleBb'
    'SwltL+JiMvbThMheqxFSCD0/ViNtOl9FM30crrjoD1e+6ixczbVjWx8EPtdQmYJVrJ805ApLPVO4UjLe85cwBmdpjr2MVyG3YBK2'
    'Ie2UiPwuECFifgmqCcN9J3C5rlc01jGvr9uDrnXV7vWNLitcKGKAsixFsQuTic8/nmzVDp+iPYzWKpJR4Et/YH8smMaeUPnhm3/n'
    'DnxVKxX4LBblFKZFcagmvD0mckTSiheRPHGFFlI8BpLFIh5AEdjxfKTGxJRQR7sszQPbjVQpmGMczbRfkNdHYjbh87haKeTkEJae'
    'eKwCg14MB19QbN9Vcm0oHlYAAVEHciQ7gVIxhsUcO5uX6+ZhmO/W2D8+ta3bQcccXPWG1yhfwboQcY4msgp7YwWQeugtVaEe2A0e'
    'RQr4Bexry8GU4DFYcl/dah6Kb2zWZtx2eRjpP9gtmGax/QSWyVosMQW0gmACPc88ZG+FTAErsLtImbYSbqdA3XbVaqVW/wU/jquC'
    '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'
)
EMBEDDED_TOOL=(
    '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'
)
EMBEDDED_TREE=(
    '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'
    'WnKSKoihjfQuzEc7/H869K9f/wOl7TkP'
)
# Use existing read-only v2 functions, not its main or its Test A evaluator.
EXTRA_OLD = "        s=await snapshot(session); l=await state(session,LISTENER)"
EXTRA_NEW = '''        need(GUARD.is_file() and not GUARD.is_symlink() and GUARD.stat().st_size==0,'GUARD_KIND')
        h1=helper(); l1=await state(session,LISTENER)
        s=await snapshot(session); l=await state(session,LISTENER); h2=helper()
        a1=l1['attributes']; a=l['attributes']
        need(h1==h2 and a1.get('reconnect_count')==a.get('reconnect_count'),'SNAPSHOT_EPOCH_DRIFT')
        need(type(a.get('preview_transport_ready')) is bool,'PREVIEW_READY_MISSING')
        need(a1.get('preview_transport_ready') is a['preview_transport_ready'],'SNAPSHOT_READINESS_DRIFT')
        need(a1.get('listener_ready') is a.get('listener_ready') and s['ready'] is (a.get('listener_ready') is True),'SNAPSHOT_LISTENER_DRIFT')
        s['preview_ready']=a['preview_transport_ready']
        s['age']=float(Path('/proc/uptime').read_text().split()[0])-int(h2[3])/os.sysconf('SC_CLK_TCK')
        need(0<=s['age'] and a.get('cycle_duration_seconds')==3300,'CYCLE_IDENTITY')'''
# Additional read-only log filtering; Docker timestamps retained, raw lines not returned.
FILTER = r'''import re,sys
p=re.compile(sys.argv[1]); stamp=re.compile(r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z ')
count=0; size=0; seen=0
for line in sys.stdin.buffer:
    size+=len(line); seen+=1
    if size>16*1024*1024 or seen>100000: raise SystemExit(4)
    t=line.decode('utf-8','replace'); m=p.search(t)
    if m is None: continue
    tm=stamp.match(t)
    if tm is None: raise SystemExit(5)
    count+=1
    if count>160: raise SystemExit(6)
    print(tm.group(0)+m.group(0),flush=True)
'''
SCAN = '''set -o pipefail
docker logs --timestamps --since "$1" homeassistant 2>&1 | docker exec -i homeassistant python3 -I -B -c "$2" "$3"
'''
EXTRA_PAT = (r'|P135_TRANSPORT_GUARD=(PASS|BLOCKED)|P128_CONTROL_READY=true'
             r'|P135_RESERVATION_RECOVERY=(NO_STALE|BLOCKED)'
             r'|Comelit Mini App WebCodecs PyAV owner is still reading'
             r'|P128_PREVIEW_RELEASE_TIMEOUT|P136_PREVIEW_CONTROL_CLOSED=true')
ROTATION = ('P136_LISTENER_ROTATION=IDLE','P136_LISTENER_ROTATION=DRAINED',
            'P136_LISTENER_ROTATION=BOUND_EXPIRED','PSEUDOTCP_GRACEFUL_CLOSE_',
            'Comelit ring listener READY for persistent 3300s cycle')
BAD = ('RELEASE unconfirmed','outcome=uncertain','preview teardown owner=',
       'P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED','P135_RESERVATION_RECOVERY=BLOCKED',
       'P135_TRANSPORT_GUARD=BLOCKED','P128_PREVIEW_RELEASE_TIMEOUT',
       'P136_PREVIEW_CONTROL_CLOSED=true')

class Hold(Exception): pass

def need(ok, reason):
    if not ok: raise Hold(reason)

# One-shot A5a scope: 12 owner-observed scheduled HOLDs whose latest
# runs ended before the accepted b48 reference run 393. Do not expose
# card identities in the public observer. Any change to this exact set
# (including a re-parked task, a new scheduled task, or removal) is HOLD.
HISTORICAL_HOLDS_SHA256 = "b1d7daea376ee66c738a8b2f0116892ded199afd6adf58f91fa8a3e3bc197683"
BOARD_TAIL = r"""    rows=[]
    for tid, in c.execute("SELECT id FROM tasks WHERE status='scheduled' ORDER BY id"):
        r=c.execute("SELECT id,outcome,summary,ended_at FROM task_runs WHERE task_id=? ORDER BY id DESC LIMIT 1",(tid,)).fetchone()
        assert r and type(r[0]) is int and 0<r[0]<393 and r[1]=='scheduled' and type(r[3]) is int and r[3]>0
        reason=r[2]
        assert isinstance(reason,str)
        if reason.startswith("technical-hold-needs-owner:"):
            kind="technical"
        elif reason.startswith("architect-decision-needs-owner:BLOCKED"):
            kind="architect"
        else:
            raise AssertionError("SCHEDULED_REASON_CHANGED")
        rows.append([tid,r[0],r[3],kind])
    material=json.dumps(rows,separators=(',',':'),ensure_ascii=True).encode('ascii')
    assert __import__('hashlib').sha256(material).hexdigest()=="__HOLD_SNAPSHOT_DIGEST__","SCHEDULED_SNAPSHOT_CHANGED"
"""

def scoped_board(board,digest=HISTORICAL_HOLDS_SHA256):
    marker='    assert c.execute("SELECT count(*) FROM tasks WHERE status IN (\'running\',\'claimed\',\'ready\') OR (claim_lock IS NOT NULL AND claim_lock!=\'\')").fetchone()[0]==0'
    tail="print('CLEAR')"
    need(board.count(marker)==1 and board.count(tail)==1,'BOARD_GATE_DRIFT')
    need(re.fullmatch(r'[0-9a-f]{64}',digest) is not None,'BOARD_SNAPSHOT_DIGEST')
    # All task/run queries are evaluated against the same read snapshot.
    board=board.replace(marker,"    c.execute('PRAGMA query_only=ON')\n    c.execute('BEGIN')\n"+marker)
    return board.replace(tail,BOARD_TAIL.replace('__HOLD_SNAPSHOT_DIGEST__',digest)+tail)

def board_snapshot_selftest():
    import sqlite3
    # Public synthetic fixture, not the owner's card identities.
    baseline=[("t_fixture",11,100,"technical")]
    digest=hashlib.sha256(json.dumps(baseline,separators=(',',':'),ensure_ascii=True).encode('ascii')).hexdigest()
    code=compile("if True:\n"+BOARD_TAIL.replace('__HOLD_SNAPSHOT_DIGEST__',digest),'scheduled_snapshot','exec')
    changes=[
        None,
        "INSERT INTO tasks VALUES ('t_new','scheduled')",
        "DELETE FROM tasks",
        "INSERT INTO task_runs VALUES (12,'t_fixture','scheduled','technical-hold-needs-owner:fixture',100)",
        "UPDATE task_runs SET ended_at=101",
        "UPDATE task_runs SET ended_at=NULL",
        "UPDATE task_runs SET outcome='running'",
        "UPDATE task_runs SET summary='other'",
        "UPDATE task_runs SET summary='architect-decision-needs-owner:BLOCKED:fixture'",
    ]
    for change in changes:
        with sqlite3.connect(':memory:') as c:
            c.executescript("CREATE TABLE tasks(id TEXT,status TEXT); CREATE TABLE task_runs(id INTEGER,task_id TEXT,outcome TEXT,summary TEXT,ended_at INTEGER); INSERT INTO tasks VALUES ('t_fixture','scheduled'); INSERT INTO task_runs VALUES (11,'t_fixture','scheduled','technical-hold-needs-owner:fixture',100);")
            if change: c.execute(change)
            try:
                exec(code,{'c':c,'json':json})
            except AssertionError:
                need(change is not None,'BOARD_SNAPSHOT_FALSE_REFUSAL')
            else:
                need(change is None,'BOARD_SNAPSHOT_FALSE_ADMISSION')
    say('OFFLINE_HISTORICAL_HOLD_SNAPSHOT_SELFTEST=PASS')

def say(message):
    print(message, flush=True)

def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='milliseconds')

def verify_prior_attempt(path=PRIOR_ATTEMPT, digest=PRIOR_ATTEMPT_SHA256, uid=0):
    # This additional owner-authorized attempt must not reset or replace
    # the consumed attempt-1 marker. Bind it to the recorded start.
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except OSError:
        raise Hold('PRIOR_ATTEMPT_MARKER_UNAVAILABLE') from None
    with os.fdopen(fd,'rb') as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid==uid and stat.S_IMODE(st.st_mode)==0o600 and st.st_size==21,'PRIOR_ATTEMPT_MARKER_KIND')
        need(hashlib.sha256(f.read(64)).hexdigest()==digest,'PRIOR_ATTEMPT_MARKER_IDENTITY')

def installed_mode(path):
    # The qualified b48 ZIP workflow and its pinned installer normalize
    # modes: only the two native executables are 0755, all other files 0644.
    # Do not project Git checkout mode bits onto the installed ZIP tree.
    return 0o755 if path in ('native/comelit-v4','native/comelit-media') else 0o644

def gitblob(b):
    return hashlib.sha1(b'blob '+str(len(b)).encode()+bytes([0])+b).hexdigest()

def unpack_input(encoded):
    data=zlib.decompress(base64.b64decode(encoded,validate=True))
    need(0<len(data)<=1024*1024,'EMBEDDED_INPUT_SIZE')
    return data

def verify_git_tree(tree):
    need(tree['sha']==TREE and tree['truncated'] is False,'TREE_IDENTITY')
    entries=tree['tree']; need(isinstance(entries,list),'TREE_FORMAT')
    directories={'':TREE}; children={}; seen=set()
    for entry in entries:
        path=entry['path']; mode=entry['mode']; kind=entry['type']; sha=entry['sha']
        need(isinstance(path,str) and re.fullmatch(r'[A-Za-z0-9_./-]+',path) is not None and all(x not in ('','.','..') for x in path.split('/')),'TREE_PATH')
        need(path not in seen and re.fullmatch(r'[0-9a-f]{40}',sha) is not None,'TREE_ENTRY_IDENTITY')
        seen.add(path)
        parent,_,name=path.rpartition('/')
        if kind=='tree':
            need(mode=='040000','TREE_DIR_MODE')
            directories[path]=sha
        else:
            need(kind=='blob' and mode in ('100644','100755'),'TREE_FILE_KIND')
        children.setdefault(parent,[]).append((name,mode,kind,sha))
    need(set(children)<=set(directories),'TREE_PARENT_MISSING')
    for path,sha in directories.items():
        items=sorted(children.get(path,[]),key=lambda x:x[0].encode('ascii')+(b'/' if x[2]=='tree' else b''))
        payload=b''.join((mode.lstrip('0')+' '+name).encode('ascii')+bytes([0])+bytes.fromhex(obj) for name,mode,kind,obj in items)
        actual=hashlib.sha1(b'tree '+str(len(payload)).encode()+bytes([0])+payload).hexdigest()
        need(actual==sha,'TREE_OBJECT_HASH')
    need(sum(e['type']=='blob' for e in entries)==74,'TREE_COUNT')

def embedded_inputs():
    v2=unpack_input(EMBEDDED_V2); raw=unpack_input(EMBEDDED_TOOL)
    need(hashlib.sha256(v2).hexdigest()==V2_SHA and gitblob(v2)==V2_BLOB,'V2_IDENTITY')
    need(hashlib.sha256(raw).hexdigest()==TOOL_SHA and gitblob(raw)==TOOL_BLOB,'BASE_TOOL_IDENTITY')
    tree=json.loads(unpack_input(EMBEDDED_TREE))
    verify_git_tree(tree)
    return v2,raw,tree


def parse_stamp(s):
    # Python datetime has microsecond resolution. Preserve original timestamp in logs.
    return dt.datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()

def splitrow(row):
    stamp, sep, msg = row.partition(' ')
    need(bool(sep and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z',stamp)), 'LOG_TIMESTAMP')
    return parse_stamp(stamp), msg

def number(msg, field):
    m=re.search(r'\b'+field+r'=(\d+)\b',msg)
    need(m is not None,'LOG_FIELD_'+field.upper())
    return int(m[1])

class Session:
    """Evaluate one window; additional session_open always a HOLD."""
    def __init__(self, rows, prior=None):
        self.rows=rows
        self.msg=[splitrow(r)[1] for r in rows]
        self.times=[splitrow(r)[0] for r in rows]
        def one(prefix=None,event=None):
            a=[i for i,m in enumerate(self.msg) if (m.startswith(prefix) if prefix is not None else ' event='+event+' ' in m)]
            need(len(a)<=1,'SESSION_COUNT_CONFLICT_'+(event or prefix.split()[0]))
            return a[0] if a else None
        self.op=one(event='session_open'); self.binary=one(event='first_binary')
        self.close=one(event='session_close'); self.client=one(event='client_close')
        self.summary=one(prefix='COMELIT_MINIAPP_WEBCODECS_SUMMARY ')
        self.cause=one(prefix='Comelit preview first terminal owner=')
        self.outcome=one(prefix='Comelit preview terminal owner=')
        self.join=one(event='source_task_joined'); self.release=one(event='media_release_returned')
        self.cancel=one(event='source_cancel_requested')
        self.owner=None; self.reason=None; self.proven=False; self.source_proof=False
        need(not any(any(x in m for x in BAD) for m in self.msg),'TERMINAL_UNCERTAIN')
        need(not any(' event='+x+' ' in m for m in self.msg for x in ('session_limit','session_cleanup_timeout','intercom_media_start_failed','source_open_failed','source_failed')),'WSS_ADMISSION_OR_SOURCE_ERROR')
        indices=[i for i in (self.binary,self.close,self.client,self.summary,self.cause,self.outcome,self.join,self.release,self.cancel) if i is not None]
        if self.op is None:
            need(not indices,'SESSION_WITHOUT_OPEN')
            return
        need(all(self.op<i for i in indices),'SESSION_EVENT_ORDER')
        if self.binary is not None:
            need(all(self.binary<i for i in indices if i!=self.binary),'VIDEO_EVENT_ORDER')
        if self.summary is not None:
            m=self.msg[self.summary]
            self.reason=m.rsplit(' reason=',1)[-1]
            need(self.close is not None and self.close<self.summary,'SUMMARY_ORDER')
            need(number(m,'units')>0 and number(m,'bytes')>0 and number(m,'keyframes')>0 and number(m,'errors')==0,'WSS_SUMMARY_FAILED')
        if self.cause is not None:
            m=self.msg[self.cause]; self.owner=number(m,'owner')
            need(self.owner!=prior,'STALE_NATIVE_OWNER')
            need(re.fullmatch(r'Comelit preview first terminal owner=\d+ (LOCAL_STOP|PEER_RELEASE) [A-Z_0-9]+ [A-Z_0-9]+ [A-Z_0-9]+ OPEN_FLUSHED AFTER_RTP',m) is not None,'NATIVE_FIRST_CAUSE')
        if self.outcome is not None:
            m=self.msg[self.outcome]
            need(self.cause is not None and self.cause<self.outcome and self.owner==number(m,'owner'),'NATIVE_TERMINAL_IDENTITY')
            c=self.msg[self.cause].split()[5]
            need(m.endswith(' cause='+c+' outcome=released'),'NATIVE_TERMINAL_NOT_RELEASED')
        self.proven=all(x is not None for x in (self.op,self.binary,self.close,self.summary,self.cause,self.outcome))
        if self.proven:
            need(self.outcome<self.close,'TERMINAL_AFTER_WSS_CLOSE')
            self.source_proof=(self.join is not None and self.release is not None and
                self.outcome<self.release<self.close and self.join<self.close and
                not any('phase=handler_cancelled' in m or 'join_timeout' in m or 'PyAV owner is still reading' in m for m in self.msg))

    @property
    def terminal_seen(self):
        return any(x is not None for x in (self.client,self.cancel,self.close,self.summary,self.cause,self.outcome))

    def close_elapsed(self):
        need(self.proven,'TERMINAL_INCOMPLETE')
        return (number(self.msg[self.close],'elapsed_ms')-number(self.msg[self.binary],'elapsed_ms'))/1000

    def first_terminal_wall(self):
        i=min(i for i in (self.client,self.cancel,self.cause,self.outcome,self.close,self.summary) if i is not None)
        return self.times[i]

    def normal_background(self):
        return self.proven and self.reason in ('client_close','viewer_inactive') and self.source_proof

    def normal_manual_close(self):
        # The owner confirms the button action. Cancellation may change the WSS
        # summary to intercom_media_ended; do not relabel or invent a join.
        return self.proven and self.reason in ('client_close','intercom_media_ended') and self.source_proof

class Observer:
    def __init__(self):
        self.v={}; self.logs=[]; self.since=None; self.epoch=None
        self.armed=False; self.arm_time=None; self.last_status=None
        self.clock_min=None; self.clock_max=None
        self.phase='PREFLIGHT'

    def load(self):
        data,raw,tree=embedded_inputs()
        self.v={'__name__':'readonly'}
        exec(compile(data,'pinned_v2','exec'),self.v)
        v=self.v
        need(v['TREE']==TREE and v['V4']==V4 and v['MEDIA']==MEDIA,'V2_PIN_DRIFT')
        need(v['PIN']==TOOL_BLOB and gitblob(raw)==v['PIN'],'BASE_TOOL_IDENTITY')
        vals={}
        for node in ast.parse(raw).body:
            if isinstance(node,ast.Assign) and len(node.targets)==1 and isinstance(node.targets[0],ast.Name) and node.targets[0].id in ('BODY','READ_TOKEN'):
                vals[node.targets[0].id]=ast.literal_eval(node.value)
        need(set(vals)=={'BODY','READ_TOKEN'},'BASE_TOOL_FIELDS')
        prefix,sep,_=vals['BODY'].partition('async def sign_path(session):')
        need(bool(sep),'READONLY_PREFIX')
        need(v['EXTRA'].count(EXTRA_OLD)==1,'V2_EXTRA_DRIFT')
        v['body']=prefix+v['EXTRA'].replace(EXTRA_OLD,EXTRA_NEW)
        # Keep the original active-task and publication gates. Permit only
        # the exact owner-observed historical scheduled snapshot for this A5a.
        v['BOARD']=scoped_board(v['BOARD'])
        for name,code in [('BODY',v['body']),('LOADER',v['LOADER']),('BOARD',v['BOARD']),('READ_TOKEN',vals['READ_TOKEN']),('FILTER',FILTER)]:
            compile(code,name,'exec')
        for code in (SCAN,v['NO_HELPER']): v['run'](['/bin/sh','-n'],code.encode())
        files={}
        for f in tree['tree']:
            if f['type']=='tree': continue
            need(f['type']=='blob' and f['mode'] in ('100644','100755'),'TREE_FILE_KIND')
            files[f['path']]=[f['sha'],installed_mode(f['path'])]
        need(len(files)==74,'TREE_COUNT')
        v['files']=files
        self.conflict()
        try:
            v['token']=v['run'](['pct','exec','122','--','python3','-I','-B','-c',vals['READ_TOKEN'],'/root/.config/comelit-live-verify/ha.token']).strip().decode('ascii')
        except Exception as exc:
            raise Hold('TOKEN_READ_'+type(exc).__name__) from None
        need(re.fullmatch(r'[A-Za-z0-9_.-]{1,8192}',v['token']) is not None,'TOKEN_FORMAT')
        say('OBSERVER_SOURCE_IDENTITY=PASS NESTED_SYNTAX=PASS EMBEDDED_GIT_TREE=PASS NO_PUBLIC_NETWORK_FETCH=YES')

    def conflict(self):
        try: self.v['conflict']()
        except Exception as exc:
            reason=str(exc) if isinstance(exc,self.v.get('Hold',Hold)) else type(exc).__name__
            if not re.fullmatch(r'[A-Za-z0-9_]{1,60}',reason): reason='ERROR'
            raise Hold('CONFLICT_GATE_'+reason) from None

    def read(self,full=False):
        s=self.v['snap'](full)
        need(self.epoch is None or s['epoch']==self.epoch,'LISTENER_GENERATION_CHANGED')
        need(s['call']=='idle' and s['call_media'] is False and s['conversation'] is False and s['attached'] is False,'UNEXPECTED_CALL')
        need(s['phase'] in ('inactive','starting','active','stopping') and s['recovery'] is False,'MEDIA_OR_RECOVERY_STATE')
        need(s['other_viewer'] is False,'COMPETING_CAMERA_VIEWER')
        ready=(s['ready'] is True and s['runtime'] is True and s['supervisor'] is True and s['health'] is True and s['paused'] is False and s['preview_ready'] is True)
        status=(ready,s['preview_ready'],s['phase'],s['active'],s['marker'],s['idle'])
        if status!=self.last_status:
            say(f'{utc()} STATE READY={ready} PREVIEW_TRANSPORT_READY={s["preview_ready"]} PHASE={s["phase"]} ACTIVE={s["active"]} RESERVATION={s["marker"]} IDLE={s["idle"]}')
            self.last_status=status
        need(ready,'RUNTIME_NOT_PREVIEW_READY')
        return s

    def scan(self):
        v=self.v
        try:
            rows=v['qga'](['/bin/sh','-eu','-c',SCAN,'observer',self.since,FILTER,v['PAT']+EXTRA_PAT],timeout=20).splitlines()
        except Exception as exc:
            reason=str(exc) if isinstance(exc,v['Hold']) else type(exc).__name__
            if not re.fullmatch(r'[A-Za-z0-9_]{1,60}',reason): reason='ERROR'
            raise Hold('LOG_SCAN_'+reason) from None
        need(len(rows)<=160 and rows[:len(self.logs)]==self.logs,'LOG_HISTORY_CHANGED')
        for row in rows[len(self.logs):]:
            splitrow(row); say(row)
        self.logs=rows
        need(not any(any(x in splitrow(r)[1] for x in ROTATION) for r in rows),'NATURAL_ROTATION_DURING_A5A')
        return rows

    def poll(self,offset,prior=None,full=False):
        need(time.monotonic()-self.arm_time<MAX_ARMED_SECONDS,'A5A_TOTAL_DEADLINE')
        # Read current state, then append-only logs. A second scan on every
        # tick is unnecessary; final readback preserves evidence after HOLD.
        s=self.read(full); rows=self.scan()
        return s,Session(rows[offset:],prior)

    def preflight(self):
        need(os.geteuid()==0,'ROOT_REQUIRED')
        need(not os.path.lexists(ATTEMPT),'A5A_ATTEMPT_CONSUMED')
        verify_prior_attempt()
        say('PRIOR_ATTEMPT_MARKER=VERIFIED_AND_PRESERVED A5A_ATTEMPT=2')
        self.load()
        s=self.read(True); need(s['idle'],'PRE_NOT_IDLE')
        # Conservative cycle window from actual helper start, not last_ready.
        # This is not a forced rotation or a proof that rotation cannot occur.
        need(s['age']<=2600,'CYCLE_WINDOW_TOO_SHORT')
        self.epoch=s['epoch']; time.sleep(2)
        s=self.read(); need(s['idle'] and s['age']<=2600,'PRE_DRIFT')
        # Sample guest clock in the HA container. Bound the offset by the
        # host round-trip; no assumed exact clock synchronization.
        start=time.time()
        g=float(self.v['qga'](['docker','exec','homeassistant','python3','-I','-B','-c','import time; print(time.time())']))
        end=time.time()
        need(end-start<=4 and start-2<=g<=end+2,'GUEST_CLOCK_UNCERTAIN')
        self.clock_min=g-end-0.1; self.clock_max=g-start+0.1
        self.since=self.v['qga'](['date','-u','+%Y-%m-%dT%H:%M:%SZ'])
        need(not self.scan(),'START_WINDOW_NOT_EMPTY')
        say('PREFLIGHT=PASS B48_IDENTITY=PASS ORDERED_ADMISSION_PROJECTION=PASS')
        return self.since

    def terminal_after(self,x,prompt_wall):
        # If the timestamp interval overlaps the prompt, stop rather than
        # interpret ambiguous earlier termination as operator-caused.
        need(x.first_terminal_wall()-self.clock_max>=prompt_wall,'TERMINAL_BEFORE_OR_AMBIGUOUS_OPERATOR_PROMPT')

    def arm(self):
        need(sys.stdin.isatty(),'OPERATOR_TTY_REQUIRED')
        self.since=self.preflight()
        need(not self.scan(),'START_WINDOW_NOT_EMPTY')
        s=self.read(); need(s['idle'] and s['age']<=2600,'PRE_ARM_NOT_IDLE_OR_CYCLE_DRIFT')
        need(not self.scan(),'PRE_ARM_LOG_CHANGE')
        fd=os.open(ATTEMPT,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'w') as f:
            f.write(self.since+'\n'); f.flush(); os.fsync(f.fileno())
        self.armed=True; self.arm_time=time.monotonic()
        signal.alarm(MAX_ARMED_SECONDS)
        say('START_UTC='+self.since)
        self.phase='FIRST_VIEW'
        say('FIRST_OPEN_ARMED — откройте Entrance ОДИН раз; дождитесь FIRST_BINARY.')

    def command(self):
        if not select.select([sys.stdin],[],[],0)[0]: return None
        cmd=sys.stdin.readline()
        need(bool(cmd),'OPERATOR_INPUT_CLOSED')
        cmd=cmd.strip().lower()
        need(cmd!='abort','OWNER_ABORT')
        need(cmd in ('video1','video2','bg','ui-ready','ui-not-ready','ui-video','closed'),'OPERATOR_INPUT_UNKNOWN')
        say(f'{utc()} OWNER_CONFIRM={cmd}')
        return cmd

    def view(self,n,offset,prior=None):
        start=time.monotonic(); open_time=None; binary_time=None; last_rtp=None
        growth=0; last_growth=None; confirmed=False
        while time.monotonic()-start<115:
            s,x=self.poll(offset,prior); now=time.monotonic()
            need(not x.terminal_seen,'PREMATURE_TERMINAL_WHILE_VIEWING')
            cmd=self.command()
            if x.op is None:
                need(cmd is None,'VIDEO_CONFIRM_BEFORE_OPEN')
                need(now-start<=60,'OPEN_TIMEOUT')
            else:
                if open_time is None: open_time=now
                if x.binary is None:
                    need(cmd is None,'VIDEO_CONFIRM_BEFORE_FIRST_BINARY')
                    need(now-open_time<=20,'FIRST_BINARY_TIMEOUT')
                else:
                    if binary_time is None:
                        binary_time=now; last_growth=now
                        say(f'A{n}_FIRST_BINARY=PASS — подтвердите движущееся видео: video{n} + Enter.')
                    if cmd is not None:
                        need(cmd==f'video{n}' and not confirmed,'OPERATOR_PHASE_MISMATCH')
                        confirmed=True
                    rtp=s['rtp']
                    if s['active'] is True and s['forwarding'] is True and type(rtp) is int and rtp>0:
                        need(last_rtp is None or rtp>=last_rtp,'RTP_COUNTER_REGRESSED')
                        if last_rtp is not None and rtp>last_rtp:
                            growth+=1; last_growth=now
                        last_rtp=rtp
                    need(now-last_growth<=12,'RTP_GROWTH_NOT_OBSERVED')
                    need(now-binary_time<=45 and now-start<115,'VIEW_CONFIRM_OR_DWELL_TIMEOUT')
                    if now-binary_time>=25 and confirmed and growth>=3:
                        say(f'A{n}_VIEW_EVIDENCE=PASS RTP_GROWTH_SAMPLES={growth}')
                        return
            time.sleep(1)
        raise Hold('VIEW_DEADLINE')

    def background(self):
        self.phase='BACKGROUND'
        prompt=time.monotonic(); prompt_wall=time.time(); bg=None; bg_wall=None; stable=0; idle_wall=None
        next_notice=prompt+10
        say(f'BACKGROUND_NOW — переключитесь в другое приложение, НЕ закрывая Mini App; СРАЗУ введите bg + Enter в консоли. На подтверждение {BG_CONFIRM_SECONDS} секунд. НЕ возвращайтесь до RETURN_SAME_APP_NOW.')
        while True:
            s,x=self.poll(0); now=time.monotonic(); cmd=self.command()
            if x.terminal_seen:
                # Docker clock was checked at preflight. Do not equate time of
                # log detection to actual background transition.
                self.terminal_after(x,prompt_wall)
            if cmd is not None:
                need(cmd=='bg' and bg is None,'OPERATOR_PHASE_MISMATCH')
                need(now-prompt<=BG_CONFIRM_SECONDS,'BACKGROUND_CONFIRM_LATE')
                bg=now; bg_wall=time.time(); next_notice=bg+10
                say(f'{utc()} BACKGROUND_CONFIRMED WAIT_AT_LEAST={BG_DWELL_SECONDS}s — не возвращайтесь в Mini App до разрешения.')
            if bg is None:
                need(now-prompt<=BG_CONFIRM_SECONDS,'BACKGROUND_CONFIRM_TIMEOUT')
                if now>=next_notice:
                    remaining=max(0,math.ceil(BG_CONFIRM_SECONDS-(now-prompt)))
                    say(f'WAITING_FOR_BG — введите bg + Enter сейчас. Остаётся {remaining} с.')
                    next_notice=now+10
            elif now>=next_notice and now-bg<BG_DWELL_SECONDS:
                remaining=max(0,math.ceil(BG_DWELL_SECONDS-(now-bg)))
                say(f'BACKGROUND_REMAINING_SECONDS={remaining} — не возвращайтесь до RETURN_SAME_APP_NOW.')
                next_notice=now+10
            if x.proven:
                need(x.normal_background(),'BACKGROUND_TERMINAL_OR_SOURCE_PROOF_INCOMPLETE')
                need(x.close_elapsed()>=25,'FIRST_VIEW_DURATION')
                if s['idle']:
                    if stable==0: idle_wall=time.time()
                    stable+=1
                else: stable=0; idle_wall=None
            else: stable=0; idle_wall=None
            if bg is not None and now-bg>=BG_DWELL_SECONDS:
                need(now-bg<=BG_DWELL_SECONDS+10,'BACKGROUND_OBSERVATION_DEADLINE')
                need(x.normal_background() and stable>=3 and s['idle'],'BACKGROUND_CLEANUP_NOT_CONFIRMED')
                # Loss of activity is bracketed by the operator prompt and
                # confirmation, assuming the operator followed the instructions.
                # The actual last accepted viewer_active is not logged.
                lower=x.times[x.close]-self.clock_max-bg_wall
                upper=x.times[x.close]-self.clock_min-prompt_wall
                need(lower<=120,'BACKGROUND_WSS_CLOSE_EXCEEDS_TARGET')
                say(f'BACKGROUND_WSS_REASON={x.reason} WSS_CLOSE_FROM_BG_SECONDS_LOWER={max(0,lower):.3f} UPPER={max(0,upper):.3f}')
                say(f'FIRST_OBSERVED_IDLE_UPPER_FROM_PROMPT_SECONDS={idle_wall-prompt_wall:.3f}')
                say('BACKGROUND_WSS_120S_TARGET='+('SUPPORTED_BY_OPERATOR_BRACKET' if upper<=120 else 'NOT_PROVEN'))
                say('LAST_ACCEPTED_ACTIVITY=NOT_OBSERVED ACTIVITY_100S_LEASE_TIMING=NOT_INDEPENDENTLY_PROVEN REGISTRY_RETIREMENT=NOT_DIRECTLY_EXPOSED')
                return x.owner,len(self.logs)
            time.sleep(1)

    def foreground(self,owner,offset):
        self.phase='FOREGROUND'
        start=time.monotonic(); ui_ready=False; stable=0
        say('RETURN_SAME_APP_NOW — вернитесь в то же Mini App. НЕ нажимайте Открыть. Введите ui-ready, ui-not-ready или ui-video по факту.')
        while time.monotonic()-start<35:
            cmd=self.command()
            try:
                s,x=self.poll(offset,owner)
            except Hold as exc:
                if cmd=='ui-ready' and str(exc)=='RUNTIME_NOT_PREVIEW_READY':
                    say('UI_READY_REPORTED_WITH_BACKEND_NOT_READY=OBSERVED_IN_SAME_POLL')
                raise
            need(x.op is None and len(self.logs)==offset,'UNEXPECTED_SESSION_OR_LOG_ON_RESUME')
            need(s['idle'],'RESUME_NOT_IDLE')
            if cmd is not None:
                need(cmd in ('ui-ready','ui-not-ready','ui-video'),'OPERATOR_PHASE_MISMATCH')
                need(cmd!='ui-video','VIDEO_ON_RESUME_WITHOUT_EXPLICIT_OPEN')
                ui_ready=cmd=='ui-ready'; stable=0
            if ui_ready:
                stable+=1
                if stable>=3:
                    self.conflict()
                    s,x=self.poll(offset,owner,True)
                    need(s['idle'] and len(self.logs)==offset,'SECOND_ADMISSION_DRIFT')
                    need(time.monotonic()-start<35,'FOREGROUND_DEADLINE')
                    say('SECOND_OPEN_ARMED — теперь разрешено ОДНО явное повторное открытие Entrance.')
                    return
            time.sleep(1)
        raise Hold('FOREGROUND_UI_OR_READINESS_NOT_CONFIRMED')

    def close_second(self,owner,offset):
        self.phase='FINAL_CLOSE'
        start=time.monotonic(); close_wall=time.time(); confirmed=False; stable=0
        say('CLOSE_SECOND_NOW — закройте просмотр штатной кнопкой; затем введите closed + Enter.')
        while time.monotonic()-start<40:
            s,x=self.poll(offset,owner); cmd=self.command()
            if cmd is not None:
                need(cmd=='closed' and not confirmed,'OPERATOR_PHASE_MISMATCH')
                confirmed=True
            if x.terminal_seen:
                self.terminal_after(x,close_wall)
            if x.proven and confirmed:
                need(x.close_elapsed()>=25,'SECOND_VIEW_DURATION')
                stable=stable+1 if s['idle'] else 0
                if stable>=3:
                    s,x=self.poll(offset,owner,True)
                    need(s['idle'] and x.proven,'FINAL_DRIFT')
                    say(f'FINAL_NATIVE_RELEASED=PASS FINAL_IDLE=PASS WSS_REASON={x.reason}')
                    say('OWNER_MOVING_VIDEO_AND_MANUAL_CLOSE=CONFIRMED')
                    need(x.normal_manual_close(),'FINAL_SOURCE_OR_REGISTRY_EVIDENCE_PARTIAL')
                    return
            time.sleep(1)
        raise Hold('FINAL_TERMINAL_TIMEOUT')

    def run(self):
        self.arm(); self.view(1,0)
        owner,offset=self.background(); self.foreground(owner,offset)
        self.phase='SECOND_VIEW'; self.view(2,offset,owner)
        say('SECOND_SESSION_OPEN_AFTER_REGISTRY_ACQUIRE=OBSERVED')
        self.close_second(owner,offset)
        signal.alarm(0)
        say('A5A_OBSERVER=PASS_SCOPED_EVIDENCE REGISTRY_RETIREMENT_DIRECT=NOT_OBSERVED ACTIVITY_LEASE_EXACT_TIMING=NOT_PROVEN')

    def final_readback(self):
        if not self.armed: return
        signal.alarm(30)
        try: self.scan()
        except Exception: say('FINAL_LOG_READBACK=PARTIAL_OR_UNAVAILABLE')
        try:
            s=self.v['snap'](False)
            say(f'FINAL_READBACK PREVIEW_READY={s["preview_ready"]} IDLE={s["idle"]} RESERVATION={s["marker"]} SAME_EPOCH={s["epoch"]==self.epoch}')
        except Exception: say('FINAL_STATE_READBACK=UNAVAILABLE')
        finally: signal.alarm(0)


def background_timing_selftest():
    from unittest.mock import patch
    from types import SimpleNamespace
    import contextlib, io
    # confirm time, terminal time, valid proof, expected reason (None = success).
    cases=[
        (0,5,True,None),(44,5,True,None),(45,5,True,None),
        (46,5,True,'BACKGROUND_CONFIRM_LATE'),
        (None,5,True,'BACKGROUND_CONFIRM_TIMEOUT'),
        (5,140,True,'BACKGROUND_CLEANUP_NOT_CONFIRMED'),
        (5,6,False,'BACKGROUND_TERMINAL_OR_SOURCE_PROOF_INCOMPLETE'),
    ]
    for confirm,terminal,valid,expected in cases:
        o=Observer(); o.clock_min=0; o.clock_max=0
        now=[0.0]; wall=1_000_000.0; sent=[False]
        def poll(*_):
            done=now[0]>=terminal
            x=SimpleNamespace(
                terminal_seen=done,proven=done,
                normal_background=lambda:valid,close_elapsed=lambda:30,
                times=[wall+terminal],close=0,reason='client_close',
                first_terminal_wall=lambda:wall+terminal,owner=123,
            )
            return {'idle':done},x
        def command():
            if confirm is not None and now[0]>=confirm and not sent[0]:
                sent[0]=True
                return 'bg'
        o.poll=poll; o.command=command
        capture=io.StringIO()
        with patch.object(time,'monotonic',lambda:now[0]),patch.object(time,'time',lambda:wall+now[0]),patch.object(time,'sleep',lambda delay:now.__setitem__(0,now[0]+delay)),contextlib.redirect_stdout(capture):
            try:
                result=o.background()
            except Hold as exc:
                need(expected is not None and str(exc)==expected,'OFFLINE_BACKGROUND_UNEXPECTED_HOLD')
            else:
                need(expected is None and result==(123,0) and now[0]>=confirm+BG_DWELL_SECONDS,'OFFLINE_BACKGROUND_EARLY_RETURN')
                need('BACKGROUND_REMAINING_SECONDS=' in capture.getvalue(),'OFFLINE_BACKGROUND_COUNTDOWN')
        if confirm is None or confirm>=44:
            need('WAITING_FOR_BG' in capture.getvalue(),'OFFLINE_BG_CONFIRM_REMINDER')
    say('OFFLINE_BACKGROUND_ATTEMPT2_TIMING_SELFTEST=PASS')

def prior_attempt_selftest():
    from pathlib import Path
    from tempfile import TemporaryDirectory
    with TemporaryDirectory() as d:
        path=Path(d)/'prior'; value=b'2000-01-01T00:00:00Z\n'; digest=hashlib.sha256(value).hexdigest()
        path.write_bytes(value); path.chmod(0o600)
        verify_prior_attempt(str(path),digest,os.geteuid())
        path.write_bytes(b'2000-01-02T00:00:00Z\n')
        try: verify_prior_attempt(str(path),digest,os.geteuid())
        except Hold as e: need(str(e)=='PRIOR_ATTEMPT_MARKER_IDENTITY','OFFLINE_PRIOR_MARKER_REASON')
        else: raise Hold('OFFLINE_PRIOR_MARKER_FALSE_ADMISSION')
        need(path.read_bytes()==b'2000-01-02T00:00:00Z\n','OFFLINE_PRIOR_MARKER_MUTATED')
        path.unlink()
        try: verify_prior_attempt(str(path),digest,os.geteuid())
        except Hold as e: need(str(e)=='PRIOR_ATTEMPT_MARKER_UNAVAILABLE','OFFLINE_PRIOR_MARKER_REASON')
        else: raise Hold('OFFLINE_PRIOR_MARKER_ABSENCE_ADMITTED')
    say('OFFLINE_PRIOR_ATTEMPT_MARKER_SELFTEST=PASS')

def selftest():
    # Actual evaluator + log filter, synthetic only; no host or network calls.
    import io
    def r(msg,i): return f'2026-12-15T20:20:{i:02d}.000000000Z '+msg
    def event(name,elapsed,units=1):
        return f'COMELIT_MINIAPP_WEBCODECS entity=camera.comelit_entrance event={name} elapsed_ms={elapsed} units={units} bytes=4096'
    def session(reason='viewer_inactive',owner=1,join=True):
        seq=[event('session_open',100,0),event('first_binary',1900)]
        if reason=='client_close': seq.append(event('client_close',29900))
        seq.extend([event('source_cancel_requested',29900),f'Comelit preview first terminal owner={owner} LOCAL_STOP NONE NONE NONE OPEN_FLUSHED AFTER_RTP',f'Comelit preview terminal owner={owner} cause=LOCAL_STOP outcome=released'])
        if join: seq.extend([event('media_release_returned',30100),event('source_task_joined',30101)])
        seq.extend([event('session_close',30110),f'COMELIT_MINIAPP_WEBCODECS_SUMMARY entity=camera.comelit_entrance units=800 keyframes=8 bytes=80000 errors=0 reason={reason}'])
        return [r(m,i) for i,m in enumerate(seq)]
    a=session(); x=Session(a); assert x.normal_background() and x.owner==1
    assert Session(session('client_close')).normal_background()
    assert Session(session('intercom_media_ended',2),1).normal_manual_close()
    assert not Session(session(join=False)).normal_background()
    assert not Session(session('intercom_media_ended',2,False),1).normal_manual_close()
    assert not Session(a[:2]).terminal_seen
    for rows,prior in [(a+a,None),(a,1),(a+[r('Comelit preview RELEASE unconfirmed',20)],None),(a[:1]+a[2:],None)]:
        # Missing binary is partial rather than automatically a failure.
        try:
            x=Session(rows,prior)
            assert rows==a[:1]+a[2:] and not x.proven
        except Hold:
            assert rows!=a[:1]+a[2:]
    compile(FILTER,'filter','exec'); compile(EXTRA_NEW.strip().replace('\n        ','\n'),'extra-shape','exec',flags=ast.PyCF_ONLY_AST)
    subprocess.run(['/bin/sh','-n'],input=SCAN.encode(),check=True)
    pat=r'COMELIT_MINIAPP_WEBCODECS entity=camera\.comelit_entrance event=[a-z_]+ elapsed_ms=[0-9]+ units=[0-9]+ bytes=[0-9]+'
    raw=(a[0]+' secret-not-to-return\n2026-12-15T20:20:01Z private-unrelated\n').encode()
    out=subprocess.run([sys.executable,'-I','-B','-c',FILTER,pat],input=raw,capture_output=True,check=True).stdout.decode()
    assert out.strip()==a[0] and 'secret-not-to-return' not in out
    assert gitblob(b'abc')=='f2ba8f84ab5c1bce84a7b441cb1959cfc7093b7f'
    v2,raw,tree=embedded_inputs()
    compile(v2,'embedded_pinned_v2','exec')
    ast.parse(raw)
    for mutation in ('blob','mode','remove','duplicate','root'):
        bad=json.loads(json.dumps(tree))
        item=next(e for e in bad['tree'] if e['type']=='blob')
        if mutation=='blob': item['sha']='0'*40
        elif mutation=='mode': item['mode']='100755' if item['mode']=='100644' else '100644'
        elif mutation=='remove': bad['tree'].remove(item)
        elif mutation=='duplicate': bad['tree'].append(dict(item))
        else: bad['sha']='0'*40
        try: verify_git_tree(bad)
        except Hold: pass
        else: raise Hold('OFFLINE_EMBEDDED_TREE_FALSE_ADMISSION')
    say('OFFLINE_EMBEDDED_PINNED_INPUTS_SELFTEST=PASS')
    board_snapshot_selftest()
    prior_attempt_selftest()
    background_timing_selftest()
    for path,mode in (
        ('native/comelit-v4',0o755),('native/comelit-media',0o755),
        ('native/lib/libidn2.so.0',0o644),('native/lib/libgnutls.so.30',0o644),
        ('manifest.json',0o644),('__init__.py',0o644),
    ):
        assert installed_mode(path)==mode
    # Installed-file comparison remains exact, including content and modes.
    expected={'native/comelit-v4':['blob-v4',installed_mode('native/comelit-v4')],
              'native/lib/libidn2.so.0':['blob-lib',installed_mode('native/lib/libidn2.so.0')]}
    assert expected=={'native/comelit-v4':['blob-v4',0o755],'native/lib/libidn2.so.0':['blob-lib',0o644]}
    assert expected!={**expected,'native/lib/libidn2.so.0':['blob-lib',0o755]}
    assert expected!={**expected,'native/comelit-v4':['blob-changed',0o755]}
    assert expected!={**expected,'native/comelit-v4':['blob-v4',0o644]}
    assert expected!={'native/comelit-v4':expected['native/comelit-v4']}
    assert expected!={**expected,'extra.py':['blob-extra',0o644]}
    say('OFFLINE_INSTALLED_MODE_PROJECTION_SELFTEST=PASS')
    say('OFFLINE_EVALUATOR_AND_FILTER_SELFTEST=PASS')


def alarm(*_): raise Hold('OBSERVER_HARD_DEADLINE')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--selftest',action='store_true'); modes.add_argument('--preflight',action='store_true'); modes.add_argument('--run-authorized',action='store_true')
    args=parser.parse_args()
    if args.selftest: selftest(); return 0
    os.umask(0o077); signal.signal(signal.SIGALRM,alarm)
    o=Observer()
    try:
        with open(LOCK,'a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            try:
                signal.alarm(180)
                if args.preflight:
                    o.preflight(); say('A5A_ARMED=NO'); return 0
                o.run(); return 0
            except BaseException as e:
                reason=str(e) if isinstance(e,Hold) or ('Hold' in o.v and isinstance(e,o.v['Hold'])) else type(e).__name__
                if not re.fullmatch(r'[A-Za-z0-9_]{1,100}',reason): reason='SANITIZED_ERROR'
                signal.alarm(0)
                say(f'A5A=HOLD PHASE={o.phase} REASON={reason} ATTEMPT_CONSUMED={o.armed}')
                say('NO_MORE_OPEN — не открывайте камеру повторно; если просмотр ещё открыт, закройте его штатно.')
                o.final_readback(); return 1
    except BlockingIOError:
        say('A5A=HOLD REASON=OPERATOR_LOCK_BUSY'); return 1
    finally:
        signal.alarm(0)
        say('SCRIPT_MEDIA_OPEN_REQUESTS=0 SCRIPT_RING_DOOR_GATE_ACTIONS=0 HA_MUTATIONS=0 NO_RETRY=YES')

if __name__=='__main__': raise SystemExit(main())
