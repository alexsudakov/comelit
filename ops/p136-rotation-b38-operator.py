#!/usr/bin/env python3
"""P136 b38: bounded native listener rotation. Local operator only; no live IO."""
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

ROTATION = r'''
/* The original 3300 s cycle is a local scheduling boundary, not a call
 * terminal. Drain already admitted work on the existing tick, for a
 * single bounded interval. A deadline must never certify remote release. */
#define P136_ROTATION_GRACE_SECONDS 660
static gint64 p136_rotation_deadline;

static gboolean
p136_rotation_busy(void)
{
    /* A call without video is still a call. A missing/mismatched receive
     * tracker for an adopted generation is conservatively nonterminal. */
    gboolean call_unreleased = g_r35_session.call_generation &&
        (p134_current.generation != g_r35_session.call_generation ||
         !p134_current.release_seen);
    return call_unreleased || r35_call_ready(&g_r35_session) ||
        p128_reserved || p128_attached_generation ||
        preview.stage != PREVIEW_IDLE || p12_tx_pending ||
        g_r54_tx_state != R54_TX_STATE_IDLE ||
        p134_current.pending_count || p134_current.empty_pending ||
        v4_door_stage != V4_DOOR_IDLE || v4_door_signal_pending;
}

/* Return TRUE if the historical idle-timeout branch must not run. */
static gboolean
p136_rotation_wait(void)
{
    if (!p136_rotation_busy()) {
        if (p136_rotation_deadline)
            printf("P136_LISTENER_ROTATION=DRAINED\n");
        p136_rotation_deadline = 0;
        return FALSE;
    }
    gint64 now = g_get_monotonic_time();
    if (!p136_rotation_deadline) {
        p136_rotation_deadline = now +
            (gint64)P136_ROTATION_GRACE_SECONDS * G_USEC_PER_SEC;
        printf("P136_LISTENER_ROTATION=DEFERRED\n");
        fflush(stdout);
    } else if (now >= p136_rotation_deadline) {
        /* Leave ownership/marker untouched. This is abnormal transport
         * loss, not a successful STOP, CLOSE or attributed call release. */
        p136_rotation_deadline = 0;
        printf("P136_LISTENER_ROTATION=BOUND_EXPIRED\n");
        fflush(stdout);
        failed = TRUE;
        if (loop)
            g_main_loop_quit(loop);
    }
    return TRUE;
}

static gboolean
p136_rotation_poll(void)
{
    if (!p136_rotation_deadline ||
        (g_get_monotonic_time() < p136_rotation_deadline && p136_rotation_busy()))
        return FALSE;
    (void)absolute_timeout_cb(NULL);
    return TRUE;
}

'''

ROTATION_TEST = r'''
static void
p136_check_rotation(void)
{
    /* Idle cycle retains historical normal completion. */
    assert(!p136_rotation_busy());
    assert(absolute_timeout_cb(NULL) == G_SOURCE_REMOVE);
    assert(!failed && !p136_rotation_deadline);

    /* A live preview drains via real existing protocol harness steps. */
    guint16 channel = open_preview("open 1\n");
    assert(p136_rotation_busy() && p128_reserved);
    assert(absolute_timeout_cb(NULL) == G_SOURCE_REMOVE);
    gint64 deadline = p136_rotation_deadline;
    assert(deadline == time_us + (gint64)P136_ROTATION_GRACE_SECONDS * G_USEC_PER_SEC);
    assert(!p136_rotation_poll() && p136_rotation_deadline == deadline);
    command("stop 1\n");
    check_preview_close(channel);
    tick();
    assert(preview.release_sent && p136_rotation_deadline == deadline);
    peer_ctp(0, preview.ack, preview.release_ack, NULL, 0);
    tick();
    rtpc_response(4, channel);
    assert(preview.stage == PREVIEW_IDLE && !p128_reserved);
    assert(p136_rotation_poll() && !failed && !p136_rotation_deadline);

    /* CALL_INIT with no attached media must still defer. A foreign FIN
     * must not release this call. A local ACK blocked in the single writer
     * must finish before the listener is allowed to rotate. */
    const guint8 release[2] = {0, 0x0e};
    incoming_ring(0x4300, 0);
    assert(g_r35_session.call_generation == 1 && !p128_attached_generation);
    assert(p136_rotation_busy());
    assert(absolute_timeout_cb(NULL) == G_SOURCE_REMOVE);
    deadline = p136_rotation_deadline;
    peer_message(0x4301, R37_CTP_FLAG_FIN,
        (guint8)g_r35_session.call_ack, 0, release, sizeof(release));
    assert(!p136_rotation_poll() && p136_rotation_deadline == deadline);
    block_write = TRUE;
    peer_message(0x4300, R37_CTP_FLAG_FIN,
        (guint8)g_r35_session.call_ack, (guint8)g_r35_session.call_sequence,
        release, sizeof(release));
    assert(p134_current.release_seen && p12_tx_pending);
    assert(!p136_rotation_poll() && p136_rotation_deadline == deadline);
    block_write = FALSE;
    assert(p12_flush_tx());
    assert(p136_rotation_poll() && !failed && !p136_rotation_deadline);

    /* A call with attached media at the absolute rotation bound is an
     * abnormal exit. Do not send a retry, clear the marker, or claim release. */
    incoming_ring(0x4302, 0);
    incoming_capabilities(0x4302);
    assert(p128_attached_generation == 2 && p128_reserved);
    assert(absolute_timeout_cb(NULL) == G_SOURCE_REMOVE);
    deadline = p136_rotation_deadline;
    guint before = sends;
    time_us = deadline - 1;
    assert(!p136_rotation_poll() && p136_rotation_deadline == deadline);
    assert(!failed && p128_reserved && sends == before);
    time_us = deadline;
    p128_tick();
    assert(failed && !p136_rotation_deadline);
    assert(p128_attached_generation == 2 && p128_reserved &&
        access(p128_marker, F_OK) == 0 && !p134_current.release_seen);
    assert(sends == before);
    printf("P136_NATIVE_ROTATION=PASS\n");
}

'''

