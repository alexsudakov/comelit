#!/usr/bin/env python3
"""Correct the two obsolete watchdog tests, freeze a new local child and qualify.
No Hermes/Codex execution, network access in tests, publication or HA changes.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import tempfile
import zipfile

os.umask(0o022)
os.environ.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
                  GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1",
                  LC_ALL="C")
WORK = Path("/var/tmp/comelit-p135-local-20261210")
SRC = WORK / "src"
FROZEN = Path("/var/tmp/p134-qualification.mo8R2v/src")
BUILD = WORK / "p135-native.r0b_6ptf/build"
BASE = "4933c98ab4f4ff5c0f176ccddc187680678b728f"
B35 = "bd3acfe7dc245b4deab23010e3a6692bfb92fcad"
B35_TREE = "6a8c2b98e53181632f30a6d24c8b65f1b0f57172"
NATIVE = "20e6aacb908699136922bb37af7229a84378d376ea04870458fdb3b05d8a18e9"
OLD = "a855f84841507795d2dcd90106ac169ac42db83122b4a7d98c9e1d823172703a"
MEDIA_SHA = "b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab"
INFO_SHA = "172a4daeb2f41dc7016d105c66bc52be0f39b8dd96763261ef6649e8c4f03e60"
BUILD_LOG_SHA = "dc7651fe0e2e83632890c7c841fa5a85b370d5328ef48c8cd58738c67e836570"
IMAGE = "sha256:27dfc103472981531d590a4e830acf804d4cd7afbba7d14b05f4c35ac783c242"
BROWSER_IMAGE = "sha256:dcc5531e97840b9b5e794f2814476b21571c5124a3fca2267d73041f56e7580e"
DEPS = Path("/var/tmp/p134-browser.zZ5bKj/deps")
D = "safety-poc/research/media/v1/"
C = "custom_components/comelit/"
INFO = D + "P135_BUILD_INFO.txt"
PIN_TEST = "safety-poc/tests/test_issue319_media_owner_call_adapter.py"
PROV_TEST = "safety-poc/tests/test_p116_r60_post_call_fast_recovery.py"
SPEC = "docs/codex-completion/PROJECT_SPEC.md"
ACCEPT = "docs/codex-completion/ACCEPTANCE.md"
CURRENT = "docs/codex-completion/CURRENT_STATE.md"
EXPECTED = {
    ".github/workflows/comelit-candidate-package.yml",
    C + "manifest.json", C + "native/comelit-v4", C + "runtime.py",
    D + "entrance_p128_preview.c", D + "entrance_p128_unified_transport_transform.py",
    "safety-poc/tests/native/p128_unified_transport_harness.c",
    "safety-poc/tests/test_call_state_sensor.py",
    INFO,
}
DOCS_TESTS = {PIN_TEST, PROV_TEST, SPEC, ACCEPT, CURRENT}
REF = "refs/heads/candidate/p135-b36-local-frozen-20261211"

def need(ok, reason):
    if not ok:
        raise SystemExit("P135_BLOCKED=" + reason)

def say(s):
    print(s, flush=True)

def git(*args, cwd=None, env=None):
    cwd = SRC if cwd is None else cwd
    return subprocess.check_output(["git", "-C", str(cwd), *args],
                                   text=True, env=env).strip()

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def once(s, old, new):
    need(s.count(old) == 1, "ANCHOR:" + repr(old[:120]))
    return s.replace(old, new, 1)

def board_guard():
    h = Path.home() / ".hermes"
    b = "dev-native-comelit"
    need(not (h / "ESTOP").exists(), "ESTOP")
    d = json.loads((h / "dev-v2/publication" / b / "state.json").read_text())
    need(d.get("board") == b and d.get("state") == "OPEN" and d.get("pending") is None, "PUBLICATION")
    db = h / "kanban-native-auto/kanban/boards" / b / "kanban.db"
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2) as c:
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        need(c.execute("SELECT count(*) FROM tasks WHERE status='running' OR (claim_lock IS NOT NULL AND claim_lock != '')").fetchone()[0] == 0, "ACTIVE_TASK")
        need(c.execute("SELECT count(*) FROM task_runs WHERE ended_at IS NULL").fetchone()[0] == 0, "OPEN_RUNS")
        scheduled = {r[0] for r in c.execute("SELECT id FROM tasks WHERE status='scheduled'")}
        need(scheduled == set("t_00a9c4ce t_1f50ee2f t_3d9b1e31 t_43006967 t_6fddd3b7 t_83171381 t_90b46044 t_cd200316 t_ec7c95fe t_ef238efe t_fe75b5a3".split()), "BOARD_DRIFT")
    need(subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "codex"],
                        stdout=subprocess.DEVNULL).returncode == 1, "CODEX_PROCESS_OR_PROBE_FAILURE")

def status_paths():
    a = subprocess.check_output(["git", "-C", str(SRC), "status", "--porcelain",
                                 "--untracked-files=all", "-z"]).decode().split("\0")
    result = set()
    for line in a:
        if not line:
            continue
        need(line[:3] in (" M ", "?? ", "M  ", "A  "), "STATUS_KIND:" + line[:2])
        result.add(line[3:])
    return result

def docker(*args):
    return ["docker", "--host", "unix:///var/run/docker.sock", *args]

def provenance(root):
    p = root / INFO
    need(sha(p) == INFO_SHA and p.read_bytes() == (BUILD / "P128_BUILD_INFO.txt").read_bytes(), "BUILD_INFO")
    meta = dict(x.split("=", 1) for x in p.read_text().splitlines() if "=" in x)
    inputs = {
        "builder_sha256": D + "build_p128_unified_transport.sh",
        "base_source_sha256": "safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c",
        "r68_transform_sha256": D + "entrance_p116_r68_ringid_probe_transform.py",
        "preview_source_sha256": D + "entrance_p128_preview.c",
        "transform_sha256": D + "entrance_p128_unified_transport_transform.py",
        "harness_source_sha256": "safety-poc/tests/native/p128_unified_transport_harness.c",
    }
    for k, file in inputs.items():
        need(meta.get(k) == sha(root / file), "BUILD_INPUT:" + k)
    need(meta.get("apk_manifest_sha256") == sha(Path("/home/hermes/musl-apk-closure-p80/MANIFEST.sha256")), "APK_MANIFEST")
    need(meta.get("alpine_image_id") == "sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b", "BUILD_IMAGE")
    for slot in ("a", "b"):
        need(sha(BUILD / slot / "comelit-v4") == NATIVE, "A_B_BINARY")
        need(sha(BUILD / slot / "comelit-v4.c") == meta.get("generated_source_sha256"), "GENERATED_SOURCE")
        need(sha(BUILD / slot / "p128-harness") == meta.get("harness_sha256"), "HARNESS_IDENTITY")
    need(meta.get("native_binary_sha256") == meta.get("build_b_sha256") == NATIVE, "BUILD_META_BINARY")
    need(sha(root / (C + "native/comelit-v4")) == NATIVE, "NATIVE_PIN")
    need(sha(root / (C + "native/comelit-media")) == MEDIA_SHA, "MEDIA_PIN")
    need(json.loads((root / (C + "manifest.json")).read_text())["version"] == "1.7.32b36", "VERSION")
    need(NATIVE in (root / ".github/workflows/comelit-candidate-package.yml").read_text(), "WORKFLOW_PIN")
    log = BUILD.parent / "build.log"
    need(sha(log) == BUILD_LOG_SHA and "P135_NATIVE_GENERATION_RECOVERY=PASS" in log.read_text(errors="replace"), "HARNESS_LOG")


FAILED = "2461d99eae7f333cd5e7e3cc0aceb85528f12d46"
FAILED_TREE = "66a70c08a7dc8d3c96f763d04cc324a8e7adbeb2"
FAILED_DIR = WORK / "p135-qualification.6w2tfm9h"
FAILED_SRC = FAILED_DIR / "src"
FAILED_LOG = "c86357c21ad971edfbfff29f3a45510aa7d1cd792ab29a33ffeaf1f76321b5e5"
OLD_ZIP_SHA = "74a35989946663ccf4b2f55c853ee7a87cfab2d37d3f51a8aad91816906f6fb1"
OLD_REF = REF
REF = "refs/heads/candidate/p135-b36-local-frozen-a1-20261211"
EMIT = "tests/miniapp/test_issue319_media_owner_emit.py"
QUAL = "tests/miniapp/test_issue319_offline_qualification.py"
need(os.getuid() != 0 and Path.home() == Path("/home/hermes"), "WRONG_OPERATOR")
board_guard()
for p in (WORK, SRC, FROZEN, BUILD, FAILED_DIR, FAILED_SRC):
    need(p.is_dir() and p.resolve() == p and p.stat().st_uid == os.getuid(), "PATH")
need(git("rev-parse", OLD_REF) == FAILED, "FAILED_REF")
# The interrupted script switched the original preparation checkout to an
# extra local branch at FAILED. Verify that exact state; leave it untouched.
need(git("branch", "--show-current") == "p135-b36-watchdog-a1" and
     git("rev-parse", "HEAD") == FAILED and
     git("rev-parse", "HEAD^{tree}") == FAILED_TREE and
     not git("status", "--porcelain", "--untracked-files=all") and
     not git("remote"), "INTERRUPTED_ORIGINAL_DRIFT")
need(git("rev-parse", "HEAD", cwd=FAILED_SRC) == FAILED, "FAILED_HEAD")
need(git("rev-parse", "HEAD^{tree}", cwd=FAILED_SRC) == FAILED_TREE, "FAILED_TREE")
need(git("rev-parse", FAILED + "^", cwd=FAILED_SRC) == B35, "FAILED_PARENT")
need(not git("status", "--porcelain", "--untracked-files=all", cwd=FAILED_SRC), "FAILED_CHECKOUT_DIRTY")
need(not git("remote", cwd=FAILED_SRC) and
     git("rev-parse", "--is-shallow-repository", cwd=FAILED_SRC) == "false" and
     not (FAILED_SRC / ".git/objects/info/alternates").exists(), "FAILED_ISOLATION")
need(sha(FAILED_DIR / "MINIAPP.log") == FAILED_LOG, "FAILED_LOG")
need((FAILED_DIR / "checks.tsv").read_text() == "MINIAPP\t1\t" + FAILED_LOG + "\n", "FAILED_CHECKS")
log_text = (FAILED_DIR / "MINIAPP.log").read_text(errors="replace")
for finding in ("FAILED tests/miniapp/test_issue319_media_owner_emit.py::test_listener_delivers_ring_and_updates_call_state_during_preview_stop",
                "FAILED tests/miniapp/test_issue319_offline_qualification.py::test_issue319_runtime_timeout_wires_shadow_boundary_before_failure",
                "2 failed, 622 passed"):
    need(finding in log_text, "FAILED_FINDING")
need(sha(FAILED_DIR / "comelit-1.7.32b36-HA-install.zip") == OLD_ZIP_SHA, "FAILED_ZIP")
need(git("rev-parse", "HEAD", cwd=FROZEN) == B35 and
     git("rev-parse", "HEAD^{tree}", cwd=FROZEN) == B35_TREE and
     not git("status", "--porcelain", "--untracked-files=all", cwd=FROZEN), "B35_FROZEN")
need(not git("diff", BASE, FAILED, "--", ".dev/hermes-dev.yaml", "safety-poc/scripts/dev_v2_offline_safety.sh", cwd=FAILED_SRC), "POLICY_DRIFT")
provenance(FAILED_SRC)
for image in (IMAGE, BROWSER_IMAGE):
    need(subprocess.check_output(docker("image", "inspect", "--format", "{{.Id}}", image), text=True).strip() == image, "LOCAL_IMAGE")
need(sha(DEPS / "package-lock.json") == "5a64d60262b3bb4ea53e568d1bab77c85dfb3251aed9f8b3c78388e565b21452", "BROWSER_LOCK")
need(json.loads((DEPS / "node_modules/playwright/package.json").read_text())["version"] == "1.62.1", "PLAYWRIGHT_VERSION")
for p, blob in [(EMIT,"e3efddd32b12a67fd68576b88cbb77b865940d94"),
                (QUAL,"2fcb73bc60fa77b3adf34365f3197f2ed4745a46")]:
    need(git("hash-object", p, cwd=FAILED_SRC) == blob, "TEST_BLOB:" + p)
say("P135_FAILED_CANDIDATE_PRESERVED=PASS")

# Retain the original failed tree, log, refs, and its qualification checkout.
correction = WORK / "p135-watchdog-a1.gibd1tr7"
SRC = correction / "src"
say("CORRECTIVE_DIR=" + str(correction))
for p in (correction, SRC, SRC / ".git"):
    need(p.is_dir() and p.resolve() == p and p.stat().st_uid == os.getuid(), "CORRECTIVE_PATH")
need(git("rev-parse", "--show-toplevel") == str(SRC), "CORRECTIVE_ROOT")
need(git("rev-parse", "HEAD") == FAILED and
     git("rev-parse", "HEAD^{tree}") == FAILED_TREE, "CORRECTIVE_INITIAL_TREE")
need(set(p.name for p in SRC.iterdir()) == {".git"} and
     not git("ls-files"), "CORRECTIVE_NOT_UNCHECKED")
need(git("remote") == "origin" and
     git("remote", "get-url", "origin") == str(FAILED_SRC), "CORRECTIVE_ORIGIN")
need(not (SRC / ".git/objects/info/alternates").exists() and
     git("rev-parse", "--is-shallow-repository") == "false", "CORRECTIVE_ISOLATION")
for ref in ("refs/heads/p135-b36-watchdog-a1", REF):
    need(subprocess.run(["git", "-C", str(SRC), "show-ref", "--verify", "--quiet", ref]).returncode == 1, "CORRECTIVE_REF_EXISTS")
board_guard()
git("checkout","-b","p135-b36-watchdog-a1",FAILED, cwd=SRC)
git("remote","remove","origin", cwd=SRC)
need(git("branch","--show-current") == "p135-b36-watchdog-a1" and not git("remote"), "CORRECTIVE_BRANCH")
say("P135_INTERRUPTED_CHECKOUT_RECOVERY=PASS")
need(git("rev-parse","HEAD^{tree}") == FAILED_TREE and not git("status","--porcelain","--untracked-files=all"),"CORRECTIVE_IDENTITY")
need(not (SRC / ".git/objects/info/alternates").exists(),"CORRECTIVE_ALTERNATES")
changes = {}
s = (SRC / EMIT).read_text()
s = once(s, '''        boundary.set()
        await runtime._call_state_timeout_task
        assert sleeps == [120.0, 120.0]
        assert runtime.call_status()["last_error"] == "call_state_timeout"
        await dispatch()
''', '''        before_watchdog = runtime.call_status()
        assert before_watchdog["state"] == "ringing"
        assert before_watchdog["event_id"] == second
        assert before_watchdog["last_error"] is None
        handoff = runtime._attached_call_handoff
        boundary.set()
        await runtime._call_state_timeout_task
        assert sleeps == [120.0, 120.0]
        assert runtime.call_status() == before_watchdog
        assert runtime._attached_call_handoff == handoff
        assert len(events) == 2 and commands == [b"open 1\\n"]
        # The previous generation is not a terminal for the current call.
        await dispatch("P128_CALL_RELEASED=1")
        assert runtime.call_status() == before_watchdog
        # A scoped release still ends the call after the diagnostic boundary.
        await dispatch("P128_CALL_RELEASED=2")
        assert runtime.call_status()["state"] == "idle"
        assert runtime.call_status()["event_id"] is None
        assert runtime.call_status()["last_error"] is None
        assert len(events) == 2 and commands == [b"open 1\\n"]
        await dispatch()
''')
changes[EMIT] = s
s = (SRC / QUAL).read_text()
s = once(s, 'def test_issue319_runtime_timeout_wires_shadow_boundary_before_failure() -> None:',
         'def test_issue319_runtime_timeout_wires_diagnostic_shadow_boundary_only() -> None:')
s = once(s, '''    failure = 'self._call_state_tracker().fail_active("call_state_timeout")'
    assert method.count(boundary) == 1
    assert method.count(failure) == 1
    assert method.index(boundary) < method.index(failure)
''', '''    assert method.count(boundary) == 1
    # The boundary belongs to the diagnostic shadow model, not to the
    # production call/media lifecycle. Behavioral assertions are exercised
    # by the Ring dispatch test and the call-state watchdog regression.
    assert "fail_active(" not in method
    assert "remote_release(" not in method
    assert "_attached_call_handoff" not in method
    assert "_notify_status(" not in method
''')
changes[QUAL] = s
for p, content in changes.items():
    compile(content,p,"exec")
board_guard()
for p, content in changes.items():
    (SRC / p).write_text(content)
git("diff","--check")
need(status_paths() == {EMIT, QUAL},"CORRECTIVE_SCOPE")
git("add","--",EMIT,QUAL)
need(set(git("diff","--cached","--name-only").splitlines()) == {EMIT,QUAL},"INDEX_SCOPE")
need(not git("diff","--name-only") and not git("ls-files","--others","--exclude-standard"),"UNSTAGED")
git("diff","--cached","--check")
tree = git("write-tree")
env = dict(os.environ,GIT_AUTHOR_NAME="Comelit local operator",GIT_AUTHOR_EMAIL="local-operator@invalid",
           GIT_COMMITTER_NAME="Comelit local operator",GIT_COMMITTER_EMAIL="local-operator@invalid")
commit = git("commit-tree",tree,"-p",FAILED,"-m","P135: align watchdog regression tests with diagnostic-only call lifecycle",env=env)
git("update-ref",REF,commit,"0"*40)
need(git("rev-parse",REF+"^{tree}")==tree and git("rev-parse",commit+"^")==FAILED,"FREEZE_IDENTITY")
need(set(git("diff","--name-only",FAILED,commit).splitlines())=={EMIT,QUAL},"EXACT_CORRECTIVE_DIFF")
need(not git("diff",FAILED,commit,"--",C,"safety-poc/research",".dev",".github"),"PRODUCTION_DRIFT")
say("BASE="+BASE)
say("PARENT="+FAILED)
say("CANDIDATE="+commit)
say("TREE="+tree)
say("LOCAL_REF="+REF)
say("LOCAL_REF_REPO="+str(SRC))
say("P135_CORRECTIVE_TEST_ONLY=PASS")
run = Path(tempfile.mkdtemp(prefix="p135-qualification.", dir=WORK))
candidate = run / "src"
say("QUALIFICATION_DIR=" + str(run))
subprocess.run(["git", "clone", "--no-hardlinks", "--no-checkout", "--", str(SRC), str(candidate)],
               check=True, stdout=subprocess.DEVNULL)
git("checkout", "--detach", commit, cwd=candidate)
need(git("remote", "get-url", "origin", cwd=candidate) == str(SRC), "QUAL_ORIGIN")
git("remote", "remove", "origin", cwd=candidate)
need(not (candidate / ".git/objects/info/alternates").exists(), "QUAL_ALTERNATES")
need(git("rev-parse", "HEAD^{tree}", cwd=candidate) == tree and
     not git("status", "--porcelain", "--untracked-files=all", cwd=candidate), "QUAL_IDENTITY")
need(git("rev-parse", "--is-shallow-repository", cwd=candidate) == "false", "QUAL_SHALLOW")
provenance(candidate)
for name in ("comelit-v4", "comelit-media"):
    need(stat.S_IMODE((candidate / (C + "native/" + name)).stat().st_mode) == 0o755, "NATIVE_FS_MODE")
git("diff", "--check", BASE, commit, cwd=candidate)
say("FROZEN_CHECKOUT_PROVENANCE=PASS")

# Same deterministic archive structure as the project's packaging workflow.
root = candidate / C
included = sorted((p for p in root.rglob("*") if p.is_file() and
                   "__pycache__" not in p.parts and p.suffix != ".pyc" and
                   not p.name.startswith(".")), key=lambda p:p.relative_to(root).as_posix())
need(len(included) >= 70 and all(not p.is_symlink() for p in included), "PACKAGE_INPUTS")
archive_path = run / "comelit-1.7.32b36-HA-install.zip"
with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for p in included:
        info = zipfile.ZipInfo(C + p.relative_to(root).as_posix(), date_time=(2026, 11, 3, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = (0o100755 if p.name in ("comelit-v4","comelit-media") else 0o100644) << 16
        z.writestr(info, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
with zipfile.ZipFile(archive_path) as z:
    need(z.testzip() is None and len(z.namelist()) == len(included), "PACKAGE_CRC")
    for p in included:
        name = C + p.relative_to(root).as_posix()
        need(z.read(name) == p.read_bytes(), "PACKAGE_BYTES")
        if p.name in ("comelit-v4","comelit-media"):
            need(z.getinfo(name).external_attr >> 16 == 0o100755, "PACKAGE_MODE")
say("PACKAGE=" + str(archive_path))
say("PACKAGE_FILES=" + str(len(included)))
say("PACKAGE_SHA256=" + sha(archive_path))
need(sha(archive_path) == OLD_ZIP_SHA, "TEST_ONLY_PACKAGE_DRIFT")
say("PACKAGE_IDENTITY=PASS")
say("PACKAGE_UNCHANGED_FROM_FAILED_TREE=PASS")

# Each required command runs in the retained pinned image on one read-only tree.
# No role receipts are created; this is operator-side qualification.
checks = [
    ("FOCUSED_WATCHDOG", "python3.12 -m pytest -q -p no:cacheprovider tests/miniapp/test_issue319_media_owner_emit.py tests/miniapp/test_issue319_offline_qualification.py", 120),
    ("MINIAPP", "python3.12 -m pytest -q -p no:cacheprovider tests/miniapp", 300),
    ("COMPILEALL", "python3.12 -m compileall -q custom_components/comelit/miniapp tests/miniapp", 120),
    ("JS_HOST", "node --check custom_components/comelit/frontend/miniapp/host.js", 60),
    ("JS_WEBCODECS", "node --check custom_components/comelit/frontend/miniapp/webcodecs.js", 60),
    ("JS_HLS", "node --check custom_components/comelit/frontend/miniapp/vendor/hls.min.js", 60),
    ("JS_CARD", "node --check custom_components/comelit/frontend/comelit-card.js", 60),
    ("OFFLINE_SAFETY", "sh safety-poc/scripts/dev_v2_offline_safety.sh", 960),
    ("BROWSER_VIEWER", "node tests/miniapp/viewer.browser.cjs", 300),
    ("BROWSER_WEBCODECS", "node tests/miniapp/webcodecs.browser.cjs", 300),
]
records = []
def checked_container(name, command, seconds):
    browser = name.startswith("BROWSER_")
    image = BROWSER_IMAGE if browser else IMAGE
    cidfile = run / (name + ".cid")
    log = run / (name + ".log")
    extra = ["-v", str(DEPS) + ":/deps:ro", "-e", "NODE_PATH=/deps/node_modules",
             "-e", "PLAYWRIGHT_BROWSERS_PATH=/ms-playwright"] if browser else []
    # The source-tree Git metadata is available without mounting any other checkout.
    argv = docker("run", "--rm", "--pull", "never", "--init",
                  "--cidfile", str(cidfile), "--network", "none", "--cap-drop", "ALL",
                  "--security-opt", "no-new-privileges", "--security-opt", "apparmor=unconfined",
                  "--user", f"{os.getuid()}:{os.getgid()}", "--read-only",
                  "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=1g",
                  "--pids-limit", "512", "--cpus", "1.0", "--memory", "5g", "--shm-size", "1g",
                  "-v", str(candidate) + ":/candidate:ro", "-w", "/candidate",
                  "-e", "HOME=/tmp/home", "-e", "XDG_CONFIG_HOME=/tmp/home/xdg",
                  "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PYTHONPYCACHEPREFIX=/tmp/pycache",
                  "-e", "PYTHONUNBUFFERED=1", "-e", "PYTHONFAULTHANDLER=1",
                  *extra, "--entrypoint", "/bin/sh", image, "-euc",
                  "mkdir -p \"$HOME\" \"$XDG_CONFIG_HOME\"; " + command)
    say(name + "=STARTED")
    try:
        with log.open("wb") as stream:
            rc = subprocess.run(["timeout", "--kill-after=20s", str(seconds) + "s", *argv],
                                stdout=stream, stderr=subprocess.STDOUT).returncode
    finally:
        if cidfile.exists():
            cid = cidfile.read_text().strip()
            if re.fullmatch(r"[a-f0-9]{64}", cid):
                readback = subprocess.run(docker("inspect", "--format",
                    '{{.Id}}|{{.Image}}|{{range .Mounts}}{{if eq .Destination "/candidate"}}{{.Source}}{{end}}{{end}}',
                    cid), capture_output=True, text=True)
                if readback.returncode == 0 and readback.stdout.strip() == f"{cid}|{image}|{candidate}":
                    subprocess.run(docker("rm", "-f", cid), stdout=subprocess.DEVNULL, check=True)
    digest = sha(log)
    records.append((name, rc, digest))
    say(f"{name}_RC={rc}")
    say(f"{name}_LOG_SHA256={digest}")
    lines = log.read_text(errors="replace").splitlines()
    if rc:
        say("\n".join(lines[-65:]))
    else:
        for line in lines:
            if re.search(r"(^Ran \d+ tests|^OK|=PASS| passed| skipped|^test_.* \.\.\. skipped)", line):
                say(line[:400])
    need(git("rev-parse", "HEAD^{tree}", cwd=candidate) == tree and
         not git("status", "--porcelain", "--untracked-files=all", cwd=candidate), "POST_CHECK_DRIFT")
    (run / "checks.tsv").write_text("".join(f"{n}\t{r}\t{h}\n" for n,r,h in records))
    return rc

for name, command, seconds in checks:
    if checked_container(name, command, seconds):
        raise SystemExit("P135_BLOCKED=LOCAL_CHECK_FAILED:" + name)
say("BASE_OWNED_CHECKS=7/7_PASS")
say("BROWSER_CHECKS=2/2_PASS")
say("NATIVE_REBUILT=NO")
say("NATIVE_SHA256=" + NATIVE)
say("BUILD_INFO_SHA256=" + INFO_SHA)
say("BUILD_LOG_SHA256=" + BUILD_LOG_SHA)
say("CANDIDATE=" + commit)
say("TREE=" + tree)
say("CHECKS_TSV_SHA256=" + sha(run / "checks.tsv"))
say("P135_LOCAL_OFFLINE=PASS_REVIEW_PENDING")
say("OFFICIAL_VERIFY=NOT_RUN")
say("INDEPENDENT_REVIEW=NOT_RUN")
say("HA_CHANGED=NO")
say("PUSH=NO")
