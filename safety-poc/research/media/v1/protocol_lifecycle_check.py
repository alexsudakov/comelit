#!/usr/bin/env python3
"""Read-only research checks. Standard library only; no network, HA or device I/O.
Known classic raw-IPv4 PCAP corpus only. Never print captured data or identifiers.
"""
import argparse
import base64
import gzip
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import struct
import sys

# Frozen identities, not runtime protocol constants.
CORPUS = {
    '3e2241709ea518b277814a66c8166f52d24aae712646e9ce316e75b46363d62f': ('S12', 6296),
    '5d3733e2a41e3b175ffb4dd93373a758deae25c9a8247a43e47cff3d5fa0c8f9': ('S19A', 901),
    '107e39f517aefe3023b9c2af1047657879715ac77d7d744a1619d1155b1213cd': ('S19B', 7557),
    '5645b4b0607f746b057ce6b6603f8d6165f20167894927aca5a7c8b4b744e636': ('S23', 1510),
    '77e17b8c02aeca6feaf618d2ee2bdd1f810cc9bf28ddc61d55a9f56d3f3a6401': ('O07', 9508),
    'bf75508f7e0ef4cb0eadf5c888a624d4cb206219735f290d52a8c80117b3f8c7': ('N04A', 555),
    'a77103a1c55330b7245e33a0003b877897308efa278e48574265411327775bc5': ('N04B', 6759),
    'c6cc6cf4ca35efe25e0564bd9c025d43bb7d5253f1ce265ce078e539fc1f6ec5': ('N04C', 1863),
}


def le(b): return int.from_bytes(b, 'little')
def be(b): return int.from_bytes(b, 'big')


def ctp(b):
    if len(b) < 32 or b[1] != 0x18:
        return None
    n = be(b[6:8]); end = 8 + n + (-n % 4)
    if len(b) != end + 24 or b[end:end+4] != b'\xff'*4 or any(b[8+n:end]):
        return None
    return (b[0], be(b[2:4]), b[4], b[5], n, be(b[8:10]) if n >= 2 else -1,
            b[8:8+n], b[end+4:end+14], b[end+14:end+24])


def is_stun(q): return len(q) >= 20 and q[4:8] == b'\x21\x12\xa4\x42' and not q[0] & 0xc0

def pseudo(q): return len(q) >= 24 and q[:4] == b'\0'*4 and not is_stun(q)

def vip(q): return len(q) >= 8 and q[:2] == b'\0\x06' and le(q[2:4])+8 == len(q)


def rtp(q):
    if len(q) < 12 or q[0] >> 6 != 2 or q[1] & 127 not in (8, 99):
        return None
    h = 12 + 4*(q[0] & 15)
    if len(q) < h: return None
    if q[0] & 16:
        if len(q) < h+4: return None
        h += 4+4*be(q[h+2:h+4])
    pad = q[-1] if q[0] & 32 else 0
    if (q[0] & 32 and not pad) or len(q)-pad <= h: return None
    return q[1]&127, be(q[2:4]), be(q[4:8]), be(q[8:12])


