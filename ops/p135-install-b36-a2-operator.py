#!/usr/bin/env python3
"""P135 owner-authorized b36 a2 install; run on Proxmox root@ha.
No Hermes/Codex, publication, live probes, marker edits or automatic retries.
"""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
import zipfile

os.umask(0o077)
VM="100"
CT="122"
ROOT="/mnt/data/supervisor/homeassistant"
Q="/var/tmp/comelit-p135-local-20261210/p135-qualification.w3k7bmyl"
ZIP=Q+"/comelit-1.7.32b36-HA-install.zip"
ZIP_SHA="74a35989946663ccf4b2f55c853ee7a87cfab2d37d3f51a8aad91816906f6fb1"
A2="07bf3b97e4a78a67533d0500e8fba005f5e5f846"
TREE="6573c7d4abebfc94d7cb7249e612fe979712dc23"
B35="bd3acfe7dc245b4deab23010e3a6692bfb92fcad"
B35_TREE="6a8c2b98e53181632f30a6d24c8b65f1b0f57172"
NATIVE="20e6aacb908699136922bb37af7229a84378d376ea04870458fdb3b05d8a18e9"
MEDIA="b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab"
PREFIX="custom_components/comelit/"
PHASE="initial"
STAGE=None
RESUME_STAGE=ROOT+"/.p135-b36.XXH482Gj"

def say(s):
    print(s,flush=True)
def need(ok,why):
    if not ok:
        raise RuntimeError(why)