def edits(root):
    changes = {}
    s = (root / PREVIEW).read_text()
    s = once(s, "static void\np128_tick(void)\n{\n    p128_read_commands();",
             ROTATION + "static void\np128_tick(void)\n{\n    if (p136_rotation_poll())\n        return;\n    p128_read_commands();")
    s = once(s, "    p134_drive_ack();\n    p128_drive_attached_stop();\n    preview_drive();\n}",
             "    p134_drive_ack();\n    p128_drive_attached_stop();\n    preview_drive();\n    (void)p136_rotation_poll();\n}")
    changes[PREVIEW] = s

    # Final P128 transform only; keep the R68 and base source pins unchanged.
    s = (root / TRANSFORM).read_text()
    s = once(s, "    return source\n\n\nif __name__",
        r'''    source = replace(source,
        "static gboolean\nabsolute_timeout_cb(gpointer data)",
        "static gboolean p136_rotation_wait(void);\n\nstatic gboolean\nabsolute_timeout_cb(gpointer data)")
    source = replace(source,
        """    if (v4_listener_ready) {

        printf(
            "V4_LISTENER_TIMEOUT=true\\n"
        );""",
        """    if (v4_listener_ready) {
        if (p136_rotation_wait())
            return G_SOURCE_REMOVE;

        printf(
            "V4_LISTENER_TIMEOUT=true\\n"
        );""")
    return source


if __name__''')
    changes[TRANSFORM] = s

    s = (root / HARNESS).read_text()
    s = once(s, "int\nmain(int argc, char **argv)\n", ROTATION_TEST + "int\nmain(int argc, char **argv)\n")
    s = once(s, 'strcmp(argv[1], "normal-close") == 0)));',
             'strcmp(argv[1], "normal-close") == 0 || strcmp(argv[1], "rotation") == 0)));')
    s = once(s, '    if (argc == 2 && strcmp(argv[1], "normal-close") == 0) {',
             '    if (argc == 2 && strcmp(argv[1], "rotation") == 0) {\n        p136_check_rotation();\n        return 0;\n    }\n\n    if (argc == 2 && strcmp(argv[1], "normal-close") == 0) {')
    changes[HARNESS] = s

    s = (root / BUILDER).read_text()
    s = once(s, "            /build/p128-harness normal-close\n",
             "            /build/p128-harness normal-close\n            mkdir ../rotation\n            cd ../rotation\n            /build/p128-harness rotation\n")
    changes[BUILDER] = s

    s = (root / RUNTIME).read_text()
    s = once(s, '            if line == "V4_RING_LISTENER_READY=true":\n',
        '''            if line in {
                "P136_LISTENER_ROTATION=DEFERRED",
                "P136_LISTENER_ROTATION=DRAINED",
            }:
                _LOGGER.info("Comelit native listener: %s", line)
                continue
            if line == "P136_LISTENER_ROTATION=BOUND_EXPIRED":
                _LOGGER.warning("Comelit native listener: %s", line)
                continue

            if line == "V4_RING_LISTENER_READY=true":
''')
    changes[RUNTIME] = s

    s = (root / PROV_TEST).read_text()
    s = once(s, 'P135_BUILD_INFO = MEDIA_V1 / "P135_BUILD_INFO.txt"\n',
             'P135_BUILD_INFO = MEDIA_V1 / "P135_BUILD_INFO.txt"\nP136_BUILD_INFO = MEDIA_V1 / "P136_BUILD_INFO.txt"\n')
    s = once(s, "            P135_BUILD_INFO\n            if P135_BUILD_INFO.is_file()\n",
             "            P136_BUILD_INFO\n            if P136_BUILD_INFO.is_file()\n            else P135_BUILD_INFO\n            if P135_BUILD_INFO.is_file()\n")
    changes[PROV_TEST] = s

    s = (root / MANIFEST).read_text()
    changes[MANIFEST] = once(s, '"version": "1.7.32b37"', '"version": "1.7.32b38"')
    s = (root / SPEC).read_text()
    changes[SPEC] = once(s, "## Media\n", """- P136 listener rotation: 3300 s остаётся плановой локальной границей. При активном call, media owner, незавершённых scoped ACK или Door write ротация откладывается до безопасного завершения на существующем native tick, максимум на 660 s от первого достижения границы. Истечение отсрочки — abnormal transport failure, не remote release. Не очищать reservation и не синтезировать call idle; 600 s media cap и 60 s warm lease не продлеваются. 660 s — локальный operational bound, не доказанное ограничение протокола.

## Media
""")
    s = (root / ACCEPT).read_text()
    changes[ACCEPT] = once(s, "## Проверки\n", """## P136 rotation regression
Idle rotation, active preview with real teardown, call without media, foreign release, queued ACK and bounded abnormal expiry with active attached reservation. Verify native harness on generated source, preserve existing protocol tests and 600/60 s media limits. Physical behavior across the extended registration interval remains a separate evidence item.

## Проверки
""")
    for p,s in changes.items():
        if p.endswith(".py"):
            compile(s, p, "exec")
    return changes