def capture(blob, label, expected):
    if len(blob) < 24 or blob[:4] != b'\xd4\xc3\xb2\xa1' or le(blob[20:24]) != 101:
        raise ValueError('unsupported PCAP format')
    p = 24; count = 0; t0 = None; flows = defaultdict(list)
    while p < len(blob):
        if len(blob)-p < 16: raise ValueError('truncated packet header')
        sec, us, size, orig = struct.unpack_from('<IIII', blob, p); p += 16
        if p+size > len(blob) or size > orig: raise ValueError('truncated packet')
        x = blob[p:p+size]; p += size; count += 1
        t = sec+us/1e6
        if t0 is None: t0 = t
        if len(x)<20 or x[0]>>4!=4 or x[9]!=17 or be(x[6:8])&0x3fff: continue
        h = (x[0]&15)*4; e = be(x[2:4])
        if h<20 or e<h+8 or e>len(x): continue
        y=x[h:e]; l=be(y[4:6])
        if l<8 or l>len(y): continue
        src=(x[12:16],be(y[:2])); dst=(x[16:20],be(y[2:4]))
        flows[tuple(sorted((src,dst)))].append((count,t-t0,src,y[8:l]))
    if count != expected: raise ValueError('packet count mismatch')
    result={'label':label,'packets':count,'lanes':[]}
    for key, ps in flows.items():
        seg=[x for x in ps if pseudo(x[3])]; direct=[x for x in ps if vip(x[3])]
        scores=[sum(sum(a in q[24:] for a in (b'UAUT',b'UCFG',b'CTPP',b'CSPB',b'INFO',b'PUSH'))
                    for i,t,src,q in seg if src==k) for k in key]
        if not max(scores): continue
        if scores[0]==scores[1]: raise ValueError('ambiguous ViP client')
        client=key[scores.index(max(scores))]; frames=[]; dup=0
        for src in key:
            cells={}
            for i,t,a,q in seg:
                if a!=src or q[13]&6: continue
                for off,v in enumerate(q[24:]):
                    pos=be(q[4:8])+off
                    if pos in cells:
                        if cells[pos][0]!=v: raise ValueError('conflicting PseudoTCP retransmission')
                        dup+=1
                    else: cells[pos]=(v,i,t)
            if not cells: continue
            positions=sorted(cells)
            if positions[-1]-positions[0]+1!=len(positions): raise ValueError('PseudoTCP gap')
            ordered=[cells[x] for x in positions]; data=bytes(x[0] for x in ordered); j=0
            while j<len(data):
                if j+8>len(data) or data[j:j+2]!=b'\0\x06': raise ValueError('unframed ViP stream')
                n=le(data[j+2:j+4]); end=j+8+n
                if not 0<n<=4096 or end>len(data): raise ValueError('invalid ViP size')
                span=ordered[j:end]
                frames.append((min(x[2] for x in span),min(x[1] for x in span),j,0 if src==client else 1,le(data[j+4:j+8]),data[j+8:end]))
                j=end
        media=defaultdict(list)
        for i,t,src,q in direct:
            direction=0 if src==client else 1; ch=le(q[4:8]); r=rtp(q[8:])
            if r: media[(direction,ch,r[0],r[3])].append((t,i,r[1],r[2]))
            else: frames.append((t,i,0,direction,ch,q[8:]))
        frames.sort(key=lambda x:x[:3]); pairs=defaultdict(list); controls=[]
        for order,(t,i,j,d,ch,b) in enumerate(frames):
            r=ctp(b)
            if r: pairs[(ch,r[1]&0x7fff)].append((order,t,i,d,r))
            if ch==0 and b[:2]==b'\xef\x01' and len(b) in (10,12):
                op=le(b[2:4]); n=le(b[4:8])
                if (op,n,len(b)) in ((3,2,10),(4,4,12)):
                    controls.append((order,t,i,d,op,le(b[8:10]),le(b[10:12]) if op==4 else -1))
        calls=[]
        for rr in pairs.values():
            inv=[x for x in rr if x[4][5]==1 and x[4][4]==40]
            if not inv: continue
            role={}; chan={}
            def alias(m,k):
                if k not in m: m[k]=len(m)
                return m[k]
            # [order, ms, packet, dir, flags, seq, ack, len, op, action, media alias, source role, destination role, conn high bit]
            ev=[]
            for o,t,i,d,r in rr:
                f,c,s,a,n,op,body,src,dst=r
                act=body[2] if op==17 and n in (10,26) else -1
                mid=alias(chan,le(body[8:10])) if act>=0 else -1
                ev.append([o,round(t*1000),i,d,f,s,a,n,op,act,mid,alias(role,src),alias(role,dst),c>>15])
            ctl=[[o,round(t*1000),i,d,op,chan[ch],status] for o,t,i,d,op,ch,status in controls if ch in chan and o>=inv[0][0]]
            streams=[]
            for (d,ch,pt,ssrc),v in media.items():
                if ch not in chan: continue
                streams.append([d,chan[ch],pt,len(v),round(v[0][0]*1000),round(v[-1][0]*1000),len(set(x[3] for x in v))])
            calls.append({'events':ev,'close':ctl,'rtp':streams})
        result['lanes'].append({'ctp':sum(len(v) for v in pairs.values()),'dup':dup,'calls':calls})
    return result


def match_ack(events, e, consume):
    """Strictly scoped empty ACK, within bounded observation window (not a runtime timeout)."""
    return next((a for a in events if a[0]>e[0] and 0<=a[1]-e[1]<=1500 and
                 a[3]!=e[3] and a[4]==0 and a[7]==0 and a[6]==(e[5]+consume)%256 and
                 a[11]==e[12] and a[12]==e[11] and a[13]!=e[13]), None)


def selftest():
    e=[1,100,1,1,64,255,5,2,12,-1,-1,0,1,1]
    a=[2,120,2,0,0,5,0,0,-1,-1,-1,1,0,0]
    if match_ack([e,a],e,1)!=a: return False
    for field,value in ((0,0),(1,1800),(3,1),(4,64),(6,255),(7,2),(11,0),(12,1),(13,1)):
        b=a.copy();b[field]=value
        if match_ack([e,b],e,1): return False
    d=e.copy();d[7]=0;d[8]=-1
    b=a.copy();b[6]=255
    return match_ack([d,b],d,0)==b and match_ack([d,a],d,0) is None and ctp(b'\0'*32) is None


