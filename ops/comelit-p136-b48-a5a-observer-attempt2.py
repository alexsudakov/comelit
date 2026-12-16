#!/usr/bin/env python3
"""P136 b48 A5a attempt 2: passive, one-shot, owner-operated observer. Not product VERIFY.

--selftest is offline. --preflight is read-only and never arms.
--run-authorized is ONLY for a separately authorized A5a. No scripted media opens.
The host TTY is used to confirm manual actions; no secrets are printed.
"""
import argparse
import ast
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
import urllib.request

BASE = 'https://raw.githubusercontent.com/alexsudakov/comelit/'
V2_URL = BASE+'550d2f163348b63a3f5b9e44bbae6b115427ec6c/ops/comelit-p136-b48-test-a-observer.py'
V2_SHA = '870c465d47c9470aac258fac19717478054feff1aa26513bf4bb1feb39c32d86'
V2_BLOB = '3f883fe7f3f1b8e4333d770ba9039800c544b942'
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

def get(url):
    with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'comelit-b48-a5a-observer'}),timeout=30) as f:
        data=f.read(1024*1024+1)
    need(len(data)<=1024*1024,'DOWNLOAD_TOO_LARGE')
    return data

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
        data=get(V2_URL)
        need(hashlib.sha256(data).hexdigest()==V2_SHA and gitblob(data)==V2_BLOB,'V2_IDENTITY')
        self.v={'__name__':'readonly'}
        exec(compile(data,'pinned_v2','exec'),self.v)
        v=self.v
        need(v['TREE']==TREE and v['V4']==V4 and v['MEDIA']==MEDIA,'V2_PIN_DRIFT')
        raw=v['get'](v['TOOL']); need(gitblob(raw)==v['PIN'],'BASE_TOOL_IDENTITY')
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
        tree=json.loads(get('https://api.github.com/repos/alexsudakov/comelit/git/trees/'+TREE+'?recursive=1'))
        need(tree['sha']==TREE and tree['truncated'] is False,'TREE_IDENTITY')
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
        say('OBSERVER_SOURCE_IDENTITY=PASS NESTED_SYNTAX=PASS')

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