def main():
    need(os.getuid() != 0 and Path.home() == Path("/home/hermes"), "WRONG_OPERATOR")
    board_guard()
    need(OLD.is_dir() and OLD.resolve() == OLD and OLD.stat().st_uid == os.getuid(), "PARENT_PATH")
    need(WORK.resolve() == WORK and WORK.stat().st_uid == os.getuid(), "WORK_ROOT")
    identity(OLD, PARENT, PARENT_TREE)
    git(OLD, "merge-base", "--is-ancestor", BASE, PARENT)
    need(sha(OLD / OLD_INFO) == "172a4daeb2f41dc7016d105c66bc52be0f39b8dd96763261ef6649e8c4f03e60", "OLD_BUILD_INFO")
    m = provenance(OLD, OLD_INFO)
    need(m["generated_source_sha256"] == sha(OLD_BUILD / "a/comelit-v4.c") ==
         "03166660e489795abfa8e1e26341847978db32a09814a375d16f054b166604e2", "OLD_GENERATED")
    need(m["native_binary_sha256"] == m["build_b_sha256"] == OLD_NATIVE, "OLD_NATIVE_META")
    need(not (OLD / INFO).exists(), "NEW_INFO_EXISTS")
    need(DEPS.is_dir() and sha(DEPS / "package-lock.json") == "5a64d60262b3bb4ea53e568d1bab77c85dfb3251aed9f8b3c78388e565b21452", "BROWSER_DEPS")
    pins = set(git(OLD, "grep", "-l", "-F", OLD_NATIVE, "--", "tests", "safety-poc/tests", ".github/workflows").splitlines())
    need(pins == {PIN_TEST, WORKFLOW}, "BINARY_PIN_SCOPE:" + ",".join(sorted(pins)))
    # All source anchors checked before creating or modifying a checkout.
    changes = edits(OLD)
    run = Path(tempfile.mkdtemp(prefix="p136-b38.", dir=WORK))
    candidate = run / "src"
    say("QUALIFICATION_DIR=" + str(run))
    subprocess.run(["git", "clone", "--no-hardlinks", "--no-checkout", "--", str(OLD), str(candidate)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
    git(candidate, "checkout", "--detach", PARENT)
    git(candidate, "remote", "remove", "origin")
    identity(candidate, PARENT, PARENT_TREE)
    board_guard()
    for path,s in changes.items():
        (candidate / path).write_text(s, encoding="utf-8")
    git(candidate, "diff", "--check")
    need(set(git(candidate, "diff", "--name-only").splitlines()) == set(changes), "SOURCE_SCOPE")
    say("P136_ROTATION_SOURCE_EDIT=PASS")
    # Use the project recipe, existing pinned APK closure and isolated build.
    build = run / "build"
    env = dict(os.environ, APK_CLOSURE=str(APK), APK_SHA256SUMS=str(APK / "MANIFEST.sha256"),
               RUN_ROOT=str(build))
    log = run / "native-build.log"
    with log.open("wb") as stream:
        rc = subprocess.run(["timeout", "--kill-after=30s", "1200s", "bash",
                             str(candidate / BUILDER), "--verify-harness"],
                            cwd=candidate, env=env, stdout=stream, stderr=subprocess.STDOUT).returncode
    say("NATIVE_BUILD_RC=" + str(rc))
    say("NATIVE_BUILD_LOG_SHA256=" + sha(log))
    if rc:
        for line in log.read_text(errors="replace").splitlines()[-32:]:
            say(line[:300])
        need(False, "NATIVE_BUILD_OR_HARNESS")
    build_meta = build / "P128_BUILD_INFO.txt"
    binary = build / "a/comelit-v4"
    native_sha = sha(binary)
    need(native_sha != OLD_NATIVE and sha(build / "b/comelit-v4") == native_sha, "NATIVE_A_B")
    need("P136_NATIVE_ROTATION=PASS" in log.read_text(errors="replace") and
         "P135_NATIVE_GENERATION_RECOVERY=PASS" in log.read_text(errors="replace"), "HARNESS_EVIDENCE")
    need(b"P136_LISTENER_ROTATION=BOUND_EXPIRED" in binary.read_bytes(), "NATIVE_ROTATION_MARKER")
    board_guard()
    need(sha(candidate / BINARY) == OLD_NATIVE and sha(candidate / MEDIA) == MEDIA_SHA, "PACKAGING_PREIMAGE")
    for p in (PIN_TEST, WORKFLOW):
        s = once((candidate / p).read_text(), OLD_NATIVE, native_sha)
        if p == PIN_TEST:
            s = once(s, "# P135 promotes only the reproducibly built listener.", "# P136 promotes only the reproducibly built listener.")
            compile(s, p, "exec")
        (candidate / p).write_text(s, encoding="utf-8")
    shutil.copyfile(binary, candidate / BINARY)
    (candidate / BINARY).chmod(0o755)
    shutil.copyfile(build_meta, candidate / INFO)
    (candidate / INFO).chmod(0o644)
    NATIVE[BINARY] = native_sha
    m = provenance(candidate, INFO)
    need(m["native_binary_sha256"] == m["build_b_sha256"] == sha(candidate / BINARY) == native_sha, "PACKAGED_NATIVE")
    for slot in ("a", "b"):
        need(sha(build / slot / "comelit-v4.c") == m["generated_source_sha256"] and
             sha(build / slot / "p128-harness") == m["harness_sha256"], "BUILD_OUTPUT")
    say("P136_NATIVE_A_B_HARNESS=PASS")
    say("NATIVE_SHA256=" + native_sha)
    say("BUILD_INFO_SHA256=" + sha(candidate / INFO))
    paths = sorted(set(changes) | {PIN_TEST, WORKFLOW, BINARY, INFO})
    git(candidate, "add", "--", *paths)
    need(set(git(candidate, "diff", "--cached", "--name-only").splitlines()) == set(paths), "CANDIDATE_SCOPE")
    need(not git(candidate, "diff", "--name-only") and not git(candidate, "ls-files", "--others", "--exclude-standard"), "UNSTAGED")
    git(candidate, "diff", "--cached", "--check")
    tree = git(candidate, "write-tree")
    commit = git(candidate, "commit-tree", tree, "-p", PARENT, "-m",
                 "P136 b38: bounded listener rotation after scoped call and media drain")
    git(candidate, "checkout", "--detach", commit)
    identity(candidate, commit, tree)
    need(git(candidate, "rev-parse", commit + "^") == PARENT, "PARENT_DRIFT")
    git(candidate, "diff", "--check", BASE, commit)
    say("BASE=" + BASE)
    say("PARENT=" + PARENT)
    say("CANDIDATE=" + commit)
    say("TREE=" + tree)
    say("NATIVE_REBUILT=YES")
    say("MEDIA_HELPER_CHANGED=NO")
    say("NATIVE_ROTATION_GRACE_SECONDS=660")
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
    records = []
    def docker(*args):
        return ["docker", "--host", "unix:///var/run/docker.sock", *args]
    for name, command, seconds in checks:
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
