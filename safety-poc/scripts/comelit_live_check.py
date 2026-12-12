#!/usr/bin/env python3
"""Passive, single-operation Comelit field diagnostic, Proxmox host (Linux/root).
No HA API writes, no socket sends, no raw capture file. Owner operates UI.
"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import select
import socket
import struct
import subprocess
import sys
import time


def be(b): return int.from_bytes(b, 'big')
def le(b): return int.from_bytes(b, 'little')
def emit(key, **data): print(key+' '+json.dumps(data, sort_keys=True), flush=True)


def ctp(b):
    if len(b)<32 or b[1]!=0x18: return None
    n=be(b[6:8]); end=8+n+(-n%4)
    if len(b)!=end+24 or b[end:end+4]!=b'\xff'*4 or any(b[8+n:end]): return None
    return (b[0],be(b[2:4]),b[4],b[5],n,be(b[8:10]) if n>=2 else -1,
            b[8:8+n],b[end+4:end+14],b[end+14:end+24])


def vip(q): return len(q)>=8 and q[:2]==b'\0\x06' and le(q[2:4])+8==len(q)
def pseudo(q): return len(q)>=24 and q[:4]==b'\0'*4 and q[4:8]!=b'\x21\x12\xa4\x42'


def rtp(q):
    if len(q)<12 or q[0]>>6!=2 or q[1]&127 not in (8,99): return None
    h=12+4*(q[0]&15)
    if len(q)<h: return None
    if q[0]&16:
        if len(q)<h+4: return None
        h+=4+4*be(q[h+2:h+4])
    pad=q[-1] if q[0]&32 else 0
    if (q[0]&32 and not pad) or len(q)-pad<=h: return None
    return q[1]&127,be(q[2:4]),be(q[4:8]),be(q[8:12])


# Read-only HA guest inspection. Never read credentials, process argv or marker contents.
GUEST = r'''
import os,json,hashlib,pathlib,sqlite3,sys,time
root=pathlib.Path('/config/custom_components/comelit')
bin=root/'native/comelit-v4'
marker=pathlib.Path('/config/.storage/comelit.media-reservation')
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
version=json.loads((root/'manifest.json').read_text())['version']
h=sha(bin); procs=[]
for p in pathlib.Path('/proc').iterdir():
    if not p.name.isdigit(): continue
    try:
        ex=os.readlink(p/'exe')
        if os.path.basename(ex).removesuffix(' (deleted)')!='comelit-v4': continue
        start=(p/'stat').read_text().rsplit(')',1)[1].split()[19]
        procs.append([int(p.name),start,sha(p/'exe')==h])
    except (OSError,IndexError): continue
ring={'cursor':None,'count_since':None}
try:
    db=sqlite3.connect('file:/config/home-assistant_v2.db?mode=ro',uri=True,timeout=1)
    try:
        db.execute('PRAGMA query_only=ON')
        q=' FROM events e JOIN event_types t ON e.event_type_id=t.event_type_id WHERE t.event_type=?'
        ring['cursor']=db.execute('SELECT COALESCE(MAX(e.event_id),0)'+q,('comelit_ring',)).fetchone()[0]
        if len(sys.argv)>1:
            ring['count_since']=db.execute('SELECT COUNT(*)'+q+' AND e.event_id>?',('comelit_ring',int(sys.argv[1]))).fetchone()[0]
    finally: db.close()
except (sqlite3.Error,OSError,ValueError): pass
print(json.dumps({'version':version,'native_sha256':h,'helpers':sorted(procs),'reservation':os.path.lexists(marker),'ring_recorder':ring,'clock':int(time.time())}))
'''


def guest(vmid, cursor=None):
    cmd=['qm','guest','exec',str(vmid),'--timeout','20','--','docker','exec','homeassistant','python3','-c',GUEST]
    if cursor is not None:cmd.append(str(int(cursor)))
    p=subprocess.run(cmd,capture_output=True,timeout=30)
    if p.returncode: raise RuntimeError('QGA_EXEC_FAILED')
    j=json.loads(p.stdout)
    if not j.get('exited') or j.get('exitcode')!=0: raise RuntimeError('GUEST_INSPECTION_FAILED')
    if j.get('out-truncated') or j.get('err-truncated'): raise RuntimeError('GUEST_OUTPUT_TRUNCATED')
    x=json.loads(j['out-data'])
    if not re.fullmatch(r'[0-9A-Za-z.\-]{1,40}',x['version']) or not re.fullmatch('[0-9a-f]{64}',x['native_sha256']): raise RuntimeError('GUEST_IDENTITY_INVALID')
    return x



def guest_diagnostics(vmid,since):
    # Filter inside guest: never return arbitrary docker log lines.
    pattern=(r'Comelit preview control ACK \(seen=[0-9]{1,10}, rejected=[0-9]{1,10}, queued=[0-9]{1,10}, flushed=[0-9]{1,10}\)'
             r'|Comelit preview RELEASE unconfirmed \(invalid envelope=(True|False), other transaction=(True|False), unexpected ACK=(True|False), other response=(True|False)\)')
    timestamp = datetime.fromtimestamp(since, timezone.utc).isoformat()
    run = (
        'set -o pipefail; docker logs --since "$1" homeassistant 2>&1 | '
        'COMELIT_LOG_PATTERN="$2" awk '
        "'match($0, ENVIRON[\"COMELIT_LOG_PATTERN\"]) "
        "{if (++n <= 20) print substr($0, RSTART, RLENGTH)} END {print n+0}'"
    )
    cmd = ['qm', 'guest', 'exec', str(vmid), '--timeout', '20', '--',
           '/bin/sh', '-c', run, 'diagnostic', timestamp, pattern]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=30)
        if result.returncode:
            emit('HA_DIAGNOSTICS', status='BLOCKED', reason='QGA_EXEC_FAILED')
            return
        payload = json.loads(result.stdout)
        if (not payload.get('exited') or payload.get('exitcode') != 0
                or payload.get('out-truncated') or payload.get('err-truncated')):
            emit('HA_DIAGNOSTICS', status='BLOCKED', reason='GUEST_LOG_FILTER_FAILED')
            return
        *messages, count = payload.get('out-data', '').splitlines()
        if not re.fullmatch(r'[0-9]+', count) or any(
                not re.fullmatch(pattern, line) for line in messages):
            raise ValueError('malformed filtered output')
        emit('HA_DIAGNOSTICS', status='OBSERVED' if messages else 'NOT_OBSERVED',
             messages=messages, count=int(count))
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        emit('HA_DIAGNOSTICS', status='BLOCKED', reason='INVALID_OR_UNAVAILABLE_QGA_OUTPUT')


def mac_for(vmid,net):
    p=subprocess.run(['qm','config',str(vmid)],capture_output=True,check=True,timeout=10,text=True)
    m=re.search(r'^net'+str(net)+r':\s*[^=\n]+=([0-9a-fA-F:]{17})(?:,|$)',p.stdout,re.M)
    if not m: raise RuntimeError('VM_MAC_NOT_FOUND')
    return bytes.fromhex(m.group(1).replace(':',''))


class Capture:
    def __init__(self,mac):
        self.mac=mac; self.segments=defaultdict(list); self.direct=defaultdict(list)
        self.media=defaultdict(list); self.n=0; self.used=0; self.fragments=0;self.udp=0;self.control_flags=defaultdict(list);self.selected_flow=None;self.incoming=0
    def feed(self,t,x):
        self.n+=1
        if len(x)<14: return
        src,dst=x[6:12],x[:6]
        if src==self.mac and dst!=self.mac: d=0
        elif dst==self.mac and src!=self.mac: d=1
        else: return
        typ=be(x[12:14]); p=14
        while typ in (0x8100,0x88a8) and len(x)>=p+4: typ=be(x[p+2:p+4]);p+=4
        x=x[p:]
        if typ!=0x800 or len(x)<20 or x[0]>>4!=4 or x[9]!=17:return
        if be(x[6:8])&0x3fff:self.fragments+=1;return
        h=(x[0]&15)*4; e=be(x[2:4])
        if h<20 or e<h+8 or e>len(x):return
        u=x[h:e];n=be(u[4:6])
        if n<8 or n>len(u):return
        self.udp+=1
        a=(x[12:16],be(u[:2]));b=(x[16:20],be(u[2:4]));flow=(a,b) if d==0 else (b,a)
        q=u[8:n]
        if vip(q):
            ch=le(q[4:8]);r=rtp(q[8:])
            if r:
                self.media[flow].append((t,self.n,d,ch,*r));self.used+=64
            else:
                self.direct[flow].append((t,self.n,0,d,ch,q[8:]));self.used+=len(q)+64
        elif pseudo(q):
            if q[13]&6:self.control_flags[flow].append(t)
            elif len(q)>24:
                self.segments[flow].append((t,self.n,d,be(q[4:8]),q[24:]));self.used+=len(q)+64
        if self.used>4*1024*1024:raise RuntimeError('CAPTURE_MEMORY_LIMIT')
    def frames(self,flow):
        frames=list(self.direct[flow]); gaps=conflicts=duplicates=0
        for d in (0,1):
            cells={}
            for t,i,dd,seq,b in self.segments[flow]:
                if dd!=d:continue
                for off,v in enumerate(b):
                    k=seq+off
                    if k in cells:
                        if cells[k][0]!=v:conflicts+=1
                        else:duplicates+=1
                    else:cells[k]=(v,t,i)
            pos=sorted(cells); chunks=[];start=0
            for j in range(1,len(pos)):
                if pos[j]!=pos[j-1]+1:chunks.append(pos[start:j]);start=j;gaps+=1
            if pos:chunks.append(pos[start:])
            for chunk in chunks:
                rows=[cells[k] for k in chunk];b=bytes(r[0] for r in rows);off=0
                # The persistent registration can predate capture: discard partial leading frame.
                while off+8<=len(b):
                    j=b.find(b'\0\x06',off)
                    if j<0 or j+8>len(b):break
                    n=le(b[j+2:j+4]);end=j+8+n
                    if not 0<n<=4096 or end>len(b):off=j+1;continue
                    body=b[j+8:end];ch=le(b[j+4:j+8]);r=ctp(body)
                    ctl=ch==0 and ((body[:2]==b'\xef\x01' and (le(body[2:4]),le(body[4:8]),len(body)) in ((3,2,10),(4,4,12))) or (body[:2]==b'\xcd\xab' and len(body) in (12,15)))
                    if r or ctl:
                        span=rows[j:end];frames.append((max(x[1] for x in span),max(x[2] for x in span),j,d,ch,body));off=end
                    else:off=j+1
        frames.sort(key=lambda f:f[:3]);return frames,gaps,conflicts,duplicates


def matching_ack(events,e,delta):
    _,t,i,d,ch,r=e
    for a in events:
        o,ta,ia,da,cha,ra=a
        if o<=e[0] or not 0<=ta-t<=8:continue
        if da!=d and cha==ch and ra[0]==0 and ra[4]==0 and ra[1]==(r[1]^0x8000) and ra[3]==(r[2]+delta)%256 and ra[7:9]==(r[8],r[7]):return a
    return None


def group_nonempty_data(events):
    """Group same-sequence, same-body retries regardless of their piggyback ACK."""
    latest = {}
    grouped = {}
    for event in events:
        _, _, _, direction, _, msg = event
        if msg[0] not in (0x40, 0x60) or not msg[4]:
            continue
        last = latest.get(direction, msg[2])
        distance = (msg[2] - last % 256 + 128) % 256 - 128
        absolute = last + distance
        latest[direction] = max(last, absolute)
        grouped.setdefault((direction, absolute, msg[0], msg[6]), []).append(event)
    return list(grouped.values())


def control_observations(ctx, first, media, origin):
    grouped = group_nonempty_data(ctx)

    def ack_for(group):
        for copy in group:
            ack = matching_ack(ctx, copy, 1)
            if ack is not None:
                return ack
        return None

    def summarize(groups):
        return {
            'unique': len(groups),
            'retransmissions': sum(len(group) - 1 for group in groups),
            'matching_ack': sum(ack_for(group) is not None for group in groups),
        }

    controls = [g for g in grouped if g[0][3] == 1 and g[0][5][4:6] == (2, 12)]
    before = summarize([g for g in controls if g[0][0] < first[0]])
    after = summarize([g for g in controls if g[0][0] > first[0]])
    emit('H2_CONTROL', before_open=before, after_open=after)

    shorts = [g for g in grouped if g[0][5][4:6] == (10, 17) and g[0][5][6][2] in (0x18, 0x98)]
    opens = [g[0] for g in shorts if g[0][5][6][2] == 0x18]
    stops = [g[0] for g in shorts if g[0][5][6][2] == 0x98]
    audio = any(
        x[2] == 1 and x[4] == 8 and x[3] == le(e[5][6][8:10]) and x[0] >= e[1]
        and not any(e[1] < stop[1] <= x[0] and stop[3] == e[3]
                    and stop[5][6][8:10] == e[5][6][8:10] for stop in stops)
        for x in media for e in opens
    )
    emit('H3_SHORT_MEDIAREQ', tx=summarize([g for g in shorts if not g[0][3]]),
         rx=summarize([g for g in shorts if g[0][3]]),
         before_open=summarize([g for g in shorts if g[0][0] < first[0]]),
         after_open=summarize([g for g in shorts if g[0][0] > first[0]]), pt8=audio)

    short_ack_complete = all(ack_for(g) is not None for g in shorts if g[0][3])
    first_gap = next((g for g in grouped if g[0][3] == 1 and ack_for(g) is None), None)
    if first_gap is None:
        emit('PEER_DATA_ACK', status='ALL_MATCHED')
        return short_ack_complete
    packet = first_gap[0]
    msg = packet[5]
    subsequent = [event[5][3] for event in ctx if event[0] > packet[0] and not event[3]]
    emit('PEER_DATA_ACK', status='FIRST_WITHOUT_EXACT_EMPTY_ACK',
         t_ms=round((packet[1] - origin) * 1000), opcode=hex(msg[5]),
         sequence=msg[2], expected=(msg[2] + 1) % 256,
         actual_outgoing=list(dict.fromkeys(subsequent))[:12], retries=len(first_gap) - 1)
    return short_ack_complete


def analyze(capture,after,scenario,drops):
    candidates=[]
    for flow in set(capture.segments)|set(capture.direct):
        frames,gaps,conflicts,duplicates=capture.frames(flow);events=[];controls=[]
        for o,(t,i,j,d,ch,b) in enumerate(frames):
            r=ctp(b)
            if r:events.append((o,t,i,d,ch,r))
            if ch==0 and b[:2]==b'\xef\x01' and (le(b[2:4]),le(b[4:8]),len(b)) in ((3,2,10),(4,4,12)):
                controls.append((o,t,i,d,le(b[2:4]),le(b[8:10]),le(b[10:12]) if len(b)==12 else -1))
            elif ch==0 and b[:2]==b'\xcd\xab':
                if len(b)==15 and le(b[2:4])==1 and le(b[4:8])==7 and b[8:12]==b'RTPC' and b[14]==1:
                    controls.append((o,t,i,d,1,le(b[12:14]),-1))
                elif len(b)==12 and le(b[2:4])==2 and le(b[4:8])==4:
                    controls.append((o,t,i,d,2,le(b[8:10]),le(b[10:12])))
        inv=[e for e in events if e[3]==0 and e[5][0]==0xc0 and e[5][4:6]==(40,1)]
        if inv:candidates.append((flow,events,controls,inv,gaps,conflicts,duplicates))
    if len(candidates)!=1:
        emit('RESULT=BLOCKED',reason='NO_UNIQUE_OUTGOING_PREVIEW_LANE',candidate_lanes=len(candidates));return 2
    flow,events,ctl,inv,gaps,conflicts,dup=candidates[0]
    # Collapse identical INVITE retransmission only within a single observed lane.
    unique={}
    for e in inv:unique.setdefault((e[4],e[5][1],e[5][2],e[5][6],e[5][7],e[5][8]),e)
    if len(unique)!=1 or gaps or conflicts or drops or capture.fragments:
        emit('RESULT=BLOCKED',reason='AMBIGUOUS_OR_INCOMPLETE_CAPTURE',preview_invites=len(unique),gaps=gaps,conflicts=conflicts,drops=drops,ipv4_fragments=capture.fragments);return 2
    capture.selected_flow=flow;start=next(iter(unique.values()));base=start[5];ctx=[]
    for e in events:
        r=e[5]
        if e[0]<start[0] or e[4]!=start[4]:continue
        if (e[3]==0 and r[1]==base[1] and r[7:9]==base[7:9]) or (e[3]==1 and r[1]==base[1]^0x8000 and r[7:9]==(base[8],base[7])):ctx.append(e)
    def media(e,n,action):return e[5][4:6]==(n,17) and e[5][6][2]==action
    opens=[e for e in ctx if e[3]==0 and media(e,26,20)]
    empty=[e for e in ctx if e[5][0]==64 and e[5][4]==0]
    release=[e for e in ctx if (e[5][5]==14 and e[5][4]>=2 and e[5][0] in (0x40,0x20,0x60)) or (e[3]==1 and e[5][0]==64 and e[5][4:6]==(14,0x70) and e[5][6][12]==1)]
    emit('WIRE_SCOPE',ctp=len(ctx),retransmitted_bytes=dup,preview_invites=1)
    # Only scalar protocol data; no body, endpoint, connection or channel values.
    for e in ctx:
        r=e[5]; action=r[6][2] if r[5]==17 and r[4] in (10,26) else None
        emit('CTP',t_ms=round((e[1]-start[1])*1000),direction='HA_TX' if e[3]==0 else 'HA_RX',flags=hex(r[0]),seq=r[2],ack=r[3],length=r[4],opcode=hex(r[5]) if r[5]>=0 else None,action=hex(action) if action is not None else None)
    if not opens:
        emit('H1_H6=BLOCKED',reason='NO_VIDEO_OPEN');emit('RESULT=BLOCKED',reason='NO_VIDEO_OPEN');return 2
    first=opens[0];ch=le(first[5][6][8:10])
    if len({le(e[5][6][8:10]) for e in opens})!=1:
        emit('RESULT=BLOCKED',reason='VIDEO_CHANNEL_CHANGED');return 2
    alloc=[e for e in ctl if e[3]==0 and e[4:6]==(1,ch) and start[0]<e[0]<first[0]]
    alloc_ack=next((e for e in ctl if alloc and e[3]==1 and e[4:7]==(2,ch,0) and alloc[0][0]<e[0]<first[0]),None)
    v=[x for x in capture.media[flow] if x[0]>=first[1] and x[2:5]==(1,ch,99)]
    streams={x[7] for x in v};span=v[-1][0]-v[0][0] if v else 0
    if len(streams)>1:emit('RESULT=BLOCKED',reason='MULTIPLE_VIDEO_SSRC');return 2
    emit('VIDEO',packets=len(v),span_s=round(span,3),first_after_open_s=round(v[0][0]-first[1],3) if v else None,last_after_open_s=round(v[-1][0]-first[1],3) if v else None,max_gap_s=round(max((b[0]-a[0] for a,b in zip(v,v[1:])),default=0),3))
    periodic=[e for e in opens[1:] if e[1]-first[1]>=5]
    emit('H1_EMPTY_DATA',status='OBSERVED' if empty else 'NOT_OBSERVED',count=len(empty),matching_ack=sum(matching_ack(ctx,e,0)!=None for e in empty),from_peer=sum(e[3]==1 for e in empty),open_repeat_after_s=[round(e[1]-first[1],3) for e in periodic],empty_after_open_s=[round(e[1]-first[1],3) for e in empty],video_target_75s=span>=75,repeat_matching_ack=sum(matching_ack(ctx,e,1)!=None for e in periodic),repeat_to_last_rtp_s=[round(v[-1][0]-e[1],3) for e in periodic] if v else [])
    short_ack_complete = control_observations(ctx, first, capture.media[flow], start[1])
    rel=release[0] if release else None;ra=matching_ack(ctx,rel,1) if rel else None
    if ra and any(e[0]>rel[0] and e[0]<ra[0] and e[3]==rel[3] and e[5][4]>0 for e in ctx):ra=None
    emit('H4_RELEASE_ACK',status='MATCHED' if ra else ('UNCONFIRMED' if rel else 'NOT_OBSERVED'),direction='HA_TX' if rel and rel[3]==0 else ('HA_RX' if rel else None),ack_delay_ms=round((ra[1]-rel[1])*1000) if ra else None)
    stops=[e for e in ctx if e[3]==0 and media(e,26,148) and le(e[5][6][8:10])==ch]
    close=[e for e in ctl if e[3]==0 and e[4]==3 and e[5]==ch and e[0]>first[0]]
    ca=next((a for a in ctl if close and a[0]>close[0][0] and a[3]==1 and a[4:7]==(4,ch,0)),None)
    fin=bool(stops and stops[-1][5][0]==96)
    emit('H5_TEARDOWN',status='MATCH_OFFICIAL' if ra and ca and fin and (rel[3]==1 or close[0][0]<rel[0]) else 'DIFF_OR_INCOMPLETE',close_before_release=bool(close and rel and close[0][0]<rel[0]),release_ack=bool(ra),stop=bool(stops),stop_fin=fin,close_ack=bool(ca),allocated_channel_confirmed=bool(alloc_ack),reservation_after=after['reservation'])
    new=[e for e in events if e[0]>start[0] and e[3]==1 and e[5][0]==0xc0 and e[5][4:6]==(40,1) and (e[4],e[5][1]&0x7fff)!=(start[4],base[1]&0x7fff)]
    capture.incoming=len(new)
    emit('H6_LIFECYCLE',status='WIRE_HANDOFF_OBSERVED' if new and rel and rel[3]==1 and rel[0]<new[0][0] and stops and stops[-1][0]>new[0][0] else ('NOT_RUN' if scenario=='preview' and not new else 'INCOMPLETE'),incoming_invite_frames=len(new),ha_recorder_ring_count=after.get('ring_recorder',{}).get('count_since'),ring_count_source='RECORDER_ONLY_NOT_LIVE_BUS',repeat_preview='NOT_RUN')
    # No claim of release from disappearance of the marker, timer or RTP cessation alone.
    transport_flags=sum(t>=start[1] for t in capture.control_flags[flow])
    terminal=bool(v and ra and ca and alloc_ack and len(close)==1 and len(alloc)==1 and stops and not after['reservation'] and not transport_flags)
    emit('TERMINAL_EVIDENCE',scoped_release_ack=bool(ra),scoped_close_ack=bool(ca),allocated_channel_confirmed=bool(alloc_ack),transport_reset_or_control_frames=transport_flags,stop=bool(stops),reservation_absent=not after['reservation'],status='OBSERVED' if terminal else 'UNCONFIRMED')
    emit('H1_H6_LIVE_CAUSALITY=NOT_PROVEN',reason='single installed baseline; no controlled A/B')
    qualified = terminal and short_ack_complete and (scenario != 'preview' or span >= 75)
    emit('FIELD_CRITERIA', terminal=terminal, short_ack_complete=short_ack_complete,
         span_target_met=scenario != 'preview' or span >= 75)
    emit('RESULT='+('OBSERVATION_COMPLETE' if qualified else 'HOLD_FIELD_CRITERIA'),scenario=scenario)
    return 0 if qualified else 1


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--vmid',type=int,default=100);p.add_argument('--net',type=int,default=0);p.add_argument('--scenario',choices=['preview','handoff','repeat'],default='preview');p.add_argument('--seconds',type=int,default=145);p.add_argument('--preflight', action='store_true');p.add_argument('--expect-version');p.add_argument('--expect-sha256');a=p.parse_args()
    if not 100<=a.seconds<=180 or not 1<=a.vmid or not 0<=a.net<=31:p.error('invalid bounds')
    before=guest(a.vmid);emit('BEFORE',**before)
    if before['reservation'] or len(before['helpers'])!=1 or not before['helpers'][0][2]:raise RuntimeError('PREFLIGHT_RESERVATION_OR_HELPER_NOT_UNIQUE')
    if ((a.expect_version and before['version'] != a.expect_version)
            or (a.expect_sha256 and before['native_sha256'] != a.expect_sha256)):
        raise RuntimeError('PREFLIGHT_IDENTITY_MISMATCH')
    if a.preflight:
        guest_diagnostics(a.vmid, before['clock'] - 60)
        emit('RESULT=PREFLIGHT_PASS')
        return 0
    mac=mac_for(a.vmid,a.net);iface=f'tap{a.vmid}i{a.net}'
    with socket.socket(socket.AF_PACKET,socket.SOCK_RAW,socket.htons(3)) as s:
        s.bind((iface,0));s.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,4*1024*1024);s.setblocking(False)
        def cycle(number,initial,seconds):
            c=Capture(mac);emit('OBSERVER_READY',cycle=number,seconds=seconds,scenario=a.scenario)
            if a.scenario=='repeat':print('Если sensor.comelit_call_state=idle и никто не смотрит камеру, откройте Entrance один раз в течение 10 с. Через 15 с движущегося видео (или при первом отказе) закройте viewer. Если видео не началось за 15 с, закройте viewer. Ждите итог проверки.',flush=True)
            else:print('Если sensor.comelit_call_state=idle и никто не смотрит камеру, откройте Entrance один раз в течение 10 с. После 80 с движущегося видео или при первом отказе закройте viewer. Если видео не началось за 20 с, закройте viewer. Не повторяйте открытие.',flush=True)
            if a.scenario=='handoff':print('В этом режиме вместо ожидания 80 с: при движущемся видео через 10 с один физический звонок; не открывайте новую камеру, не нажимайте Door/Gate/Answer. Закройте viewer после перехода.',flush=True)
            t0=time.monotonic();end=t0+seconds;next_tick=20
            while time.monotonic()<end:
                if select.select([s],[],[],min(0.5,max(0,end-time.monotonic())))[0]:
                    x=s.recv(65535);c.feed(time.monotonic()-t0,x)
                elapsed=time.monotonic()-t0
                if elapsed>=next_tick:emit('CAPTURE_PROGRESS',cycle=number,elapsed_s=int(elapsed),udp=c.udp);next_tick+=20
            _,drops=struct.unpack('II',s.getsockopt(263,6,8))
            emit('CAPTURE_END',cycle=number,packets=c.n,udp=c.udp,kernel_drops=drops,raw_capture_saved=False)
            after=guest(a.vmid,initial['ring_recorder']['cursor']);emit('AFTER',cycle=number,**after)
            guest_diagnostics(a.vmid,initial['clock'])
            if initial['helpers']!=after['helpers'] or initial['native_sha256']!=after['native_sha256'] or initial['version']!=after['version']:
                raise RuntimeError('RUNTIME_IDENTITY_CHANGED')
            return analyze(c,after,a.scenario,drops),c,after
        rc,first,after=cycle(1,before,55 if a.scenario=='repeat' else a.seconds)
        if a.scenario!='repeat':return rc
        if rc or after['reservation'] or first.incoming or after['ring_recorder'].get('count_since') not in (0,None):
            emit('H6_REPEAT=HOLD',reason='FIRST_TERMINAL_OR_RING_GUARD');return rc or 1
        emit('REPEAT_GATE=PASS',reason='scoped wire evidence and reservation absent; owner may open once more')
        rc,second,end=cycle(2,after,55)
        # Same captured network tuple is compared only locally; not a global call ID.
        same=first.selected_flow is not None and first.selected_flow==second.selected_flow and not second.control_flags[second.selected_flow]
        emit('H6_REPEAT',status='OBSERVED' if rc==0 and same else 'INCOMPLETE',same_observed_lane=same,same_helper=before['helpers']==end['helpers'],both_terminal=rc==0,no_reset_observed=not second.control_flags[second.selected_flow] if second.selected_flow else False)
        return rc or (0 if same else 1)


if __name__=='__main__':
    try:sys.exit(main())
    except KeyboardInterrupt:emit('RESULT=BLOCKED',reason='OPERATOR_INTERRUPTED');sys.exit(2)
    except Exception as e:
        reason=str(e) if type(e) is RuntimeError and re.fullmatch('[A-Z_]+',str(e)) else type(e).__name__
        emit('RESULT=BLOCKED',reason=reason);sys.exit(2)
