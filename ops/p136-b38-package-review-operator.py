#!/usr/bin/env python3
"""Prepare exact b38 local install archive and review evidence; no tests or HA changes."""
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
    import stat
    import zipfile
    need(os.getuid() != 0 and Path.home() == Path("/home/hermes"), "WRONG_OPERATOR")
    board_guard()
    source_run = WORK / "p136-b38.bl3hcwni"
    evidence = WORK / "p136-b38-resume.9c7nziot"
    candidate = source_run / "src"
    commit = "5521a4a340bcf6ed32f802eb58b7750eb4c97fb6"
    tree = "91ab2a9beb0e667b1335822cb89034de04ac42fb"
    NATIVE[BINARY] = "30bb2720374fda22d73ab9aa26347c215301dac19ba272da4d8bedee74191a98"
    need(candidate.resolve() == candidate and candidate.stat().st_uid == os.getuid(), "CANDIDATE_PATH")
    identity(candidate, commit, tree)
    identity(OLD, PARENT, PARENT_TREE)
    need(git(candidate, "rev-parse", commit + "^") == PARENT, "PARENT_DRIFT")
    git(candidate, "merge-base", "--is-ancestor", BASE, commit)
    git(candidate, "diff", "--check", BASE, commit)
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
    expected = ["MINIAPP", "COMPILEALL", "JS_HOST", "JS_WEBCODECS", "JS_HLS", "JS_CARD",
                "OFFLINE_SAFETY", "BROWSER_VIEWER", "BROWSER_WEBCODECS"]
    table = evidence / "checks.tsv"
    need(sha(table) == "0617f84737155f6ae28f549293b3cfef31052b68a8aa944819ece57ffdf441b0", "CHECKS_TSV")
    rows = [line.split("\t") for line in table.read_text().splitlines()]
    need(len(rows) == 9 and all(len(r) == 3 for r in rows), "EVIDENCE_SHAPE")
    need([r[0] for r in rows] == expected and all(r[1] == "0" for r in rows), "EVIDENCE_RESULTS")
    for name, rc, digest in rows:
        need(re.fullmatch(r"[a-f0-9]{64}", digest) and sha(evidence / (name + ".log")) == digest, "EVIDENCE_HASH:" + name)
    prior = json.loads((evidence / "resume-provenance.json").read_text())
    need(prior["candidate"] == commit and prior["tree"] == tree and prior["source_run"] == str(source_run), "RESUME_BINDING")
    need(prior["image"] == IMAGE and prior["browser_image"] == BROWSER_IMAGE, "RESUME_IMAGES")
    need(prior["original_checks_sha256"] == sha(source_run / "checks.tsv"), "ORIGINAL_CHECKS")
    need(prior["original_failed_log_sha256"] == sha(source_run / "OFFLINE_SAFETY.log") ==
         "2f546fea165bb50ba6d8e99e084e77e605e5dc820d3615130fa9b441b1f9a779", "ORIGINAL_FAILURE")
    original_rows = [line.split("\t") for line in (source_run / "checks.tsv").read_text().splitlines()]
    need(original_rows[:6] == rows[:6], "CARRIED_FORWARD_BINDING")
    for p in (BINARY, MEDIA):
        f = candidate / p
        st = f.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1, "NATIVE_FILE:" + p)
        need(git(candidate, "ls-files", "-s", p).startswith("100755 "), "GIT_MODE:" + p)
        need(sha(f) == NATIVE[p] and stat.S_IMODE(st.st_mode) == 0o755, "NATIVE_BYTES_MODE:" + p)
    root = candidate / C
    version = json.loads((candidate / MANIFEST).read_text())["version"]
    need(version == "1.7.32b38", "VERSION")
    source = (root / "media_transport.py").read_text()
    pin = re.search(r'MEDIA_NATIVE_BINARY_SHA256\s*=\s*\(\s*"([0-9a-f]{64})"', source)
    need(pin is not None and pin.group(1) == NATIVE[MEDIA], "MEDIA_SOURCE_PIN")
    need(NATIVE[BINARY] in (candidate / WORKFLOW).read_text(), "WORKFLOW_PIN")
    included = sorted((p for p in root.rglob("*") if p.is_file() and
                       "__pycache__" not in p.parts and p.suffix != ".pyc" and not p.name.startswith(".")),
                      key=lambda p:p.relative_to(root).as_posix())
    tracked = set(git(candidate, "ls-files", "--", C).splitlines())
    need(len(included) >= 70 and all(not p.is_symlink() and p.is_relative_to(root) for p in included), "PACKAGE_INPUTS")
    need(set(p.relative_to(candidate).as_posix() for p in included) == tracked, "PACKAGE_TRACKED_SET")
    say("CANDIDATE=" + commit)
    say("TREE=" + tree)
    say("EVIDENCE_READBACK=9/9_HASH_BOUND_PASS")
    run = Path(tempfile.mkdtemp(prefix="p136-b38-package.", dir=WORK))
    say("PACKAGE_DIR=" + str(run))
    archive_path = run / ("comelit-" + version + "-HA-install.zip")
    # Same deterministic ZIP entry layout as the repository packaging job.
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in included:
            name = p.relative_to(candidate).as_posix()
            info = zipfile.ZipInfo(name, date_time=(2026, 11, 3, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100755 if name in NATIVE else 0o100644) << 16
            z.writestr(info, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(archive_path) as z:
        need(z.testzip() is None and len(z.namelist()) == len(included) and set(z.namelist()) == tracked, "ZIP_CRC_SET")
        for p in included:
            name = p.relative_to(candidate).as_posix()
            need(z.read(name) == p.read_bytes(), "ZIP_BYTES:" + name)
            need(z.getinfo(name).external_attr >> 16 == (0o100755 if name in NATIVE else 0o100644), "ZIP_MODE:" + name)
    digest = sha(archive_path)
    (run / "SHA256SUMS.txt").write_text(digest + "  " + archive_path.name + "\n")
    # Whole-candidate textual delta for review, kept local. Binary changes are
    # represented by full-index Git diff and the separate build hashes.
    review = run / "review"
    review.mkdir(mode=0o700)
    for name, args in (
        ("base-to-candidate.diff", ("diff", "--no-ext-diff", "--no-textconv", "--full-index", BASE, commit)),
        ("b37-to-b38.diff", ("diff", "--no-ext-diff", "--no-textconv", "--full-index", PARENT, commit)),
        ("changed-files.tsv", ("diff", "--numstat", BASE, commit)),
    ):
        with (review / name).open("wb") as stream:
            p = subprocess.run(["git", "-C", str(candidate), *args], stdout=stream, stderr=subprocess.PIPE, timeout=180, env=ENV)
        need(p.returncode == 0, "REVIEW_DIFF:" + name)
    shutil.copyfile(candidate / INFO, review / "P136_BUILD_INFO.txt")
    shutil.copyfile(table, review / "checks.tsv")
    record = {
        "base": BASE, "parent": PARENT, "candidate": commit, "tree": tree, "source": str(candidate),
        "version": version, "native_sha256": NATIVE[BINARY], "media_sha256": NATIVE[MEDIA],
        "build_info_sha256": sha(candidate / INFO), "native_build_log": str(log),
        "native_build_log_sha256": sha(log), "evidence_dir": str(evidence), "checks_tsv_sha256": sha(table),
        "archive": str(archive_path), "archive_sha256": digest, "archive_files": len(included),
        "base_to_candidate_diff_sha256": sha(review / "base-to-candidate.diff"),
        "b37_to_b38_diff_sha256": sha(review / "b37-to-b38.diff"),
        "status": "OPERATOR_OFFLINE_PASS_REVIEW_PENDING", "official_verify": "NOT_RUN",
        "independent_review": "NOT_RUN", "physical_b38": "NOT_RUN", "published": False
    }
    (review / "identity.json").write_text(json.dumps(record, indent=2) + "\n")
    identity(candidate, commit, tree)
    board_guard()
    say("PACKAGE=" + str(archive_path))
    say("PACKAGE_BYTES=" + str(archive_path.stat().st_size))
    say("PACKAGE_FILES=" + str(len(included)))
    say("PACKAGE_SHA256=" + digest)
    say("PACKAGE_IDENTITY=PASS")
    say("REVIEW_DIR=" + str(review))
    say("BASE_DIFF_SHA256=" + record["base_to_candidate_diff_sha256"])
    say("BASE_CHANGED_FILES=" + str(len((review / "changed-files.tsv").read_text().splitlines())))
    say("PARENT_DIFF_SHA256=" + record["b37_to_b38_diff_sha256"])
    say("=== B37_TO_B38_DIFF_STAT ===")
    say(git(candidate, "diff", "--stat", PARENT, commit))
    say("CANDIDATE_TESTS_RERUN=NO")
    say("NATIVE_REBUILT=NO")
    say("INDEPENDENT_REVIEW=NOT_RUN")
    say("HA_CHANGED=NO")
    say("PUSH=NO")

if __name__ == "__main__":
    main()
