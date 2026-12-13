import os, sys, json, re, stat, hashlib, subprocess, zipfile, tempfile
from pathlib import Path
from datetime import datetime, timezone, timedelta
from collections import Counter

os.umask(0o077)
START='2026-12-13T16:12:00Z'; END='2026-12-13T17:22:00Z'
BASE='2615bfc42ff1762843e045ae07cf10c1cf7de80d'
B44='b3ffbf61f2d1b42e8cf6f5041c940ed85afbe8d5'
EXPECTED={'native/comelit-v4':'aa486ecced2bcadfa0e011940d950a5c09f2c45f1293f225032a28593a8b8167','native/comelit-media':'b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab'}
ZIP_SHA='ecf86e919c98a5e92f5c9c4bf273e1dc22cf059f0d63dd71e341d346e7b01732'

COMMON=r'''
import os, sys, json, re, stat, hashlib
from pathlib import Path
from datetime import datetime, timezone
from collections import Counter
START='2026-12-13T16:12:00Z'; END='2026-12-13T17:22:00Z'
ENTITIES=('sensor.comelit_listener_status','sensor.comelit_call_state','camera.comelit_entrance','switch.comelit_entrance_camera')
TIME=re.compile(r'\b20\d\d-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)?')
ENUM=set('idle ringing active error unknown unavailable on off ready starting stopping inactive busy paused closed open streaming recording listener_failure media_inactive native_failure transport_ended attached_media_stop_not_confirmed source_open_failed client_close duration_limit source_eof call_handoff backlog_exceeded session_limit session_cleanup_timeout attached_webcodecs_bootstrap_not_ready attached_webcodecs_source_failed attached_webcodecs_decoder_init_failed attached_webcodecs_transport_closed attached_webcodecs_backlog_exceeded attached_webcodecs_session_limit attached_webcodecs_browser_unsupported intercom_media_busy intercom_media_start_failed intercom_media_unavailable invalid_webcodecs_command source_not_h264_rtsp unit_too_large cancelled decoder_error send_stalled source_join_timeout watcher_join_timeout release_join_timeout handler_cancelled attached_inbound_session attached preview ordinary miniapp ha stream none live_view activated already_active unknown_port pass fail true false yes no unprovable no_stale local_stale_cleared blocked deferred bound_expired confirmed unconfirmed rejected queued flushed sent release other two three data fin data_fin call demux envelope opcode syn pair generation shape call_ambiguous attached_ambiguous duplicate already_seen sequence ack_window not_checked unreserved no_guard no_marker stat_failed marker_mismatch unlink_failed removed hard_limit stop terminal candidate accepted rotation_limit unparsed native_failure normal intentional_stop timeout h264 na'.split())
NUM=re.compile(r'-?\d{1,12}(?:\.\d{1,6})?')
FIELDS=set('supervisor_running runtime_running listener_ready media_paused reconnect_count consecutive_failures reconnect_delay_seconds last_ready last_error last_native_exit_code native_exit_classification last_attached_stop_failure_stage attached_stop_recovery_required last_attached_stop_recovery_error cycle_duration_seconds started_at media_attached conversation_active state_timeout_seconds media_active media_phase media_recovery_admitted expires_at remaining_seconds listener_paused video_forwarding audio_forwarding video_packet_count audio_packet_count video_last_packet_age_seconds audio_last_packet_age_seconds automatic_session_start thumbnail_starts_session preload_stream_allowed camera_view_owner camera_view_last_end_reason camera_view_last_end_at attached_media_active hard_limit_seconds attached_video_shim_running attached_video_input_packets attached_video_output_packets attached_video_first_rtp_at attached_video_last_rtp_at attached_video_last_rtp_age_ms attached_video_last_error video_recovery_shim_running video_recovery_input_packets video_recovery_output_packets video_recovery_eligible_nonidr_i_count video_recovery_injected_count video_recovery_existing_recovery_count video_recovery_idr_count video_recovery_unsupported_packet_count video_recovery_malformed_count video_recovery_last_error ring_media_hard_limit_seconds viewer_count recording_active snapshot_count recording_seconds recording_duration_seconds reservation_present reservation_exists reservation_active remote_release call_ready pseudotcp_open'.split())
LOGFIELDS=set('elapsed_ms units bytes keyframes errors event reason phase bootstrap_packets bootstrap_bytes bootstrap_has_sps bootstrap_has_pps bootstrap_has_complete_idr bootstrap_idr_packets bootstrap_age_ms queued_live_packets activation_result attempted_packets sent_packets send_errors input_rtp_packets first_rtp_at last_rtp_at duration_ms duration_seconds duration target_seconds width height fps viewer_count requested sequence rx envelope current retired shape cursor window accepted opcode len flags ambiguity reject ack proof close cleanup remote_release call_ready pseudotcp_open count seconds grace_seconds'.split())
EVENTS=set('session_open source_resolved source_cancel_requested media_release_started media_release_returned media_remote_terminal_confirmed source_task_joined pyav_owner_closed session_wait_started session_ready registry_ready media_open_started intercom_media_ready source_open first_source_packet first_binary client_close unit_too_large backlog_exceeded session_limit session_cleanup_timeout source_eof session_close source_open_failed'.split())
MARKERS=set('COMELIT_MINIAPP_WEBCODECS COMELIT_MINIAPP_WEBCODECS_SUMMARY COMELIT_MINIAPP_WEBCODECS_CLOSE_TEARDOWN shim_first_rtp shim_first_sps_cached shim_first_pps_cached shim_first_idr_start_seen shim_first_complete_idr_cached input_rtp_summary output_sink_activation output_sink_bootstrap_sent attached_rtp_fanout_started miniapp_attached_lease_acquired miniapp_attached_lease_released attached_media_stop_not_confirmed ring_media_stop_requested ring_media_stop_completed recording_complete snapshot_updated snapshot_update comelit_ring RECONNECT_ATTEMPT RECONNECT_REASON VIDEO_RX_STALLED RX_STALLED_RAW P128_RING_ADOPTED P128_ATTACHED_OWNER P128_ATTACHED_ACTIVE P128_ATTACHED_STOPPING P128_ATTACHED_TERMINAL P128_CALL_RELEASED P134_PREVIEW_HANDOFF P134_ATTACHED_CALL_ENDED P134_ATTACHED_STOP_FLUSHED P134_ATTACHED_STOP_ACK P134_ATTACHED_CLOSE_CONFIRMED P134_ATTACHED_RELEASE_ACK_FLUSHED P135_TRANSPORT_GUARD P135_RESERVATION_RECOVERY R37_REMOTE_RELEASE_OBSERVED R37_CAPABILITY_CLEARED_OBSERVED R37_PROTOCOL_STOP_RESULT R37_BOUNDED_STOP_RESULT R42_MEDIA_CHANNEL_CLOSED R58_STOP_CLOSED R58_STOP_FAILED R58_STOP_PHASE R58_STOP_FAILURE_STAGE P116_NATIVE_EXIT_CODE P116_NATIVE_FAILURE_ID P116_NATIVE_FAILURE_PHASE P116_NATIVE_FAILURE_COUNT R61_NATIVE_EXIT_CLASSIFICATION R61_NATIVE_EXIT_CONTEXT R61_NATIVE_EXIT_POST_STOP_CONTEXT V4_RING_LISTENER_READY P128_CONTROL_READY P136_LISTENER_ROTATION comelit_snapshot_updated comelit_recording_complete'.split())
MARKER_RE=re.compile(r'\b(?:'+ '|'.join(sorted(MARKERS,key=len,reverse=True))+r'|P137_RELDIAG_(?:CANDIDATE|STOP|ACCEPTED|TERMINAL|HARD_LIMIT|ROTATION_LIMIT|ACK|CLOSE)|R67_ATTACHED_REFRESH_(?:TIMER_ARMED|QUEUED|QUEUED_COUNT|SENT_COUNT|FIRST_AGE_SECONDS|LAST_AGE_SECONDS|LAST_RESULT|LAST_ERROR|OUTSTANDING|TIMER_REMOVED|CANCELLED|STALE_GENERATION)|R54_(?:TX_STATE|TX_SUBJECT|CALL_ADOPTION_STARTED|INVITE_ACK_SENT|LOCAL_CAPABILITIES_SENT|LOCAL_ALERTING_SENT|PEER_CAPABILITIES_SEEN|PEER_VIDEO_REQUESTED|PEER_DATA_ACK_ENQUEUED|PEER_DATA_ACK_FLUSHED|PEER_DATA_ACK_SENT)|R64_(?:POST_CALL_TX_STATE|TERMINAL_TX_STATE|POST_CALL_TX_SUBJECT|TERMINAL_TX_SUBJECT)|(?:VIDEO|AUDIO|RTP|RX)_[A-Z_]*(?:COUNT|PACKETS|SECONDS)|[A-Z_]*ROTATION[A-Z_]*(?:DEFERRED|BOUND_EXPIRED)|CTPP_TRACE_[A-Z_]*(?:COUNT|BYTES|LENGTH|LEN|DIRECTION|OPCODE))\b')
PAIR=re.compile(r'\b([A-Za-z_][A-Za-z0-9_]*)[=:]([^\s,;]+)')
def now(): return datetime.now(timezone.utc).isoformat()
def sha(p):
    with p.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()
def safe(v):
    if v is None or isinstance(v,bool): return v
    if isinstance(v,(int,float)) and abs(v)<=10**12: return v
    if isinstance(v,str):
        if v.lower() in ENUM or v in EVENTS: return v
        if TIME.fullmatch(v): return v
        if NUM.fullmatch(v): return float(v) if '.' in v else int(v)
    return 'OTHER'
def state_row(d):
    a=d.get('attributes',d)
    if not isinstance(a,dict): a={}
    out={k:safe(a[k]) for k in FIELDS if k in a}
    for k in ('state','last_changed','last_updated','timestamp','time','ts'):
        if k in d: out[k]=safe(d[k])
    return out

def normalized(t):
    try:
        d=datetime.fromisoformat(t.replace('Z','+00:00'))
        return d.astimezone(timezone.utc).isoformat() if d.tzinfo else None
    except (ValueError,TypeError): return None
def log_rows(s):
    rows=[]
    for n,line in enumerate(s.splitlines(),1):
        m=MARKER_RE.search(line)
        if not m:
            if 'Comelit call-state watchdog reached' in line: key='CALL_WATCHDOG'
            elif 'suppressed' in line.lower() and 'comelit' in line.lower(): key='LOG_SUPPRESSION'
            else: continue
            tail=''
        else: key=m.group(); tail=line[m.end():]
        times=TIME.findall(line)[:3]; row={'line':n,'marker':key,'times':times,'utc':normalized(times[0]) if times else None}
        v=re.match(r'=([^\s,;]+)',tail)
        if v and not key.startswith('P137_RELDIAG_'): row['value']=safe(v[1])
        if v and key in ('P137_RELDIAG_ACK','P137_RELDIAG_CLOSE'): row['value']=safe(v[1])
        for k,x in PAIR.findall(tail):
            if k in LOGFIELDS: row[k]=safe(x)
        rows.append(row)
    return rows

def scan(roots):
    files=[]; seen=set(); scanned=0; limited=False
    names={'logs.txt','state.jsonl','preflight.md','P136_final_report.md','P136_evidence_timeline.md','physical_acceptance_capture.py'}
    for base in roots:
        p=Path(base)
        if not p.is_dir(): continue
        for root,dirs,fn in os.walk(p,followlinks=False):
            scanned+=1; q=Path(root); rel=q.relative_to(p); parts=tuple(x.lower() for x in rel.parts)
            if scanned>2500: limited=True; break
            dirs[:]=[d for d in dirs if not d.startswith('.') and d not in ('node_modules','__pycache__','venv','secrets','credentials','auth') and not (q/d).is_symlink()]
            if len(parts)>=5: dirs[:]=[]
            if not parts and p in (Path('/root'),Path('/tmp'),Path('/var/tmp'),Path('/home/hermes/tmp')):
                dirs[:]=[d for d in dirs if re.search(r'comelit|p136|testc|rotation|physical.acceptance',d,re.I)]
            context=any(re.search(r'p136|testc|rotation|physical.acceptance',x,re.I) for x in (p.name,*parts))
            for name in sorted(fn):
                f=q/name; low=name.lower()
                interesting=(name in names or re.fullmatch(r'(?:p136[^/]*|preflight)(?:\.md|\.json|\.jsonl|\.txt|\.log)',low) or (context and re.fullmatch(r'(?:logs?|states?|report|timeline|preflight)[^/]*\.(?:txt|log|jsonl|json|md)',low)))
                frozen=bool(re.search(r'(?:release|hangup|termination|unanswered|client.close|teardown)',low) and re.search(r'\.(?:md|json|pcap|pcapng)$',low))
                if not (interesting or frozen): continue
                if f.is_symlink() or not f.is_file(): continue
                if low in ('logs.txt','state.jsonl') and not context and not ('2026-12-13T16:30'<=datetime.fromtimestamp(f.stat().st_mtime,timezone.utc).isoformat()<'2026-12-14'): continue
                ident=str(f.resolve())
                if ident in seen: continue
                seen.add(ident); st=f.stat()
                row={'id':len(files)+1,'kind':'frozen_index' if frozen else 'capture_schema' if name.endswith('.py') else 'state' if 'state' in low else 'log_or_report','bytes':st.st_size,'mtime':datetime.fromtimestamp(st.st_mtime,timezone.utc).isoformat(),'group':'testc' if 'testc' in parts else 'rotation' if 'rotation' in parts else 'other'}
                # No arbitrary filenames or raw capture content in export.
                if row['kind']=='log_or_report' and st.st_size<=24_000_000:
                    s=f.read_text(errors='replace'); rows=log_rows(s); row.update(lines=len(s.splitlines()),matched=len(rows),rows=rows[:3500],limited=len(rows)>3500)
                if row['kind']=='state' and st.st_size<=24_000_000:
                    out=[]; bad=0
                    def walk(v,entity=None,depth=0,stamp=None):
                        if depth>7 or len(out)>=4000: return
                        if isinstance(v,list):
                            for x in v: walk(x,entity,depth+1,stamp)
                        elif isinstance(v,dict):
                            e=v.get('entity_id',entity); stamp=next((safe(v[k]) for k in ('timestamp','time','ts','utc') if k in v),stamp)
                            if e in ENTITIES and ('state' in v or 'attributes' in v): out.append({'entity':e,'capture_time':stamp,**state_row(v)})
                            else:
                                for k,x in v.items():
                                    if isinstance(x,(dict,list)): walk(x,k if k in ENTITIES else dict(zip(('listener','call','camera','switch'),ENTITIES)).get(k,e),depth+1,stamp)
                    for line in f.open(errors='replace'):
                        try: walk(json.loads(line))
                        except Exception: bad+=1
                    row.update(rows=out,parse_errors=bad,limited=len(out)>=4000)
                if row['kind']=='capture_schema' and st.st_size<=1_000_000:
                    content=f.read_text(errors='replace'); row['known_field_occurrences']={k:content.count(k) for k in ('state.jsonl','logs.txt','entity_id','timestamp','last_updated')}
                files.append(row)
                if len(files)>=60: return {'files':files,'limited':True,'dirs_scanned':scanned}
        if limited: break
    return {'status':'PASS' if files else 'MISSING','files':files,'limited':limited,'dirs_scanned':scanned}
'''