def run(argv,data=None,timeout=180):
    p=subprocess.run(argv,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    need(p.returncode==0,"COMMAND_FAILED:"+argv[0]+":"+str(p.returncode))
    return p.stdout
def qga(argv,data=None,timeout=120):
    cmd=["qm","guest","exec",VM,"--timeout",str(timeout)]
    if data is not None:
        cmd+=["--pass-stdin","1"]
    cmd+=["--",*argv]
    out=run(cmd,data,timeout+30)
    r=json.loads(out)
    if not (r.get("exited") in (True,1) and r.get("exitcode")==0 and not r.get("out-truncated") and not r.get("err-truncated")):
        allowed={"INTEGRATION_PATH","INSTALLED_VERSION","INSTALLED_SYMLINK","INSTALLED_BYTES_MODES","RESERVATION_PRESENT_OR_AMBIGUOUS","GUARD_KIND","PROC_READ_AMBIGUOUS","HELPER_COUNT_OR_IDENTITY","GUARD_NOT_PRESENT","RESUME_STAGE_PATH","RESUME_BACKUP_ALREADY_EXISTS","RESUME_ZIP_HASH","RESUME_NEW_PATH","RESUME_SYMLINK","RESUME_FILE_KIND","RESUME_BYTES_MODES","GUEST_ZIP_HASH","STAGE_EXISTS","ZIP_LAYOUT","ZIP_PATH","ZIP_TRAVERSAL","ZIP_MEMBER"}
        reason=next((x for x in str(r.get("err-data","")).splitlines() if x.strip() in allowed),"QGA_COMMAND_NOT_CONFIRMED")
        if reason.strip()=="INSTALLED_BYTES_MODES":
            for line in str(r.get("err-data","")).splitlines():
                if line.startswith("INSTALLED_MISMATCH="):
                    # Contains only expected repository paths, counts and permission bits.
                    say(line)
        raise RuntimeError(reason.strip())
    return r.get("out-data","").strip()
def sh(code,*args,timeout=120,data=None):
    return qga(["/bin/sh","-eu","-c",code,"p135",*args],data,timeout)
def ha_py(code,*args):
    return qga(["docker","exec","homeassistant","python3","-I","-c",code,*args])
def sha(b):
    return hashlib.sha256(b).hexdigest()

CT_CHECK=r'''
import hashlib,json,os,sqlite3,subprocess,sys
from pathlib import Path
os.environ.update(GIT_OPTIONAL_LOCKS="0",GIT_NO_REPLACE_OBJECTS="1",GIT_TERMINAL_PROMPT="0",LC_ALL="C",PYTHONDONTWRITEBYTECODE="1")
q,a2,tree,b35,b35tree=sys.argv[1:]
s=Path(q)/"src"
def need(x,y):
    if not x: raise SystemExit(y)
def g(*a): return subprocess.check_output(["git","-C",str(s),"-c","core.fsmonitor=false",*a],timeout=90)
need(Path.home()==Path("/home/hermes") and os.getuid()!=0,"OPERATOR")
h=Path.home()/".hermes"; board="dev-native-comelit"
need(not (h/"ESTOP").exists(),"ESTOP")
pub=json.loads((h/"dev-v2/publication"/board/"state.json").read_text())
need(pub.get("board")==board and pub.get("state")=="OPEN" and pub.get("pending") is None,"PUBLICATION")
db=h/"kanban-native-auto/kanban/boards"/board/"kanban.db"
with sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=2) as c:
    c.execute("PRAGMA query_only=ON");c.execute("BEGIN")
    need(c.execute("SELECT count(*) FROM tasks WHERE status='running' OR (claim_lock IS NOT NULL AND claim_lock != '')").fetchone()[0]==0,"ACTIVE_TASK")
    need(c.execute("SELECT count(*) FROM task_runs WHERE ended_at IS NULL").fetchone()[0]==0,"OPEN_RUNS")
    ids={r[0] for r in c.execute("SELECT id FROM tasks WHERE status='scheduled'")}
    need(ids==set("t_00a9c4ce t_1f50ee2f t_3d9b1e31 t_43006967 t_6fddd3b7 t_83171381 t_90b46044 t_cd200316 t_ec7c95fe t_ef238efe t_fe75b5a3".split()),"BOARD_DRIFT")
need(subprocess.run(["pgrep","-u",str(os.getuid()),"-x","codex"],stdout=subprocess.DEVNULL).returncode==1,"CODEX")
need(g("rev-parse","HEAD").decode().strip()==a2 and g("rev-parse","HEAD^{tree}").decode().strip()==tree,"A2_IDENTITY")
need(not g("status","--porcelain","--untracked-files=all") and not g("remote") and not (s/".git/objects/info/alternates").exists() and g("rev-parse","--is-shallow-repository").strip()==b"false","A2_ISOLATION")
need(g("rev-parse",b35+"^{tree}").decode().strip()==b35tree,"B35_IDENTITY")
need(g("rev-parse","4933c98ab4f4ff5c0f176ccddc187680678b728f:.dev/hermes-dev.yaml").decode().strip()=="2ac1ad2ca608f86ab3de6e4850e91cb5d16a1050","BASE_POLICY")
prefix="custom_components/comelit/"
normalized={}
def inventory(rev):
    out={}
    differences=[]
    for e in g("ls-tree","-r","-z",rev,"--",prefix).split(b"\0"):
        if not e: continue
        a,p=e.split(b"\t",1); mode,kind,oid=a.decode().split();name=p.decode()
        rel=Path(name[len(prefix):])
        if "__pycache__" in rel.parts or rel.suffix==".pyc" or rel.name.startswith("."):continue
        need(kind=="blob" and mode in ("100644","100755"),"GIT_FILE_KIND")
        data=g("cat-file","blob",oid)
        git_mode=int(mode[-3:],8)
        # Match the exact previously qualified ZIP policy, not Git executable bits.
        package_mode=0o755 if name in (prefix+"native/comelit-v4",prefix+"native/comelit-media") else 0o644
        if name in (prefix+"native/comelit-v4",prefix+"native/comelit-media"):
            need(git_mode==0o755,"NATIVE_GIT_MODE")
        if git_mode!=package_mode:
            differences.append([name,oct(git_mode),oct(package_mode)])
        out[name]=[hashlib.sha256(data).hexdigest(),package_mode]
    normalized[rev]=differences
    return out
print(json.dumps({"old":inventory(b35),"new":inventory(a2),"normalized":normalized},separators=(",",":")))
'''

# Run inside the actual managed HA container. Do not output command lines,
# environments, credentials, device IDs or log payloads.
HA_CHECK=r'''
import hashlib,json,os,stat,sys
from pathlib import Path
expected=json.loads(sys.argv[1]); version=sys.argv[2]; stage=sys.argv[3]
root=Path("/config/custom_components/comelit")
def need(x,y):
    if not x: raise SystemExit(y)
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
need(root.is_dir() and not root.is_symlink() and root.resolve()==root,"INTEGRATION_PATH")
need(json.loads((root/"manifest.json").read_text())["version"]==version,"INSTALLED_VERSION")
actual={}
for p in root.rglob("*"):
    need(not p.is_symlink(),"INSTALLED_SYMLINK")
    if p.is_file() and "__pycache__" not in p.parts and p.suffix!=".pyc":
        actual["custom_components/comelit/"+p.relative_to(root).as_posix()]=[sha(p),stat.S_IMODE(p.stat().st_mode)]
if actual!=expected:
    missing=set(expected)-set(actual); extra=set(actual)-set(expected)
    different_bytes=[n for n in sorted(set(actual)&set(expected)) if actual[n][0]!=expected[n][0]]
    different_modes=[[n,oct(actual[n][1]),oct(expected[n][1])] for n in sorted(set(actual)&set(expected)) if actual[n][1]!=expected[n][1]]
    print("INSTALLED_MISMATCH="+json.dumps({"missing":sorted(missing),"extra_count":len(extra),"bytes":different_bytes,"modes":different_modes},separators=(",",":")),file=sys.stderr)
    raise SystemExit("INSTALLED_BYTES_MODES")
marker=Path("/config/.storage/comelit.media-reservation")
guard=Path(str(marker)+".guard")
need(not os.path.lexists(marker),"RESERVATION_PRESENT_OR_AMBIGUOUS")
if os.path.lexists(guard):
    need(stat.S_ISREG(guard.lstat().st_mode) and not guard.is_symlink() and guard.lstat().st_size==0,"GUARD_KIND")
if stage=="after":
    need(guard.is_file() and not guard.is_symlink(),"GUARD_NOT_PRESENT")
helpers=[]
for p in Path("/proc").iterdir():
    if not p.name.isdigit():continue
    try:
        comm=(p/"comm").read_text().strip()
        try: exe=os.readlink(p/"exe")
        except FileNotFoundError: exe=""
        # Check readability in the actual PID namespace without printing data.
        (p/"cmdline").read_bytes()
    except (FileNotFoundError,ProcessLookupError):
        continue
    except (PermissionError,OSError):
        raise SystemExit("PROC_READ_AMBIGUOUS")
    if comm in ("comelit-v4","comelit-media") or Path(exe).name in ("comelit-v4","comelit-media"):
        helpers.append((comm,exe))
need(len(helpers)==1 and helpers[0]==("comelit-v4",str(root/"native/comelit-v4")),"HELPER_COUNT_OR_IDENTITY")
print(json.dumps({"version":version,"files":len(actual),"helper_count":1,"marker":"absent","guard":"present" if os.path.lexists(guard) else "absent","proc":"readable"}))
'''

EXTRACT=r'''
import hashlib,json,os,stat,sys,zipfile
from pathlib import Path
stage=Path(sys.argv[1]); expected=json.loads(sys.argv[2]); digest=sys.argv[3]
def need(x,y):
    if not x: raise SystemExit(y)
zpath=stage/"candidate.zip"
need(hashlib.sha256(zpath.read_bytes()).hexdigest()==digest,"GUEST_ZIP_HASH")
prefix="custom_components/comelit/"
dest=stage/"new"
need(not dest.exists(),"STAGE_EXISTS")
dest.mkdir(mode=0o755)
with zipfile.ZipFile(zpath) as z:
    need(z.testzip() is None and len(z.infolist())==74 and set(z.namelist())==set(expected),"ZIP_LAYOUT")
    for e in z.infolist():
        need(e.filename.startswith(prefix) and not e.is_dir(),"ZIP_PATH")
        rel=Path(e.filename[len(prefix):])
        need(not rel.is_absolute() and ".." not in rel.parts and len(rel.parts)>0,"ZIP_TRAVERSAL")
        b=z.read(e);mode=e.external_attr>>16
        need(stat.S_ISREG(mode) and [hashlib.sha256(b).hexdigest(),stat.S_IMODE(mode)]==expected[e.filename],"ZIP_MEMBER")
        p=dest/rel;p.parent.mkdir(parents=True,exist_ok=True)
        with p.open("xb") as f:f.write(b)
        p.chmod(stat.S_IMODE(mode))
    for p in [dest,*[x for x in dest.rglob("*") if x.is_dir()]]:p.chmod(0o755)
print("GUEST_STAGE_BYTES_MODES=PASS")
'''

def ct_check():
    return json.loads(run(["pct","exec",CT,"--","runuser","-u","hermes","--","python3","-I","-c",CT_CHECK,Q,A2,TREE,B35,B35_TREE],timeout=180))
def compact(x):return json.dumps(x,separators=(",",":"))
def core_running():
    return qga(["docker","inspect","-f","{{.State.Running}}","homeassistant"])=="true"

def main():
    global PHASE,STAGE
    need(os.geteuid()==0,"ROOT_REQUIRED")
    need(sys.argv[1:]==["--resume-staged","--owner-ui-idle-confirmed"],"EXPLICIT_OWNER_UI_CONFIRMATION_REQUIRED")
    say("PROJECT=Comelit P135; OPERATION=INSTALL_B36_A2")
    say("CANDIDATE="+A2+" TREE="+TREE)
    inv=ct_check()
    need(len(inv["old"])==74 and len(inv["new"])==74,"INVENTORY_COUNT")
    for rev,label in ((B35,"B35"),(A2,"B36_A2")):
        say(label+"_ZIP_MODE_NORMALIZATION_COUNT="+str(len(inv["normalized"][rev])))
    raw=run(["pct","exec",CT,"--","runuser","-u","hermes","--","cat",ZIP])
    need(sha(raw)==ZIP_SHA,"HOST_ZIP_HASH")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        need(z.testzip() is None and len(z.infolist())==74 and set(z.namelist())==set(inv["new"]),"HOST_ZIP_LAYOUT")
        for e in z.infolist():
            mode=e.external_attr>>16
            expected_hash,expected_mode=inv["new"][e.filename]
            need(stat.S_ISREG(mode),"HOST_ZIP_KIND:"+e.filename)
            need(sha(z.read(e))==expected_hash,"HOST_ZIP_BYTES:"+e.filename)
            need(stat.S_IMODE(mode)==expected_mode,"HOST_ZIP_MODE:"+e.filename+":"+oct(stat.S_IMODE(mode))+":expected="+oct(expected_mode))
        need(inv["new"][PREFIX+"native/comelit-v4"]==[NATIVE,0o755] and inv["new"][PREFIX+"native/comelit-media"]==[MEDIA,0o755],"NATIVE_HASH")
        need(json.loads(z.read(PREFIX+"manifest.json"))["version"]=="1.7.32b36","PACKAGE_VERSION")
    say("CANDIDATE_PACKAGE_AND_BOARD_GUARDS=PASS")
    need(core_running(),"CORE_NOT_RUNNING")
    say("B35_RUNTIME_CHECK="+ha_py(HA_CHECK,compact(inv["old"]),"1.7.32b35","before"))
    PHASE="stage_only"
    STAGE=RESUME_STAGE
    guest="/config/"+Path(STAGE).name
    # Reuse the retained verified stage, never extract or overwrite again.
    stage_check=r'''
import hashlib,json,os,stat,sys
from pathlib import Path
p=Path(sys.argv[1]); expected=json.loads(sys.argv[2]); digest=sys.argv[3]
def need(x,y):
    if not x: raise SystemExit(y)
need(p.is_dir() and not p.is_symlink() and p.resolve()==p,"RESUME_STAGE_PATH")
need(not os.path.lexists(p/"previous"),"RESUME_BACKUP_ALREADY_EXISTS")
z=p/"candidate.zip"; new=p/"new"
need(z.is_file() and not z.is_symlink() and hashlib.sha256(z.read_bytes()).hexdigest()==digest,"RESUME_ZIP_HASH")
need(new.is_dir() and not new.is_symlink(),"RESUME_NEW_PATH")
actual={}
for f in new.rglob("*"):
    need(not f.is_symlink(),"RESUME_SYMLINK")
    if f.is_dir():continue
    need(f.is_file(),"RESUME_FILE_KIND")
    actual["custom_components/comelit/"+f.relative_to(new).as_posix()]=[hashlib.sha256(f.read_bytes()).hexdigest(),stat.S_IMODE(f.stat().st_mode)]
need(actual==expected,"RESUME_BYTES_MODES")
print("RETAINED_STAGE_BYTES_MODES=PASS")
'''
    say("BACKUP_AND_STAGE="+STAGE)
    say(ha_py(stage_check,guest,compact(inv["new"]),ZIP_SHA))
    say("OWNER_UI_CONFIRMATION=EXPLICIT_COMMAND_ARGUMENT")
    need(core_running(),"CORE_STATE_CHANGED")
    say("IMMEDIATE_LOCAL_GATE="+ha_py(HA_CHECK,compact(inv["old"]),"1.7.32b35","immediate"))
    PHASE="core_stop_requested"
    qga(["ha","core","stop"],timeout=240)
    need(not core_running(),"CORE_STOP_NOT_CONFIRMED")
    say("CORE_STOP=CONFIRMED")
    PHASE="backup_and_swap"
    # Same filesystem rename preserves complete old tree, including modes.
    # No marker/guard operations, no .storage or config writes.
    sh('test ! -e "$1/previous"; test -d "$1/new"; test -d "$2"; test ! -e "$3"; test ! -L "$3"; mv "$2" "$1/previous"; mv "$1/new" "$2"; sync',STAGE,ROOT+"/custom_components/comelit",ROOT+"/.storage/comelit.media-reservation")
    say("B35_BACKUP=YES; B35_BACKUP_PATH="+STAGE+"/previous")
    since=qga(["date","-u","+%Y-%m-%dT%H:%M:%SZ"])
    PHASE="core_start_requested"
    qga(["ha","core","start"],timeout=240)
    need(core_running(),"CORE_START_NOT_CONFIRMED")
    say("CORE_START=CONFIRMED")
    # Bounded deterministic wait for the intended listener; no restart/retry.
    PHASE="readback"
    deadline=time.monotonic()+120
    last=None
    while time.monotonic()<deadline:
        try:
            last=ha_py(HA_CHECK,compact(inv["new"]),"1.7.32b36","after")
            break
        except (RuntimeError,subprocess.TimeoutExpired):
            time.sleep(5)
    need(last is not None,"POST_INSTALL_RUNTIME_NOT_CONFIRMED")
    say("B36_RUNTIME_CHECK="+last)
    say("INSTALLED_FILES_AND_MODES=PASS")
    # Count only known exact strings from this start; never emit raw log lines.
    logscan=r'''if ! log=$(docker logs --since "$1" homeassistant 2>&1); then printf "LOG_READ=UNAVAILABLE\n"; exit 0; fi
for tag in "P135_TRANSPORT_GUARD=PASS" "P135_TRANSPORT_GUARD=BLOCKED" "P135_RESERVATION_RECOVERY=NO_STALE" "P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED" "P135_RESERVATION_RECOVERY=BLOCKED" "Comelit ring listener READY for persistent 3300s cycle"; do
    n=$(printf "%s\n" "$log" | grep -Fc "$tag" || true); printf "%s count=%s\n" "$tag" "$n"
done'''
    deadline=time.monotonic()+60
    logs=""
    while time.monotonic()<deadline:
        logs=sh(logscan,since)
        need("P135_TRANSPORT_GUARD=BLOCKED count=0" in logs and "P135_RESERVATION_RECOVERY=BLOCKED count=0" in logs or logs=="LOG_READ=UNAVAILABLE","NATIVE_ADMISSION_BLOCKED_OR_AMBIGUOUS")
        if "P135_TRANSPORT_GUARD=PASS count=1" in logs and "P135_RESERVATION_RECOVERY=NO_STALE count=1" in logs and "Comelit ring listener READY for persistent 3300s cycle count=1" in logs:
            break
        if logs=="LOG_READ=UNAVAILABLE":break
        time.sleep(5)
    say(logs)
    observed=("P135_TRANSPORT_GUARD=PASS count=1" in logs and "P135_RESERVATION_RECOVERY=NO_STALE count=1" in logs and "Comelit ring listener READY for persistent 3300s cycle count=1" in logs and "P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED count=0" in logs)
    say("NATIVE_ADMISSION_LOGS="+("OBSERVED" if observed else "NOT_CONFIRMED"))
    say("PHYSICAL_ACCEPTANCE=NOT_RUN")
    say("REMOTE_RELEASE=NOT_PROVEN")
    say("RESERVATION_MANUALLY_CHANGED=NO")
    say("CANDIDATE_PUBLISHED=NO")
    say("DEPLOYMENT=FILES_PASS_RUNTIME_UI_READBACK_REQUIRED")
    say("UI_READBACK_REQUIRED=listener_READY,call_state_idle,no_media_activation")
    PHASE="complete"

if __name__=="__main__":
    try:main()
    except Exception as e:
        # Never print raw command output or exceptions containing argv/secrets.
        say("DEPLOYMENT=HOLD")
        say("PHASE="+PHASE)
        say("STAGE="+str(STAGE))
        say("REASON="+(str(e) if isinstance(e,RuntimeError) else type(e).__name__))
        say("NO_AUTOMATIC_RESTART_OR_ROLLBACK=YES")
        sys.exit(1)
