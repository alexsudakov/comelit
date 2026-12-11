#!/usr/bin/env python3
"""P135 exact a2 read-only review evidence. No candidate execution or mutation."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import zipfile

os.environ.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C", PYTHONDONTWRITEBYTECODE="1")
W=Path("/var/tmp/comelit-p135-local-20261210")
Q=W/"p135-qualification.w3k7bmyl"
S=Q/"src"
BASE="4933c98ab4f4ff5c0f176ccddc187680678b728f"
B35="bd3acfe7dc245b4deab23010e3a6692bfb92fcad"
ORIG="2461d99eae7f333cd5e7e3cc0aceb85528f12d46"
A1="ebe28a3c6e6db1f5f6d784e8ee6aa1197c457f0a"
A2="07bf3b97e4a78a67533d0500e8fba005f5e5f846"
C="custom_components/comelit/"
D="safety-poc/research/media/v1/"
INFO=D+"P135_BUILD_INFO.txt"
NATIVE="20e6aacb908699136922bb37af7229a84378d376ea04870458fdb3b05d8a18e9"
MEDIA="b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab"
ZIP="74a35989946663ccf4b2f55c853ee7a87cfab2d37d3f51a8aad91816906f6fb1"
BUILD=W/"p135-native.r0b_6ptf/build"
def need(ok,why):
    if not ok: raise SystemExit("REVIEW_EVIDENCE_BLOCKED="+why)
def git(*a,cwd=S):
    return subprocess.check_output(["git","-C",str(cwd),"-c","core.fsmonitor=false",*a],timeout=90)
def g(*a,cwd=S): return git(*a,cwd=cwd).decode("utf-8").strip()
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def checked(p,h):
    need(p.is_file() and not p.is_symlink() and sha(p)==h,"HASH:"+p.name)
    print("SHA256",h,str(p))
def section(s): print("\n=== "+s+" ===",flush=True)
def source(p):
    section("EXACT SOURCE "+p)
    print("BLOB="+g("rev-parse",A2+":"+p))
    print(g("show",A2+":"+p))
def guard():
    h=Path.home()/".hermes"; board="dev-native-comelit"
    need(not (h/"ESTOP").exists(),"ESTOP")
    pub=json.loads((h/"dev-v2/publication"/board/"state.json").read_text())
    need(pub.get("board")==board and pub.get("state")=="OPEN" and pub.get("pending") is None,"PUBLICATION")
    db=h/"kanban-native-auto/kanban/boards"/board/"kanban.db"
    with sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=2) as c:
        c.execute("PRAGMA query_only=ON"); c.execute("BEGIN")
        need(c.execute("SELECT count(*) FROM tasks WHERE status='running' OR (claim_lock IS NOT NULL AND claim_lock != '')").fetchone()[0]==0,"ACTIVE_TASK")
        need(c.execute("SELECT count(*) FROM task_runs WHERE ended_at IS NULL").fetchone()[0]==0,"OPEN_RUNS")
        ids={r[0] for r in c.execute("SELECT id FROM tasks WHERE status='scheduled'")}
        need(ids==set("t_00a9c4ce t_1f50ee2f t_3d9b1e31 t_43006967 t_6fddd3b7 t_83171381 t_90b46044 t_cd200316 t_ec7c95fe t_ef238efe t_fe75b5a3".split()),"BOARD_DRIFT")
    need(subprocess.run(["pgrep","-u",str(os.getuid()),"-x","codex"],stdout=subprocess.DEVNULL).returncode==1,"CODEX")
    print("BOARD_READ_ONLY_GUARDS=PASS")
def frozen(p,commit,tree):
    need(p.is_dir() and p.resolve()==p and p.stat().st_uid==os.getuid(),"PATH:"+str(p))
    need(g("rev-parse","HEAD",cwd=p)==commit and g("rev-parse","HEAD^{tree}",cwd=p)==tree,"CHECKOUT_IDENTITY")
    need(not g("status","--porcelain","--untracked-files=all",cwd=p),"DIRTY")
    remotes=g("remote",cwd=p).splitlines()
    shallow=g("rev-parse","--is-shallow-repository",cwd=p)
    alternates=(p/".git/objects/info/alternates").exists()
    print("CHECKOUT_ISOLATION",commit,"remote_count="+str(len(remotes)),"shallow="+shallow,"alternates="+str(alternates),flush=True)
    if p==S:
        need(not remotes and shallow=="false" and not alternates,"A2_ISOLATION")
    else:
        # Historical checkouts are read only; source/diffs come from isolated a2.
        # Their remote configuration is not an admission requirement.
        need(g("rev-parse",commit+"^{tree}")==tree,"HISTORICAL_TREE_IN_A2")
    print("FROZEN",commit,tree,str(p),flush=True)
need(os.getuid()!=0 and Path.home()==Path("/home/hermes"),"WRONG_OPERATOR")
section("IDENTITY AND LINEAGE")
guard()
tree="6573c7d4abebfc94d7cb7249e612fe979712dc23"
frozen(S,A2,tree)
frozen(Path("/var/tmp/p134-qualification.mo8R2v/src"),B35,"6a8c2b98e53181632f30a6d24c8b65f1b0f57172")
frozen(W/"p135-qualification.6w2tfm9h/src",ORIG,"66a70c08a7dc8d3c96f763d04cc324a8e7adbeb2")
frozen(W/"p135-qualification.eha29goc/src",A1,"eb00f3c76bbe496f6bccdf1b0cd86ce046c73db7")
for x,y in [(A2,A1),(A1,ORIG),(ORIG,B35)]:
    need(g("show","-s","--format=%P",x)==y,"PARENT:"+x)
need(subprocess.run(["git","-C",str(S),"merge-base","--is-ancestor",BASE,B35]).returncode==0,"BASE_ANCESTRY")
print("BASE_TREE="+g("rev-parse",BASE+"^{tree}"))
r=W/"p135-offline-a2._uiax89_/src"
need(g("rev-parse","refs/heads/candidate/p135-b36-local-frozen-a2-20261211",cwd=r)==A2,"A2_REF")
a1paths={"tests/miniapp/test_issue319_media_owner_emit.py","tests/miniapp/test_issue319_offline_qualification.py"}
a2paths={"safety-poc/tests/native/whole_tu_stub_include/glib.h","safety-poc/tests/test_runtime_reliability_hardening.py"}
for left,right,paths in [(ORIG,A1,a1paths),(A1,A2,a2paths)]:
    need(set(g("diff","--name-only",left,right).splitlines())==paths,"CORRECTIVE_SCOPE")
need(not g("diff",BASE,A2,"--",".dev/hermes-dev.yaml","safety-poc/scripts/dev_v2_offline_safety.sh"),"POLICY_DRIFT")
need(g("rev-parse",BASE+":.dev/hermes-dev.yaml")=="2ac1ad2ca608f86ab3de6e4850e91cb5d16a1050","POLICY_BLOB")
git("diff","--check",BASE,A2)
for left in (BASE,B35,ORIG,A1):
    section("DIFF INVENTORY "+left+" -> "+A2)
    print(g("diff","--no-renames","--raw","--no-abbrev",left,A2))
    print(g("diff","--no-renames","--numstat",left,A2))
section("PROVENANCE")
checked(S/INFO,"172a4daeb2f41dc7016d105c66bc52be0f39b8dd96763261ef6649e8c4f03e60")
need((S/INFO).read_bytes()==(BUILD/"P128_BUILD_INFO.txt").read_bytes(),"BUILD_INFO_EQUALITY")
meta=dict(x.split("=",1) for x in (S/INFO).read_text().splitlines() if "=" in x)
inputs={"builder_sha256":D+"build_p128_unified_transport.sh","base_source_sha256":"safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c","r68_transform_sha256":D+"entrance_p116_r68_ringid_probe_transform.py","preview_source_sha256":D+"entrance_p128_preview.c","transform_sha256":D+"entrance_p128_unified_transport_transform.py","harness_source_sha256":"safety-poc/tests/native/p128_unified_transport_harness.c"}
for k,p in inputs.items(): checked(S/p,meta[k])
checked(Path("/home/hermes/musl-apk-closure-p80/MANIFEST.sha256"),meta["apk_manifest_sha256"])
need(meta["alpine_image_id"]=="sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b","BUILD_IMAGE")
need(meta["native_binary_sha256"]==meta["build_b_sha256"]==NATIVE,"META_BINARY")
for slot in ("a","b"):
    checked(BUILD/slot/"comelit-v4",NATIVE)
    checked(BUILD/slot/"comelit-v4.c",meta["generated_source_sha256"])
    checked(BUILD/slot/"p128-harness",meta["harness_sha256"])
checked(BUILD.parent/"build.log","dc7651fe0e2e83632890c7c841fa5a85b370d5328ef48c8cd58738c67e836570")
need("P135_NATIVE_GENERATION_RECOVERY=PASS" in (BUILD.parent/"build.log").read_text(errors="replace"),"HARNESS_LOG")
for name,h in [("comelit-v4",NATIVE),("comelit-media",MEDIA)]:
    p=C+"native/"+name
    checked(S/p,h)
    need(stat.S_IMODE((S/p).stat().st_mode)==0o755 and g("ls-tree",A2,"--",p).startswith("100755 "),"NATIVE_MODE")
need(json.loads((S/(C+"manifest.json")).read_text())["version"]=="1.7.32b36","VERSION")
need(NATIVE in (S/".github/workflows/comelit-candidate-package.yml").read_text(),"WORKFLOW_PIN")
section("PACKAGE")
archive=Q/"comelit-1.7.32b36-HA-install.zip"
checked(archive,ZIP)
for folder in ("p135-qualification.6w2tfm9h","p135-qualification.eha29goc"):
    checked(W/folder/archive.name,ZIP)
root=S/C
included={C+p.relative_to(root).as_posix():p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.suffix!=".pyc" and not p.name.startswith(".")}
need(len(included)==74 and all(not p.is_symlink() for p in included.values()),"PACKAGE_INPUTS")
with zipfile.ZipFile(archive) as z:
    need(z.testzip() is None and len(z.namelist())==74 and set(z.namelist())==set(included),"ZIP_PATHS_CRC")
    for n,p in sorted(included.items()):
        mode=0o100755 if n in (C+"native/comelit-v4",C+"native/comelit-media") else 0o100644
        need(z.read(n)==p.read_bytes()==git("show",A2+":"+n) and z.getinfo(n).external_attr>>16==mode,"ZIP_ENTRY:"+n)
        print(oct(mode),sha(p),n)
print("PACKAGE_IDENTITY=PASS")
section("QUALIFICATION EVIDENCE")
checked(Q/"checks.tsv","44047f1b77595c0e793db1bfd00128aac0b8c5586c3d01a4136e6f1df3f75fbc")
records={}
for line in (Q/"checks.tsv").read_text().splitlines():
    n,rc,h=line.split("\t"); need(re.fullmatch(r"[A-Z_]+",n) and n not in records and rc=="0","CHECK_RECORD")
    checked(Q/(n+".log"),h); records[n]=h
need(set(records)==set("FOCUSED_OFFLINE MINIAPP COMPILEALL JS_HOST JS_WEBCODECS JS_HLS JS_CARD OFFLINE_SAFETY BROWSER_VIEWER BROWSER_WEBCODECS".split()),"CHECK_SET")
print((Q/"checks.tsv").read_text())
for n in records:
    print("LOG_SUMMARY",n)
    for line in (Q/(n+".log")).read_text(errors="replace").splitlines():
        if re.search(r"^Ran \d+ tests|^OK(?:\s|$)|^test_.* \.\.\. skipped|^=+ \d+ passed|^\d+ passed|^[A-Z_]+(?:=PASS|=0)$",line):
            print(line[:500])
skips=["test_artifact_is_valid_yaml_and_single_mode_is_explicit","test_callback_encoding_round_trips_without_colon_separator_ambiguity","test_rebuilt_historical_binary_mismatch_is_non_runtime_metadata","test_real_pcap_cli_path_is_available_or_cleanly_absent"]
off=(Q/"OFFLINE_SAFETY.log").read_text(errors="replace")
need("Ran 2567 tests" in off and "OK (skipped=4)" in off and all(x in off for x in skips),"OFFLINE_SUMMARY")
for x in skips:
    matches=g("grep","-n","-A","18","-B","4","-F","def "+x,A2,"--","safety-poc/tests","tests/miniapp")
    print("SKIP_GUARD",x); print(matches)
for folder,name,h in [("p135-qualification.6w2tfm9h","MINIAPP","c86357c21ad971edfbfff29f3a45510aa7d1cd792ab29a33ffeaf1f76321b5e5"),("p135-qualification.eha29goc","OFFLINE_SAFETY","5c52eb118266e35a2aa666f3e92628fd7abf4f402e64682cdc4910ece39586ad")]:
    p=W/folder/(name+".log"); checked(p,h)
    for line in p.read_text(errors="replace").splitlines():
        if re.search(r"^FAIL: |^ERROR: |^FAILED|^=+ .* failed|^Ran \d+ tests",line): print(line[:500])
section("EXACT B35 TO A2 TEXTUAL DELTA")
allowed={".github/workflows/comelit-candidate-package.yml",C+"manifest.json",C+"native/comelit-v4",C+"runtime.py",D+"entrance_p128_preview.c",D+"entrance_p128_unified_transport_transform.py","safety-poc/tests/native/p128_unified_transport_harness.c","safety-poc/tests/test_call_state_sensor.py",INFO,"safety-poc/tests/test_issue319_media_owner_call_adapter.py","safety-poc/tests/test_p116_r60_post_call_fast_recovery.py","docs/codex-completion/PROJECT_SPEC.md","docs/codex-completion/ACCEPTANCE.md","docs/codex-completion/CURRENT_STATE.md"}|a1paths|a2paths
actual=set(g("diff","--name-only",B35,A2).splitlines())
need(actual==allowed,"UNEXPECTED_DELTA_PATHS")
textpaths=sorted(allowed-{C+"native/comelit-v4"})
print(g("diff","--no-ext-diff","--no-textconv","--no-renames","--full-index","-U25",B35,A2,"--",*textpaths))
for p in (".dev/hermes-dev.yaml","safety-poc/scripts/dev_v2_offline_safety.sh","docs/codex-completion/PROJECT_SPEC.md","docs/codex-completion/ACCEPTANCE.md",D+"build_p128_unified_transport.sh",INFO):
    source(p)
section("GENERATED C EXACT CONTEXT")
lines=(BUILD/"a/comelit-v4.c").read_text().splitlines()
# Full spans around recovery functions and call sites; overlapping intervals coalesce.
pattern=re.compile(r"p135_|p128_reserve|p128_release_reservation|p128_unreserve|reservation_guard|flock\(")
ranges=[]
for i,line in enumerate(lines):
    if pattern.search(line):
        a,b=max(0,i-35),min(len(lines),i+55)
        if ranges and a<=ranges[-1][1]: ranges[-1][1]=max(b,ranges[-1][1])
        else: ranges.append([a,b])
need(bool(ranges),"GENERATED_CONTEXT")
for a,b in ranges:
    print("LINES",a+1,b)
    for i in range(a,b): print(f"{i+1}: {lines[i]}")
section("EXACT RUNTIME OWNERSHIP CONTEXT")
p=C+"runtime.py"; lines=g("show",A2+":"+p).splitlines()
pattern=re.compile(r"p135|P135|reservation|_async_expire_call_state|_attached_call_handoff|listener_failure|listener_stopped_during_call",re.I)
ranges=[]
for i,line in enumerate(lines):
    if pattern.search(line):
        a,b=max(0,i-15),min(len(lines),i+20)
        if ranges and a<=ranges[-1][1]: ranges[-1][1]=max(b,ranges[-1][1])
        else: ranges.append([a,b])
for a,b in ranges:
    print("LINES",a+1,b)
    for i in range(a,b): print(f"{i+1}: {lines[i]}")
section("FINAL READBACK")
frozen(S,A2,tree)
guard()
print("REVIEW_EVIDENCE_COLLECTION=PASS")
print("INDEPENDENT_REVIEW=PENDING")
print("CANDIDATE_TESTS_RERUN=NO")
print("HA_CHANGED=NO")
print("CANDIDATE_PUBLISHED=NO")