TOKEN_CODE=r'''
import os,stat,sys
p='/root/.config/comelit-live-verify/ha.token'
d=os.lstat(os.path.dirname(p))
assert stat.S_ISDIR(d.st_mode) and d.st_uid==0 and stat.S_IMODE(d.st_mode)==0o700
fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
with os.fdopen(fd,'rb') as f:
    s=os.fstat(f.fileno())
    assert stat.S_ISREG(s.st_mode) and s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o600 and s.st_nlink==1
    data=f.read(8193)
assert 0<len(data)<=8192
sys.stdout.buffer.write(data)
'''
HA_CODE=r'''
import urllib.request, urllib.parse, urllib.error, subprocess
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
root=Path('/config/custom_components/comelit')
result={'utc':now()}; token=sys.stdin.readline().strip(); cfg=json.loads(sys.stdin.readline())
def get(path):
    req=urllib.request.Request('http://127.0.0.1:8123'+path,headers={'Authorization':'Bearer '+token},method='GET')
    with opener.open(req,timeout=20) as r:
        b=r.read(20_000_001)
        if len(b)>20_000_000: raise ValueError('limit')
        return json.loads(b)
def section(name,fun):
    try: result[name]={'status':'PASS','data':fun()}
    except urllib.error.HTTPError as e: result[name]={'status':'ERROR','http':e.code}
    except Exception as e: result[name]={'status':'ERROR','class':type(e).__name__}
def inventory():
    names=cfg['names']; rows=[]
    actual=[str(p.relative_to(root)) for p in root.rglob('*') if p.is_file() and not p.is_symlink() and '__pycache__' not in p.parts and not any(x.startswith('.') for x in p.relative_to(root).parts)]
    extras=len(set(actual)-set(names)) if names else None
    if not names:
        names=[n for n in actual if n.startswith(('frontend/','native/','miniapp/')) or n.endswith(('.py','.json','.html','.js','.css'))]
    for n in sorted(names):
        p=root/n
        if not re.fullmatch(r'[A-Za-z0-9_./-]+',n) or not p.resolve().is_relative_to(root.resolve()) or p.is_symlink() or not p.is_file(): continue
        rows.append({'path':n,'sha256':sha(p),'bytes':p.stat().st_size,'mode':oct(stat.S_IMODE(p.stat().st_mode))})
    v=json.loads((root/'manifest.json').read_text()).get('version','')
    return {'version':v if re.fullmatch(r'\d+\.\d+\.\d+(?:b\d+)?',v) else 'OTHER','files':rows,'extra_noncache_files':extras}
def lifecycle():
    paths=['frontend/miniapp/host.js','frontend/miniapp/webcodecs.js','frontend/comelit-card.js','miniapp/views.py','miniapp/controller.py','miniapp/attached_controller.py','miniapp/webcodecs.py','attached_media.py','ring_media.py','runtime.py','media_session.py']
    terms=['visibilitychange','visibilityState','pagehide','beforeunload','unload','deactivated','activated','sendBeacon','keepalive','WebApp.close','decoder_error','client_close','async_release','async_stop','media_release_returned','media_remote_terminal_confirmed']
    out={}
    for name in paths:
        p=root/name
        if p.is_file() and not p.is_symlink():
            lines=p.read_text(errors='replace').splitlines(); out[name]={t:[i+1 for i,line in enumerate(lines) if t in line][:80] for t in terms if any(t in line for line in lines)}
    return out
def runtime():
    p=Path('/config/.storage/comelit.media-reservation'); marker={'exists':os.path.lexists(p)}
    if marker['exists']:
        s=p.lstat(); marker.update(kind='regular' if stat.S_ISREG(s.st_mode) else 'other',mtime=datetime.fromtimestamp(s.st_mtime,timezone.utc).isoformat(),mode=oct(stat.S_IMODE(s.st_mode)))
    proc=[]
    for d in Path('/proc').iterdir():
        if not d.name.isdecimal(): continue
        try:
            name=(d/'comm').read_text().strip()
            if name in ('comelit-v4','comelit-media'):
                ticks=(d/'stat').read_text().rsplit(')',1)[1].split()[19]
                proc.append({'name':name,'pid':int(d.name),'start_tick':int(ticks)})
        except (OSError,ValueError,IndexError): pass
    return {'reservation':marker,'helpers':proc}
def events():
    import sqlite3,time
    p=Path('/config/home-assistant_v2.db')
    if not p.is_file(): return {'status':'MISSING_OR_EXTERNAL_DB'}
    # Never create a WAL/SHM sidecar for the running recorder.
    if Path(str(p)+'-wal').exists() and not Path(str(p)+'-shm').exists(): return {'status':'SKIP_WAL_NO_SHM'}
    deadline=time.monotonic()+8
    with sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=0.1) as db:
        db.execute('PRAGMA query_only=ON')
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        schema={t:{r[1] for r in db.execute('PRAGMA table_info('+t+')')} for t in ('events','event_types','event_data')}
        if not {'event_type_id','time_fired_ts','data_id'}<=schema['events'] or not {'event_type_id','event_type'}<=schema['event_types'] or not {'data_id','shared_data'}<=schema['event_data']: return {'status':'SCHEMA_UNSUPPORTED'}
        a=datetime.fromisoformat(START.replace('Z','+00:00')).timestamp(); b=datetime.fromisoformat(END.replace('Z','+00:00')).timestamp()
        sql='SELECT t.event_type,e.time_fired_ts,d.shared_data FROM events e JOIN event_types t ON t.event_type_id=e.event_type_id LEFT JOIN event_data d ON d.data_id=e.data_id WHERE e.time_fired_ts>=? AND e.time_fired_ts<? AND t.event_type IN (?,?,?) ORDER BY e.time_fired_ts LIMIT 3001'
        rows=[]; counts=Counter()
        for kind,ts,data in db.execute(sql,(a,b,'comelit_ring','comelit_snapshot_updated','comelit_recording_complete')):
            counts[kind]+=1; row={'event':kind,'utc':datetime.fromtimestamp(ts,timezone.utc).isoformat()}
            if kind=='comelit_recording_complete' and data:
                try:
                    d=json.loads(data); row.update({k:safe(d[k]) for k in ('state','reason','duration_target_seconds','duration_actual_seconds') if k in d})
                except Exception: row['metadata']='UNPARSEABLE'
            rows.append(row)
        return {'status':'LIMIT' if len(rows)>3000 else 'PASS','counts':dict(counts),'rows':rows[:3000]}
def recordings():
    import av
    out=[]; base=Path('/media/comelit/rings')
    if not base.is_dir(): return {'status':'MISSING','files':[]}
    for d in base.iterdir():
        p=d/'recording.mp4'
        if d.is_symlink() or p.is_symlink() or not p.is_file(): continue
        s=p.stat(); ts=datetime.fromtimestamp(s.st_mtime,timezone.utc).isoformat()
        if not ('2026-12-13T16:40'<=ts<'2026-12-13T17:23'): continue
        row={'id':len(out)+1,'mtime':ts,'bytes':s.st_size}
        if s.st_size>80_000_000: row['status']='LIMIT'
        else:
            try:
                with av.open(str(p),format='mp4') as c:
                    stream=c.streams.video[0]; row.update(codec='h264' if stream.codec_context.name=='h264' else 'OTHER',width=stream.width,height=stream.height,duration_seconds=c.duration/1e6 if c.duration else None)
                    packets=frames=keys=decode_errors=nal_errors=0; key_times=[]; nals=Counter()
                    extra=stream.codec_context.extradata or b''
                    length_size=(extra[4]&3)+1 if len(extra)>=5 and extra[0]==1 else None
                    for pkt in c.demux(stream):
                        if pkt.size:
                            packets+=1
                            if length_size:
                                data=bytes(pkt); pos=0
                                while pos+length_size<=len(data):
                                    size=int.from_bytes(data[pos:pos+length_size],'big'); pos+=length_size
                                    if size<1 or pos+size>len(data): nal_errors+=1; break
                                    nals[data[pos]&31]+=1; pos+=size
                            if pkt.is_keyframe:
                                keys+=1
                                if pkt.pts is not None: key_times.append(round(float(pkt.pts*stream.time_base),3))
                        try: frames+=len(pkt.decode())
                        except Exception: decode_errors+=1
                        if packets>=20000: break
                    row.update(packets=packets,keyframes=keys,key_times=key_times[:100],decoded_frames=frames,decode_errors=decode_errors,nal_types=dict(nals),nal_parse_errors=nal_errors,nal_format='avcc' if length_size else 'UNKNOWN',status='LIMIT' if packets>=20000 else 'PASS')
            except Exception as e: row.update(status='ERROR',error_class=type(e).__name__)
        out.append(row)
        if len(out)>=10: break
    return {'files':out,'status':'PASS' if out else 'MISSING'}
if cfg['kind']=='local':
    section('inventory',inventory); section('runtime',runtime); section('recordings',recordings); section('recorder_events',events); section('close_hook_index',lifecycle)
else:
    entity=cfg['entity']
    section('current',lambda:state_row(get('/api/states/'+entity)))
    def history():
        q=urllib.parse.urlencode({'filter_entity_id':entity,'end_time':END})
        data=get('/api/history/period/'+START+'?'+q); rows=[]; prev=None; count=0
        for group in data:
            for d in group:
                count+=1; r=state_row(d); fingerprint={k:v for k,v in r.items() if k not in ('last_changed','last_updated')}
                if fingerprint!=prev:
                    rows.append(r); prev=fingerprint
        return {'raw_count':count,'transitions':len(rows),'rows':rows[:2000],'limited':len(rows)>2000}
    section('history',history)
print(json.dumps(result,separators=(',',':'),allow_nan=False))
'''
CT_CODE=COMMON+"\nprint(json.dumps({'utc':now(),'evidence':scan(['/root','/tmp','/var/tmp','/home/hermes/tmp','/home/hermes/artifacts/comelit','/home/hermes/repos/comelit'])},separators=(',',':')))\n"
for name,code in [('common',COMMON),('token',TOKEN_CODE),('ha',COMMON+HA_CODE),('ct',CT_CODE)]: compile(code,name,'exec')
exec(COMMON)

