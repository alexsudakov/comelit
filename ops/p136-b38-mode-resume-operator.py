#!/usr/bin/env python3
"""Resume b38 after checkout-mode failure; preserve candidate and prior logs."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile

os.umask(0o077)
os.environ.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
                  GIT_TERMINAL_PROMPT="0", LC_ALL="C", PYTHONDONTWRITEBYTECODE="1")
BASE = "4933c98ab4f4ff5c0f176ccddc187680678b728f"
PARENT = "d9307cbecc4602b07f15fc66ed57d1fc711dc040"
PARENT_TREE = "bec2e8dcf9cfd0d141887663ca8464475bbb5fa9"
WORK = Path("/var/tmp/comelit-p136-local-20261212")
OLD = WORK / "p136-a1.__essxnn/src"
OLD_BUILD = Path("/var/tmp/comelit-p135-local-20261210/p135-native.r0b_6ptf/build")
C = "custom_components/comelit/"
D = "safety-poc/research/media/v1/"
PREVIEW = D + "entrance_p128_preview.c"
TRANSFORM = D + "entrance_p128_unified_transport_transform.py"
HARNESS = "safety-poc/tests/native/p128_unified_transport_harness.c"
BUILDER = D + "build_p128_unified_transport.sh"
BINARY = C + "native/comelit-v4"
MEDIA = C + "native/comelit-media"
RUNTIME = C + "runtime.py"
MANIFEST = C + "manifest.json"
WORKFLOW = ".github/workflows/comelit-candidate-package.yml"
PIN_TEST = "safety-poc/tests/test_issue319_media_owner_call_adapter.py"
PROV_TEST = "safety-poc/tests/test_p116_r60_post_call_fast_recovery.py"
INFO = D + "P136_BUILD_INFO.txt"
OLD_INFO = D + "P135_BUILD_INFO.txt"
SPEC = "docs/codex-completion/PROJECT_SPEC.md"
ACCEPT = "docs/codex-completion/ACCEPTANCE.md"
OLD_NATIVE = "20e6aacb908699136922bb37af7229a84378d376ea04870458fdb3b05d8a18e9"
MEDIA_SHA = "b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab"
POLICY = "2ac1ad2ca608f86ab3de6e4850e91cb5d16a1050"
IMAGE = "sha256:27dfc103472981531d590a4e830acf804d4cd7afbba7d14b05f4c35ac783c242"
BROWSER_IMAGE = "sha256:dcc5531e97840b9b5e794f2814476b21571c5124a3fca2267d73041f56e7580e"
DEPS = Path("/var/tmp/p134-browser.zZ5bKj/deps")
APK = Path("/home/hermes/musl-apk-closure-p80")
NATIVE = {BINARY: OLD_NATIVE, MEDIA: MEDIA_SHA}
ENV = dict(os.environ, GIT_AUTHOR_NAME="Comelit local operator",
           GIT_AUTHOR_EMAIL="local-operator@invalid",
           GIT_COMMITTER_NAME="Comelit local operator",
           GIT_COMMITTER_EMAIL="local-operator@invalid")

def need(ok, reason):
    if not ok:
        raise SystemExit("P136_B38_BLOCKED=" + reason)

def say(s):
    print(s, flush=True)

def git(root, *args):
    p = subprocess.run(["git", "-C", str(root), "-c", "core.hooksPath=/dev/null", *args],
                       capture_output=True, text=True, env=ENV, timeout=180)
    need(p.returncode == 0, "GIT_" + args[0] + "_RC_" + str(p.returncode))
    return p.stdout.strip()

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def once(s, old, new):
    need(s.count(old) == 1, "ANCHOR:" + repr(old[:120]))
    return s.replace(old, new, 1)

def board_guard():
    h = Path.home() / ".hermes"
    b = "dev-native-comelit"
    need(not (h / "ESTOP").exists(), "ESTOP")
    pub = json.loads((h / "dev-v2/publication" / b / "state.json").read_text())
    need(pub.get("board") == b and pub.get("state") == "OPEN" and
         pub.get("pending") is None, "PUBLICATION")
    db = h / "kanban-native-auto/kanban/boards" / b / "kanban.db"
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2) as c:
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        need(c.execute("SELECT count(*) FROM tasks WHERE status='running' OR (claim_lock IS NOT NULL AND claim_lock != '')").fetchone()[0] == 0, "ACTIVE_TASK")
        need(c.execute("SELECT count(*) FROM task_runs WHERE ended_at IS NULL").fetchone()[0] == 0, "OPEN_RUNS")
        scheduled = {r[0] for r in c.execute("SELECT id FROM tasks WHERE status='scheduled'")}
        need(scheduled == set("t_00a9c4ce t_1f50ee2f t_3d9b1e31 t_43006967 t_6fddd3b7 t_83171381 t_90b46044 t_cd200316 t_ec7c95fe t_ef238efe t_fe75b5a3".split()), "BOARD_SCHEDULED_DRIFT")
    need(subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "codex"],
                        stdout=subprocess.DEVNULL).returncode == 1, "CODEX_PROCESS_OR_PROBE_FAILURE")

def identity(root, commit, tree):
    need(git(root, "rev-parse", "HEAD") == commit, "HEAD")
    need(git(root, "rev-parse", "HEAD^{tree}") == tree, "TREE")
    need(not git(root, "status", "--porcelain", "--untracked-files=all"), "DIRTY")
    expected = OLD_NATIVE if commit == PARENT else NATIVE[BINARY]
    need(sha(root / BINARY) == expected and sha(root / MEDIA) == MEDIA_SHA, "NATIVE_DRIFT")
    need(git(root, "rev-parse", "HEAD:.dev/hermes-dev.yaml") == POLICY, "POLICY_DRIFT")
    need(not git(root, "remote") and git(root, "rev-parse", "--is-shallow-repository") == "false" and
         not (root / ".git/objects/info/alternates").exists(), "ISOLATION")

def metadata(path):
    return dict(x.split("=", 1) for x in path.read_text().splitlines() if "=" in x)

def provenance(root, info):
    m = metadata(root / info)
    for k, p in {
        "builder_sha256": BUILDER,
        "base_source_sha256": "safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c",
        "r68_transform_sha256": D + "entrance_p116_r68_ringid_probe_transform.py",
        "preview_source_sha256": PREVIEW,
        "transform_sha256": TRANSFORM,
        "harness_source_sha256": HARNESS,
    }.items():
        need(m[k] == sha(root / p), "BUILD_INPUT:" + k)
    need(m["apk_manifest_sha256"] == sha(APK / "MANIFEST.sha256"), "APK_MANIFEST")
    need(m["alpine_image_id"] == "sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b", "BUILD_IMAGE")
    return m


def main():
    need(os.getuid() != 0 and Path.home() == Path("/home/hermes"), "WRONG_OPERATOR")
    board_guard()
    source_run = WORK / "p136-b38.bl3hcwni"
    candidate = source_run / "src"
    commit = "5521a4a340bcf6ed32f802eb58b7750eb4c97fb6"
    tree = "91ab2a9beb0e667b1335822cb89034de04ac42fb"
    NATIVE[BINARY] = "30bb2720374fda22d73ab9aa26347c215301dac19ba272da4d8bedee74191a98"
    need(candidate.resolve() == candidate and candidate.stat().st_uid == os.getuid(), "CANDIDATE_PATH")
    identity(candidate, commit, tree)
    identity(OLD, PARENT, PARENT_TREE)
    need(git(candidate, "rev-parse", commit + "^") == PARENT, "PARENT_DRIFT")
    need(sha(candidate / INFO) == "33b9ec2b16516b5d028ba80b7ce70842adbff0cea18f4ef1946b44fd6619d3ab", "BUILD_INFO")
    m = provenance(candidate, INFO)
    need(m["native_binary_sha256"] == m["build_b_sha256"] == NATIVE[BINARY], "NATIVE_META")
    log = source_run / "native-build.log"
    need(sha(log) == "beb9ad9c2c277eddf218714fbb5a6c54a5f9ef9ef2197a4966dcbd2c848b5937", "BUILD_LOG")
    need("P136_NATIVE_ROTATION=PASS" in log.read_text(errors="replace") and
         "P135_NATIVE_GENERATION_RECOVERY=PASS" in log.read_text(errors="replace"), "HARNESS_EVIDENCE")
    for slot in ("a", "b"):
        need(sha(source_run / "build" / slot / "comelit-v4") == NATIVE[BINARY], "BUILD_BINARY")
        need(sha(source_run / "build" / slot / "comelit-v4.c") == m["generated_source_sha256"], "BUILD_C")
        need(sha(source_run / "build" / slot / "p128-harness") == m["harness_sha256"], "BUILD_HARNESS")
    need(sha(DEPS / "package-lock.json") == "5a64d60262b3bb4ea53e568d1bab77c85dfb3251aed9f8b3c78388e565b21452", "BROWSER_DEPS")
    for image in (IMAGE, BROWSER_IMAGE):
        need(subprocess.check_output(["docker", "--host", "unix:///var/run/docker.sock",
                                      "image", "inspect", "--format", "{{.Id}}", image], text=True).strip() == image, "IMAGE")
    expected = ["MINIAPP", "COMPILEALL", "JS_HOST", "JS_WEBCODECS", "JS_HLS", "JS_CARD", "OFFLINE_SAFETY"]
    rows = [line.split("\t") for line in (source_run / "checks.tsv").read_text().splitlines()]
    need(len(rows) == len(expected) and all(len(r) == 3 for r in rows), "EVIDENCE_SHAPE")
    need([r[0] for r in rows] == expected and [r[1] for r in rows] == ["0"] * 6 + ["1"], "EVIDENCE_RESULTS")
    for name, rc, digest in rows:
        need(re.fullmatch(r"[a-f0-9]{64}", digest) and sha(source_run / (name + ".log")) == digest, "EVIDENCE_HASH:" + name)
    need(rows[-1][2] == "2f546fea165bb50ba6d8e99e084e77e605e5dc820d3615130fa9b441b1f9a779", "FAIL_LOG_HASH")
    fail = (source_run / "OFFLINE_SAFETY.log").read_text(errors="replace")
    need("test_frozen_r65_build_metadata_documents_the_superseded_pair" in fail and
         "AssertionError: 64 != 73" in fail and "FAILED (failures=1, skipped=4)" in fail, "FAIL_REASON")
    # Verify both committed exec modes and actual bytes before any chmod.
    import stat
    for p in (BINARY, MEDIA):
        f = candidate / p
        st = f.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1, "NATIVE_FILE:" + p)
        need(git(candidate, "ls-files", "-s", p).startswith("100755 "), "GIT_MODE:" + p)
        need(sha(f) == NATIVE[p], "NATIVE_BYTES:" + p)
        say("MODE_BEFORE " + p + "=" + oct(stat.S_IMODE(st.st_mode)))
    need(stat.S_IMODE((candidate / MEDIA).stat().st_mode) in (0o700, 0o755), "UNEXPECTED_MEDIA_MODE")
    need(stat.S_IMODE((candidate / BINARY).stat().st_mode) == 0o755, "UNEXPECTED_V4_MODE")
    run = Path(tempfile.mkdtemp(prefix="p136-b38-resume.", dir=WORK))
    say("RESUME_DIR=" + str(run))
    # Preserve the failed run intact. Carry forward only the six successful logs.
    records = [(name, 0, digest) for name, rc, digest in rows[:6]]
    for name, rc, digest in records:
        shutil.copyfile(source_run / (name + ".log"), run / (name + ".log"))
        need(sha(run / (name + ".log")) == digest, "COPIED_EVIDENCE")
    (run / "checks.tsv").write_text("".join(f"{n}\t{r}\t{h}\n" for n,r,h in records))
    (run / "resume-provenance.json").write_text(json.dumps({
        "candidate": commit, "tree": tree, "source_run": str(source_run),
        "original_checks_sha256": sha(source_run / "checks.tsv"),
        "original_failed_log_sha256": rows[-1][2], "native_sha256": NATIVE[BINARY],
        "media_sha256": NATIVE[MEDIA], "image": IMAGE, "browser_image": BROWSER_IMAGE,
        "carried_forward_checks": expected[:6], "correction": "checkout file mode only; 0755"
    }, indent=2) + "\n")
    board_guard()
    (candidate / MEDIA).chmod(0o755)
    need(stat.S_IMODE((candidate / MEDIA).stat().st_mode) == 0o755, "MEDIA_MODE")
    identity(candidate, commit, tree)
    say("CANDIDATE=" + commit)
    say("TREE=" + tree)
    say("CHECKOUT_MODE_CORRECTED=PASS")
    say("PRODUCTION_BYTES_CHANGED=NO")
    say("NATIVE_REBUILT=NO")
    say("PREVIOUS_SUCCESSFUL_CHECKS=6/6_HASH_BOUND_PASS")
    checks = [
        ("MINIAPP", "python3.12 -m pytest -q -p no:cacheprovider tests/miniapp", 360),
        ("COMPILEALL", "python3.12 -m compileall -q custom_components/comelit/miniapp tests/miniapp", 120),
        ("JS_HOST", "node --check custom_components/comelit/frontend/miniapp/host.js", 60),
        ("JS_WEBCODECS", "node --check custom_components/comelit/frontend/miniapp/webcodecs.js", 60),
        ("JS_HLS", "node --check custom_components/comelit/frontend/miniapp/vendor/hls.min.js", 60),
        ("JS_CARD", "node --check custom_components/comelit/frontend/comelit-card.js", 60),
        ("OFFLINE_SAFETY", "sh safety-poc/scripts/dev_v2_offline_safety.sh", 960),
        ("BROWSER_VIEWER", "node tests/miniapp/viewer.browser.cjs", 300),
        ("BROWSER_WEBCODECS", "node tests/miniapp/webcodecs.browser.cjs", 300),
    ]
    # Successful checks are from the same commit, tree, image and user.
    def docker(*args):
        return ["docker", "--host", "unix:///var/run/docker.sock", *args]
    for name, command, seconds in checks[6:]:
        board_guard()
        browser = name.startswith("BROWSER_")
        image = BROWSER_IMAGE if browser else IMAGE
        cidfile = run / (name + ".cid")
        log = run / (name + ".log")
        extra = ["-v", str(DEPS) + ":/deps:ro", "-e", "NODE_PATH=/deps/node_modules",
                 "-e", "PLAYWRIGHT_BROWSERS_PATH=/ms-playwright"] if browser else []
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
                      'mkdir -p "$HOME" "$XDG_CONFIG_HOME"; ' + command)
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
        records.append((name, rc, sha(log)))
        (run / "checks.tsv").write_text("".join(f"{n}\t{r}\t{h}\n" for n,r,h in records))
        say(f"{name}_RC={rc}")
        # Keep the console compact. Detailed logs remain local.
        lines = log.read_text(errors="replace").splitlines()
        for line in lines:
            if re.search(r"(^Ran \d+ tests|^OK$|^FAILED |^ERROR |^=+ .* (?:passed|failed)|^P136_RING_EXPLICIT_REOPEN_BROWSER=PASS|mock canary: PASS)", line):
                say(line[:250])
        identity(candidate, commit, tree)
        if rc:
            for line in [line for line in lines if line.startswith(("E ", "> ", "AssertionError", "Error:", "TimeoutError:"))][-12:]:
                say(line[:350])
            say("FAILED_LOG=" + str(log))
            say("FAILED_LOG_SHA256=" + sha(log))
            need(False, "LOCAL_CHECK_FAILED:" + name)
    identity(OLD, PARENT, PARENT_TREE)
    say("BASE_OWNED_CHECKS=7/7_PASS")
    say("BROWSER_CHECKS=2/2_PASS")
    say("CHECKS_TSV_SHA256=" + sha(run / "checks.tsv"))
    say("P136_B38_OFFLINE=PASS_REVIEW_PENDING")
    say("FULL_P136_ACCEPTANCE=NOT_COMPLETE")
    say("OFFICIAL_VERIFY=NOT_RUN")
    say("INDEPENDENT_REVIEW=NOT_RUN")
    say("HA_CHANGED=NO")
    say("PUSH=NO")

if __name__ == "__main__":
    main()