def evaluate(corpus):
    failures=[]; totals=Counter(); gaps=[]; first_data=[]; long_preview=0; four=False; overlap=False
    def check(name, passed, details):
        print(f'{name}={"PASS" if passed else "FAIL"} {details}')
        if not passed: failures.append(name)
    check('PARSER_NEGATIVE_SELFTEST',selftest(),'scoped ACK, wrong flags/roles/direction/sequence/time, wrap, malformed envelope')
    if sorted((c['label'],c['packets']) for c in corpus)!=sorted(CORPUS.values()):
        raise ValueError('sample coverage mismatch')
    check('SAMPLE_COVERAGE', True, 'frozen sample labels and counts (not a raw hash check in fixture mode)')
    for c in corpus:
        ct=Counter()
        for lane in c['lanes']:
            ct['lanes']+=1;ct['ctp']+=lane['ctp'];ct['dup']+=lane['dup'];videos=[];incoming=[];released=[]
            for call in lane['calls']:
                ev=call['events'];inv=next(e for e in ev if e[8]==1 and e[7]==40);ct['calls']+=1;ct['incoming' if inv[3] else 'outgoing']+=1
                empty=[e for e in ev if e[4]==64 and e[7]==0];ct['empty']+=len(empty);ct['empty_calls']+=bool(empty)
                ct['empty_ack']+=sum(match_ack(ev,e,0) is not None for e in empty)
                ct['empty_from_peer']+=sum(e[3]==1 for e in empty)
                gaps.extend((b[1]-a[1])/1000 for a,b in zip(empty,empty[1:]))
                op=[e for e in ev if e[3]==0 and e[8]==17 and e[7]==26 and e[9]==20]
                rel=[e for e in ev if e[8]==14 and e[7]==3]
                if inv[3]:incoming.append(inv)
                if not op: continue
                v=[r for r in call['rtp'] if r[:3]==[1,op[0][10],99]]
                if len(v)!=1: continue
                r=v[0];ct['video']+=1;ct['video_packets']+=r[3];videos.append((inv,op,r))
                print(f"VIDEO {c['label']} invite_packet={inv[2]} open_packet={op[0][2]} incoming={inv[3]} rtp={r[3]} timestamps={r[6]} duration_ms={r[5]-r[4]} first_rtp_after_open_ms={r[4]-op[0][1]}")
                if empty:first_data.append((empty[0][1]-op[-1][1])/1000)
                if inv[3]==0:
                    ct['preview']+=1
                    early=[e for e in ev if e[3]==1 and e[4]==64 and e[8]==12 and e[7]==2 and e[0]<op[0][0]]
                    ct['early_000c']+=bool(early and match_ack(ev,early[0],1) and match_ack(ev,early[0],1)[0]<op[0][0])
                    short=[e for e in ev if e[8]==17 and e[7]==10 and e[9]==24 and e[0]<op[0][0]]
                    ct['short_bidir']+=len({e[3] for e in short})==2
                    ct['short_audio_mapping']+=any(a[0]==1 and a[2]==8 and any(e[10]==a[1] for e in short) for a in call['rtp'])
                    if r[5]-r[4]>55000 and empty and all(e[1]-op[0][1]<5000 for e in op): long_preview+=1
                stop=[e for e in ev if e[3]==0 and e[8]==17 and e[7]==26 and e[9]==148 and e[10]==op[0][10]]
                ct['fin_stop']+=bool(stop and stop[-1][4]==96)
                if rel:
                    release=rel[0]; ack=match_ack(ev,release,1); ct['release_ack']+=ack is not None
                    shortstop=[e for e in ev if e[3]==0 and e[8]==17 and e[7]==10 and e[9]==152]
                    ct['stop_after_release_ack']+=bool(ack and shortstop and stop and ack[0]<shortstop[0][0]<stop[-1][0])
                    close=[z for z in call['close'] if z[4]==3 and z[3]==0 and z[5]==op[0][10] and z[0]>op[0][0]]
                    if close:
                        z=close[0]; ct['close_ack']+=any(a[4]==4 and a[3]==1 and a[5]==z[5] and a[6]==0 and a[0]>z[0] for a in call['close'])
                        if release[3]==0:
                            ct['local_release']+=1;ct['close_before_release']+=z[0]<release[0];ct['same_packet_close']+=z[2]==release[2]
                    if release[3]==1 and stop:released.append((r,release,stop[-1]))
            if c['label']=='O07' and len(videos)==4 and all(x[0][3]==0 for x in videos):four=True
            if c['label']=='N04C':
                overlap=any(r[5]<rel[1]<i[1]<stop[1] and 179<=rel[1]-r[5]<=183 and 309<=i[1]-r[5]<=313 for r,rel,stop in released for i in incoming)
        totals.update(ct);print(c['label'], 'packets='+str(c['packets']),json.dumps(dict(ct),sort_keys=True))
    print('TOTAL',json.dumps(dict(totals),sort_keys=True))
    check('CORPUS_COVERAGE',totals['lanes']==12 and totals['ctp']==429 and totals['dup']==490 and totals['calls']==15 and totals['incoming']==3 and totals['video']==10 and totals['video_packets']==15820,'12 lanes / 429 CTP / 15 calls / 10 video / 15820 RTP')
    check('H1_EMPTY_DATA',totals['empty']==13 and totals['empty_calls']==7 and totals['empty_ack']==13 and 0<totals['empty_from_peer']<13 and len(gaps)==6 and all(19.3<=x<=20.4 for x in gaps) and len(first_data)==5 and all(19.3<=x<=19.6 for x in first_data) and long_preview==2, f'intervals_s={gaps}; first_after_open_s={first_data}; long_without_periodic_open={long_preview}')
    check('H2_EARLY_CONTROL',totals['preview']==9 and totals['early_000c']==9,'peer 0x000c and matching ACK before video OPEN')
    check('H3_SHORT_MEDIAREQ',totals['short_bidir']==9 and totals['short_audio_mapping']==9,'bidirectional len10 OPEN before video, short channel mapped to incoming PT8 RTP')
    check('H4_RELEASE_ACK',totals['release_ack']==10,'scoped ACK for first RELEASE in ten video contexts (not firmware resource proof)')
    check('H5_TEARDOWN',totals['fin_stop']==10 and totals['stop_after_release_ack']==10 and totals['close_ack']==10 and totals['local_release']==9 and totals['close_before_release']==9 and totals['same_packet_close']==8,'01EF close/response; client close before RELEASE; final DATA+FIN')
    check('H6_LIFECYCLE',four and overlap,'four O07 previews on one lane and N04C peer release/new INVITE/old STOP')
    for h in range(1,7):print(f'H{h}_LIVE_CAUSALITY=NOT_RUN')
    print('NETWORK_IO_PERFORMED=false\nHA_MUTATION_PERFORMED=false')
    print('RESULT='+('FAIL' if failures else 'PASS_OFFLINE_ONLY'))
    return 1 if failures else 0


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--pcap-dir',type=Path);p.add_argument('--fixture',type=Path);p.add_argument('--write-fixture',type=Path);args=p.parse_args()
    if not args.pcap_dir and not args.fixture:p.error('choose --pcap-dir or --fixture')
    if args.pcap_dir and args.fixture:p.error('choose one input mode')
    try:
        if args.pcap_dir:
            if not args.pcap_dir.is_dir():raise ValueError('PCAP directory missing')
            seen=set();corpus=[]
            for f in sorted(args.pcap_dir.glob('*.pcap')):
                if not f.is_file() or f.stat().st_size>64*1024*1024:continue
                blob=f.read_bytes();sha=hashlib.sha256(blob).hexdigest()
                if sha not in CORPUS or sha in seen:continue
                seen.add(sha);label,n=CORPUS[sha];corpus.append(capture(blob,label,n));print('RAW_VERIFIED',label,sha)
            if seen!=set(CORPUS):raise ValueError('missing frozen captures: '+','.join(sorted(CORPUS[x][0] for x in set(CORPUS)-seen)))
            print('INPUT_MODE=RAW_PCAP')
        else:
            raw=gzip.decompress(base64.b64decode(args.fixture.read_text().strip(),validate=True))
            corpus=json.loads(raw);print('INPUT_MODE=SANITIZED_EVENT_FIXTURE; RAW_REPARSE=NOT_RUN')
            print('FIXTURE_JSON_SHA256='+hashlib.sha256(raw).hexdigest())
        rc=evaluate(corpus)
        if args.write_fixture:
            if not args.pcap_dir or rc:raise ValueError('fixture generation requires successful raw checks')
            raw=json.dumps(corpus,separators=(',',':')).encode()
            with args.write_fixture.open('x') as out:out.write(base64.b64encode(gzip.compress(raw,mtime=0)).decode()+'\n')
        return rc
    except (OSError,ValueError,TypeError,KeyError,IndexError,StopIteration) as exc:
        # Never include paths or payloads in errors; only own controlled ValueError text.
        print('RESULT=BLOCKED',str(exc) if type(exc) is ValueError and not isinstance(exc,json.JSONDecodeError) else type(exc).__name__)
        return 2


if __name__=='__main__':sys.exit(main())