def run(cmd,data=None,timeout=45):
    p=subprocess.run(cmd,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    if p.returncode: raise RuntimeError('COMMAND_FAILED')
    return p.stdout

def qga(args,data=None,timeout=60,logs=False):
    cmd=['qm','guest','exec','100','--timeout',str(timeout)]
    if data is not None: cmd+=['--pass-stdin','1']
    r=json.loads(run(cmd+['--',*args],data,timeout+20))
    if not r.get('exited') or r.get('exitcode')!=0: raise RuntimeError('GUEST_FAILED')
    if r.get('out-truncated') or r.get('err-truncated'): raise RuntimeError('QGA_TRUNCATED')
    out=r.get('out-data','')
    return (out+'\n'+r.get('err-data','')) if logs else out

def call_ha(cfg,token=''):
    payload=(token+'\n'+json.dumps(cfg)+'\n').encode()
    return json.loads(qga(['docker','exec','-i','homeassistant','python3','-I','-B','-c',COMMON+HA_CODE],payload,timeout=100))

def checked(fun):
    try: return {'status':'PASS','data':fun()}
    except Exception as e: return {'status':'ERROR','class':type(e).__name__,'code':str(e) if type(e) is RuntimeError and str(e) in ('COMMAND_FAILED','GUEST_FAILED','QGA_TRUNCATED') else 'UNAVAILABLE'}

def archive():
    p=Path('/root/p136-b44-_hq_g22_/comelit-1.7.32b44-HA-install.zip')
    if not p.is_file(): return {'status':'MISSING','files':{}}
    if sha(p)!=ZIP_SHA: return {'status':'SHA_MISMATCH','files':{}}
    with zipfile.ZipFile(p) as z:
        roots=[n[:-len('manifest.json')] for n in z.namelist() if n.endswith('manifest.json') and (n=='manifest.json' or n.endswith('/comelit/manifest.json'))]
        if len(roots)!=1: return {'status':'LAYOUT_UNKNOWN','files':{}}
        prefix=roots[0]; files={}
        for i in z.infolist():
            if i.is_dir() or not i.filename.startswith(prefix): continue
            n=i.filename[len(prefix):]
            if not re.fullmatch(r'[A-Za-z0-9_./-]+',n) or '..' in Path(n).parts: continue
            files[n]=hashlib.sha256(z.read(i)).hexdigest()
        return {'status':'PASS','files':files}

def main():
    if os.geteuid()!=0 or not Path('/usr/sbin/qm').exists(): raise RuntimeError('PROXMOX_ROOT_REQUIRED')
    dst=Path(tempfile.mkdtemp(prefix='comelit-p136-evidence-',dir='/root')); report={'host_utc':now(),'base':BASE,'b44':B44,'window':[START,END]}
    a=checked(archive); report['archive']=a; expected=a.get('data',{}).get('files',{})
    report['ha_local']=checked(lambda:call_ha({'kind':'local','names':list(expected)}))
    token=None
    try:
        token=run(['pct','exec','122','--','python3','-I','-B','-c',TOKEN_CODE],timeout=20).strip().decode('ascii')
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,8192}',token): raise ValueError()
        report['token_access']='PASS'
    except Exception: report['token_access']='ERROR'; token=None
    report['ha_api']={e:checked(lambda e=e:call_ha({'kind':'api','entity':e},token)) for e in ENTITIES} if token else {}
    del token
    report['docker_logs']=[]; t=datetime.fromisoformat(START.replace('Z','+00:00')); end=datetime.fromisoformat(END.replace('Z','+00:00'))
    while t<end:
        u=min(t+timedelta(minutes=5),end); lo=t.isoformat(); hi=u.isoformat()
        def collect():
            s=qga(['docker','logs','--timestamps','--since',lo,'--until',hi,'homeassistant'],timeout=30,logs=True)
            rows=log_rows(s);
            for r in rows: r['window_start']=lo
            rows.sort(key=lambda r:r['times'][0] if r['times'] else '')
            return {'coverage':'AVAILABLE' if s.strip() else 'EMPTY','raw_lines':len(s.splitlines()),'matched':len(rows),'rows':rows,'first':next(iter(TIME.findall(s)),None),'last':(TIME.findall(s)[-1] if TIME.findall(s) else None)}
        report['docker_logs'].append({'from':lo,'until':hi,**checked(collect)}); t=u
    report['ct122']=checked(lambda:json.loads(run(['pct','exec','122','--','python3','-I','-B','-c',CT_CODE],timeout=90)))
    report['host_existing']=checked(lambda:scan(['/root','/tmp','/var/tmp']))
    inv=report['ha_local'].get('data',{}).get('inventory',{}).get('data',{}); installed={r['path']:r['sha256'] for r in inv.get('files',[])}
    report['identity']={'version':inv.get('version'),'native_match':{k:installed.get(k)==v for k,v in EXPECTED.items()},'archive_status':a.get('data',{}).get('status',a['status']),'archive_expected_files':len(expected),'installed_observed_files':len(installed),'extra_noncache_files':inv.get('extra_noncache_files'),'archive_content_match':len(expected)==74 and inv.get('extra_noncache_files')==0 and all(installed.get(k)==v for k,v in expected.items())}
    rows=[r for w in report['docker_logs'] for r in w.get('data',{}).get('rows',[])]; counts=Counter(r['marker'] for r in rows)
    report['docker_marker_counts']=dict(counts)
    report['safety']={'HA_MUTATION':'NO','MEDIA_OPEN_REQUESTS':0,'RING_ACTIONS':0,'DOOR_GATE_ACTIONS':0,'HERMES_INVOCATIONS':0,'RESERVATION_MANUALLY_CHANGED':'NO'}
    out=dst/'report.json'; out.write_text(json.dumps(report,indent=2,ensure_ascii=True,allow_nan=False)+'\n')
    timeline=dst/'timeline.jsonl'; timeline.write_text(''.join(json.dumps(r,separators=(',',':'))+'\n' for r in rows))
    manifest={p.name:{'bytes':p.stat().st_size,'sha256':sha(p)} for p in (out,timeline)}; (dst/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    summarize(report,out,manifest)


def summarize(report,out,manifest):
    rows=[r for w in report['docker_logs'] for r in w.get('data',{}).get('rows',[])]
    counts=Counter(r['marker'] for r in rows)
    print('=== P136 READ ONLY ==='); print('IDENTITY='+json.dumps(report['identity']))
    local=report['ha_local']; local_data=local.get('data',{})
    print('LOCAL='+json.dumps({'transport':local['status'],'code':local.get('code'),'utc':local_data.get('utc'),'sections':{k:{**{a:b for a,b in v.items() if a!='data'},**({'data':{a:b for a,b in v.get('data',{}).items() if a!='rows'}} if k not in ('inventory','close_hook_index') else {})} for k,v in local_data.items() if isinstance(v,dict)}}))
    print('TOKEN_ACCESS='+report['token_access'])
    for e,x in report['ha_api'].items():
        d=x.get('data',{}); h=d.get('history',{}); print('HA '+e+' '+json.dumps({'transport':x['status'],'current':d.get('current'),'history_status':h.get('status'),'transitions':h.get('data',{}).get('transitions'),'limited':h.get('data',{}).get('limited')}))
    print('LOG_WINDOWS='+json.dumps([{k:w[k] for k in ('from','until','status')}|{'code':w.get('code'),'coverage':w.get('data',{}).get('coverage'),'matched':w.get('data',{}).get('matched')} for w in report['docker_logs']]))
    print('MARKER_COUNTS='+json.dumps(dict(counts)))
    for r in rows:
        if r['marker'] in ('COMELIT_MINIAPP_WEBCODECS_SUMMARY','output_sink_activation','output_sink_bootstrap_sent','input_rtp_summary','P137_RELDIAG_HARD_LIMIT','P137_RELDIAG_STOP','P137_RELDIAG_TERMINAL','P137_RELDIAG_CLOSE','P134_ATTACHED_STOP_ACK','P128_CALL_RELEASED','P135_RESERVATION_RECOVERY','P136_LISTENER_ROTATION'):
            print('FACT '+json.dumps(r,separators=(',',':')))
    for name in ('ct122','host_existing'):
        x=report[name]; d=x.get('data',{}); d=d.get('evidence',d); print(name.upper()+'='+json.dumps({'status':x['status'],'evidence_status':d.get('status'),'limited':d.get('limited'),'files_found':len(d.get('files',[])),'file_kinds':dict(Counter(f['kind'] for f in d.get('files',[]))),'matched_log_rows':sum(f.get('matched',0) for f in d.get('files',[])),'state_rows':sum(len(f.get('rows',[])) for f in d.get('files',[]) if f['kind']=='state')}))
    for k,v in report['safety'].items(): print(f'{k}={v}')
    print('REPORT='+str(out)); print('MANIFEST='+json.dumps(manifest)); print('=== END P136 READ ONLY ===')


def read_latest_report():
    paths=[p for p in Path('/root').glob('comelit-p136-evidence-*/report.json') if p.is_file() and not p.is_symlink() and not p.parent.is_symlink()]
    if not paths: raise RuntimeError('REPORT_MISSING')
    out=max(paths,key=lambda p:p.stat().st_mtime_ns)
    manifest_path=out.parent/'manifest.json'
    manifest=json.loads(manifest_path.read_text())
    for name in ('report.json','timeline.jsonl'):
        p=out.parent/name
        entry=manifest[name]
        if p.is_symlink() or not p.is_file() or entry['bytes']!=p.stat().st_size or entry['sha256']!=sha(p): raise RuntimeError('REPORT_INTEGRITY_FAILED')
    report=json.loads(out.read_text())
    if report.get('b44')!=B44 or report.get('window')!=[START,END]: raise RuntimeError('REPORT_IDENTITY_MISMATCH')
    print('EXISTING_REPORT_INTEGRITY=PASS')
    print('COLLECTION_REPEATED=NO')
    summarize(report,out,manifest)

if __name__=='__main__':
    try:
        if sys.argv[1:]==['--latest-report']: read_latest_report()
        elif not sys.argv[1:]: main()
        else: raise RuntimeError('INVALID_ARGUMENTS')
    except Exception as e:
        print('COLLECTOR_ERROR='+type(e).__name__)
        if isinstance(e,RuntimeError) and str(e) in ('REPORT_MISSING','REPORT_INTEGRITY_FAILED','REPORT_IDENTITY_MISMATCH','INVALID_ARGUMENTS'): print('COLLECTOR_CODE='+str(e))
        sys.exit(1)
