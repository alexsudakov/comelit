#!/usr/bin/env python3
"""P135 local-only source edit and pinned native build; no HA or publication."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

os.umask(0o022)
os.environ.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1")
WORK = Path("/var/tmp/comelit-p135-local-20261210")
SRC = WORK / "src"
FROZEN = Path("/var/tmp/p134-qualification.mo8R2v/src")
B35 = "bd3acfe7dc245b4deab23010e3a6692bfb92fcad"
TREE = "6a8c2b98e53181632f30a6d24c8b65f1b0f57172"
OLD_NATIVE = "a855f84841507795d2dcd90106ac169ac42db83122b4a7d98c9e1d823172703a"
RUNTIME = "custom_components/comelit/runtime.py"
WATCHDOG_TEST = "safety-poc/tests/test_call_state_sensor.py"
MEDIA = "safety-poc/research/media/v1"
PREVIEW = MEDIA + "/entrance_p128_preview.c"
TRANSFORM = MEDIA + "/entrance_p128_unified_transport_transform.py"
HARNESS = "safety-poc/tests/native/p128_unified_transport_harness.c"
BINARY = "custom_components/comelit/native/comelit-v4"
WORKFLOW = ".github/workflows/comelit-candidate-package.yml"
MANIFEST = "custom_components/comelit/manifest.json"

def need(ok, reason):
    if not ok:
        raise SystemExit("P135_BLOCKED=" + reason)

def git(*args, cwd=SRC):
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()

def sha256(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def once(s, old, new):
    need(s.count(old) == 1, "ANCHOR_MISMATCH:" + repr(old[:120]))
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
    rc = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "codex"], stdout=subprocess.DEVNULL).returncode
    need(rc == 1, "CODEX_PROCESS_OR_PROBE_FAILURE")

need(os.getuid() != 0 and Path.home() == Path("/home/hermes"), "WRONG_OPERATOR")
board_guard()
for d in (WORK, SRC, FROZEN):
    need(d.is_dir() and d.resolve() == d and d.stat().st_uid == os.getuid(), "CHECKOUT_PATH")
for d in (SRC, FROZEN):
    need(git("rev-parse", "HEAD", cwd=d) == B35, "HEAD")
    need(git("rev-parse", "HEAD^{tree}", cwd=d) == TREE, "TREE")
need(not git("status", "--porcelain", "--untracked-files=all", cwd=FROZEN), "FROZEN_DIRTY")
need(git("branch", "--show-current") == "p135-b36-local", "BRANCH")
need(git("rev-parse", "--show-toplevel") == str(SRC), "CHECKOUT_ROOT")
need(git("rev-parse", "--is-shallow-repository") == "false" and not git("remote"), "CHECKOUT_ISOLATION")
need(not (SRC / ".git/objects/info/alternates").exists(), "ALTERNATES")
expected_status = {"M " + RUNTIME, " M " + RUNTIME, "M " + WATCHDOG_TEST, " M " + WATCHDOG_TEST}
status = subprocess.check_output(["git", "-C", str(SRC), "status", "--porcelain", "--untracked-files=all"], text=True).splitlines()
need(set(status) == {" M " + RUNTIME, " M " + WATCHDOG_TEST}, "P135_DELTA_DRIFT")
for file, blob in [(RUNTIME, "71642709511ce591d24b1574ac5d8e65cf255f0b"),
                   (WATCHDOG_TEST, "764bd752958ad830dd969be6e9614ac0e7f4e58e"),
                   (PREVIEW, "dfddc23ede1d9c6e0f6a79f2955f20c7ab6d1489"),
                   (TRANSFORM, "5630f4c0d9c96852ff935182487d443d6ac09bb0"),
                   (WORKFLOW, "2373c36ca69987fc3c1d861f13e95c6217d4e35d"),
                   (MANIFEST, "d96c45d86f1b108f1b68d5003a846b3eb622902e")]:
    need(git("hash-object", file) == blob, "BLOB:" + file)
need(git("hash-object", HARNESS) == git("rev-parse", "HEAD:" + HARNESS), "HARNESS_DRIFT")
need(sha256(SRC / BINARY) == OLD_NATIVE, "BINARY_DRIFT")
git("diff", "--check")
print("P135_CHANGE_GUARD=PASS", flush=True)

guard = r'''
/* One local native transport owns the guard until process exit. The guard
 * file is never removed: replacing it would split the flock domain. */
static int p135_guard_fd = -1;
static gboolean p135_start_known, p135_start_present, p135_ready_seen;
static gboolean p135_admission_ready;
static struct stat p135_start_marker, p135_owned_marker;

static gboolean
p135_empty_marker(const struct stat *st)
{
    return S_ISREG(st->st_mode) && st->st_uid == geteuid() &&
        st->st_nlink == 1 && st->st_size == 0;
}

static gboolean
p135_same_marker(const struct stat *a, const struct stat *b)
{
    return p135_empty_marker(a) && p135_empty_marker(b) &&
        a->st_dev == b->st_dev && a->st_ino == b->st_ino &&
        a->st_ctim.tv_sec == b->st_ctim.tv_sec &&
        a->st_ctim.tv_nsec == b->st_ctim.tv_nsec &&
        a->st_mtim.tv_sec == b->st_mtim.tv_sec &&
        a->st_mtim.tv_nsec == b->st_mtim.tv_nsec;
}

/* b35 and earlier do not hold the guard. On this single-owner HA runtime,
 * reject a surviving managed helper before migrating an empty legacy marker.
 * Names are the installed executable basenames, not call identities. */
static gboolean
p135_no_other_helper(void)
{
    DIR *dir = opendir("/proc");
    if (!dir)
        return FALSE;
    char self[32];
    snprintf(self, sizeof(self), "%ld", (long)getpid());
    gboolean ok = TRUE;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry) {
            ok = errno == 0;
            break;
        }
        const char *name = entry->d_name;
        if (!*name || strspn(name, "0123456789") != strlen(name) ||
            !strcmp(name, self))
            continue;
        char path[64], buf[4096];
        if (snprintf(path, sizeof(path), "/proc/%s/stat", name) >= (int)sizeof(path)) {
            ok = FALSE;
            break;
        }
        int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd < 0) {
            if (errno == ENOENT || errno == ESRCH)
                continue;
            ok = FALSE;
            break;
        }
        ssize_t n;
        do { n = read(fd, buf, sizeof(buf) - 1); } while (n < 0 && errno == EINTR);
        int err = errno;
        close(fd);
        if (n < 0 && (err == ENOENT || err == ESRCH))
            continue;
        if (n <= 0) {
            ok = FALSE;
            break;
        }
        buf[n] = 0;
        char *left = strchr(buf, '('), *right = strrchr(buf, ')');
        if (!left || !right || right <= left || right[1] != ' ' || !right[2]) {
            ok = FALSE;
            break;
        }
        char state = right[2];
        *right = 0;
        if (state != 'Z' && state != 'X' &&
            (!strcmp(left + 1, "comelit-v4") || !strcmp(left + 1, "comelit-media"))) {
            ok = FALSE;
            break;
        }
    }
    closedir(dir);
    return ok;
}

static gboolean
p135_startup_guard(void)
{
    const char *path = getenv("COMELIT_MEDIA_RESERVATION");
    if (!path || !*path)
        return TRUE; /* Legacy listener-only diagnostics: no media admission. */
    if (p135_guard_fd >= 0)
        return FALSE;
    gchar *guard = g_strconcat(path, ".guard", NULL);
    int fd = open(guard, O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0600);
    struct stat held, named;
    gboolean ok = fd >= 0 && fstat(fd, &held) == 0 && p135_empty_marker(&held) &&
        flock(fd, LOCK_EX | LOCK_NB) == 0 && lstat(guard, &named) == 0 &&
        p135_same_marker(&held, &named) && p135_no_other_helper();
    g_free(guard);
    if (!ok) {
        if (fd >= 0)
            close(fd);
        return FALSE;
    }
    p135_guard_fd = fd;
    if (lstat(path, &p135_start_marker) == 0) {
        p135_start_known = p135_empty_marker(&p135_start_marker);
        p135_start_present = TRUE;
    } else {
        p135_start_known = errno == ENOENT;
        p135_start_present = FALSE;
    }
    printf("P135_TRANSPORT_GUARD=PASS\n");
    fflush(stdout);
    return TRUE;
}

/* Invoked in the native registration callback, before listener READY is
 * exposed or either OPEN path is eligible. No wire TX and no remote proof. */
static void
p135_on_listener_ready(void)
{
    if (p135_ready_seen)
        return;
    p135_ready_seen = TRUE;
    if (p135_guard_fd >= 0 && p128_control_open && p128_marker &&
        p135_start_known && pseudotcp_open && v4_registered &&
        !v4_listener_ready && !p128_reserved && p135_no_other_helper()) {
        struct stat now;
        if (p135_start_present) {
            p135_admission_ready = lstat(p128_marker, &now) == 0 &&
                p135_same_marker(&p135_start_marker, &now) &&
                unlink(p128_marker) == 0;
        } else {
            p135_admission_ready = lstat(p128_marker, &now) != 0 && errno == ENOENT;
        }
    }
    printf("P135_RESERVATION_RECOVERY=%s\n", !p135_admission_ready ? "BLOCKED" :
        p135_start_present ? "LOCAL_STALE_CLEARED" : "NO_STALE");
    fflush(stdout);
}
'''

changes = {}
s = (SRC / PREVIEW).read_text()
s = once(s, "static guint8 p128_ctp_pairs[0x8000];\n",
         "static guint8 p128_ctp_pairs[0x8000];\n" + guard)
s = once(s, "/* The file is shared across entries and listener restarts. Only the listener\n * that created it can clear it. An I/O error leaves admission closed. */",
         "/* One reservation per local transport. Normal terminal clears only its\n * own marker; stale startup recovery is a separate registration boundary. */")
s = once(s, "    if (!p128_marker || p128_reserved)\n", "    if (!p128_marker || p128_reserved || !p135_admission_ready || p135_guard_fd < 0)\n")
s = once(s, "    gboolean durable = fd >= 0 && fsync(fd) == 0 && fsync(dir) == 0;",
         "    gboolean durable = fd >= 0 && fstat(fd, &p135_owned_marker) == 0 &&\n"
         "        p135_empty_marker(&p135_owned_marker) && fsync(fd) == 0 && fsync(dir) == 0;")
s = once(s, "    if (!p128_reserved || unlink(p128_marker) != 0)\n",
         "    struct stat now;\n"
         "    if (!p128_reserved || p135_guard_fd < 0 || !p128_marker ||\n"
         "        lstat(p128_marker, &now) != 0 ||\n"
         "        !p135_same_marker(&p135_owned_marker, &now) || unlink(p128_marker) != 0)\n")
s = once(s, "    if (path && *path &&\n        fcntl(STDIN_FILENO, F_SETFL, O_NONBLOCK) == 0)",
         "    if (path && *path && p135_guard_fd >= 0 &&\n        fcntl(STDIN_FILENO, F_SETFL, O_NONBLOCK) == 0)")
changes[PREVIEW] = s

s = (SRC / TRANSFORM).read_text()
s = once(s, "    source = source[:start] + refresh + source[end:]\n    return source",
         r'''    source = source[:start] + refresh + source[end:]
    source = replace(source, "#include <fcntl.h>",
        "#include <fcntl.h>\n#include <sys/file.h>\n#include <dirent.h>")
    source = replace(source, "main(void)\n{\n",
        """main(void)
{
    if (!p135_startup_guard()) {
        fprintf(stderr, "P135_TRANSPORT_GUARD=BLOCKED\\n");
        return 2;
    }
""")
    source = replace(source, "                v4_listener_ready =\n                    TRUE;",
        "                p135_on_listener_ready();\n                v4_listener_ready =\n                    TRUE;")
    return source''')
compile(s, TRANSFORM, "exec")
changes[TRANSFORM] = s

s = (SRC / RUNTIME).read_text()
s = once(s, '    if b"P128_CALL_RELEASED=%u" not in _NATIVE_BINARY.read_bytes():',
         '    native = _NATIVE_BINARY.read_bytes()\n'
         '    if b"P128_CALL_RELEASED=%u" not in native or b"P135_RESERVATION_RECOVERY=%s" not in native:')
s = once(s, '            if line == "V4_RING_LISTENER_READY=true":\n',
         '''            if line in {
                "P135_TRANSPORT_GUARD=PASS",
                "P135_RESERVATION_RECOVERY=NO_STALE",
                "P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED",
            }:
                _LOGGER.info("Comelit native admission: %s", line)
                continue
            if line in {
                "P135_TRANSPORT_GUARD=BLOCKED",
                "P135_RESERVATION_RECOVERY=BLOCKED",
            }:
                _LOGGER.warning("Comelit native admission: %s", line)
                continue

            if line == "V4_RING_LISTENER_READY=true":
''')
compile(s, RUNTIME, "exec")
changes[RUNTIME] = s

extra = r'''
static void
p135_wait_child(pid_t child)
{
    int status;
    assert(waitpid(child, &status, 0) == child);
    assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
}

static void
p135_make_marker(const char *path, gboolean malformed)
{
    int fd = open(path, O_CREAT | O_EXCL | O_WRONLY, 0600);
    assert(fd >= 0);
    if (malformed)
        assert(write(fd, "x", 1) == 1);
    assert(close(fd) == 0);
}

static void
p135_check_negative_recovery(void)
{
    /* A changed or malformed startup marker is not a stale reservation.
     * A current owner cannot unlink a foreign replacement either. */
    for (unsigned kind = 0; kind < 3; ++kind) {
        pid_t child = fork();
        assert(child >= 0);
        if (child == 0) {
            char dir[] = "p135-negative.XXXXXX";
            assert(mkdtemp(dir) && chdir(dir) == 0);
            if (kind < 2)
                p135_make_marker("./reservation", kind == 1);
            assert(p135_startup_guard());
            p128_control_init();
            if (kind == 0) {
                assert(rename("./reservation", "./old") == 0);
                p135_make_marker("./reservation", FALSE);
            }
            pseudotcp_open = v4_registered = TRUE;
            p135_on_listener_ready();
            if (kind < 2) {
                assert(!p135_admission_ready && !p128_reserve());
            } else {
                assert(p135_admission_ready && p128_reserve());
                assert(rename("./reservation", "./old") == 0);
                p135_make_marker("./reservation", FALSE);
                assert(!p128_release_reservation());
            }
            assert(access("./reservation", F_OK) == 0);
            _exit(0);
        }
        p135_wait_child(child);
    }
    /* Legacy helper does not participate in flock: it must still prevent
     * startup/migration while it is alive in the managed PID namespace. */
    int ready[2], stop[2];
    assert(pipe(ready) == 0 && pipe(stop) == 0);
    pid_t child = fork();
    assert(child >= 0);
    if (child == 0) {
        close(ready[0]);
        close(stop[1]);
        assert(prctl(PR_SET_NAME, "comelit-v4", 0L, 0L, 0L) == 0);
        assert(write(ready[1], "1", 1) == 1);
        char value;
        assert(read(stop[0], &value, 1) == 1);
        _exit(0);
    }
    close(ready[1]);
    close(stop[0]);
    char value;
    assert(read(ready[0], &value, 1) == 1);
    assert(!p135_startup_guard());
    assert(access("./reservation", F_OK) == 0);
    assert(write(stop[1], "1", 1) == 1);
    close(ready[0]);
    close(stop[1]);
    p135_wait_child(child);
}
'''
s = (SRC / HARNESS).read_text()
s = once(s, "#include <assert.h>\n", "#include <assert.h>\n#include <sys/wait.h>\n#include <sys/prctl.h>\n")
s = once(s, "int\nmain(int argc, char **argv)\n", extra + "\nint\nmain(int argc, char **argv)\n")
s = once(s, '''    assert(setenv("COMELIT_MEDIA_RESERVATION", "./reservation", 1) == 0);
    p128_control_init();
    pseudo_tcp = stream;
    pseudotcp_open = TRUE;
    v4_listener_ready = TRUE;
    v4_registered = TRUE;
''', '''    assert(setenv("COMELIT_MEDIA_RESERVATION", "./reservation", 1) == 0);
    gboolean reconnect = argc == 2 && strcmp(argv[1], "reconnect") == 0;
    if (reconnect)
        p135_check_negative_recovery();
    assert(p135_startup_guard());
    p128_control_init();
    assert(!p128_reserve()); /* Neither preview nor Ring can reserve before registration. */
    if (reconnect) {
        assert(p135_start_present && access(p128_marker, F_OK) == 0);
        pid_t child = fork();
        assert(child >= 0);
        if (child == 0) {
            close(p135_guard_fd);
            p135_guard_fd = -1;
            assert(!p135_startup_guard());
            assert(access(p128_marker, F_OK) == 0);
            _exit(0);
        }
        p135_wait_child(child);
    }
    pseudo_tcp = stream;
    pseudotcp_open = TRUE;
    v4_registered = TRUE;
    p135_on_listener_ready();
    assert(p135_admission_ready && access(p128_marker, F_OK) != 0);
    v4_listener_ready = TRUE;
''')
s = once(s, '''    if (argc == 2) {
        assert(access(p128_marker, F_OK) == 0);
        command("open 1\\n");
        assert(sends == 0 && preview.stage == PREVIEW_IDLE);
        incoming_ring(0x4300, 0);
        assert(g_r35_session.call_generation == 1 && g_r54_call_adoption.diag.invite_ack_sent);
        incoming_capabilities(0x4300);
        assert(g_r54_peer_data_ack_flushed && !p128_attached_generation &&
            access(p128_marker, F_OK) == 0);
        return 0;
    }
''', '''    if (reconnect) {
        assert(access(p128_marker, F_OK) != 0 && sends == 0);
        guint16 channel = open_preview("open 1\\n");
        assert(p128_reserved && access(p128_marker, F_OK) == 0);
        p135_on_listener_ready(); /* duplicate READY, current owner ACTIVE */
        assert(p128_reserved && access(p128_marker, F_OK) == 0);
        command("stop 1\\n");
        p135_on_listener_ready(); /* duplicate READY, current owner STOPPING */
        assert(p128_reserved && access(p128_marker, F_OK) == 0);
        check_preview_close(channel);
        tick();
        assert(preview.release_sent);
        peer_ctp(0, preview.ack, preview.release_ack, NULL, 0);
        tick();
        rtpc_response(4, channel);
        assert(preview.stage == PREVIEW_IDLE && !p128_reserved);
        assert(access(p128_marker, F_OK) != 0);
        incoming_ring(0x4300, 0);
        assert(g_r35_session.call_generation == 1 && g_r54_call_adoption.diag.invite_ack_sent);
        incoming_capabilities(0x4300);
        assert(g_r54_peer_data_ack_flushed && p128_attached_generation == 1 &&
            p128_reserved && access(p128_marker, F_OK) == 0);
        p135_on_listener_ready();
        assert(p128_reserved && access(p128_marker, F_OK) == 0);
        printf("P135_NATIVE_GENERATION_RECOVERY=PASS\\n");
        return 0;
    }
''')
changes[HARNESS] = s

# All edit anchors and Python syntax checked before the first write.
board_guard()
for file, content in changes.items():
    (SRC / file).write_text(content)
git("diff", "--check")
print("P135_SOURCE_EDIT=PASS", flush=True)
print(git("diff", "--stat"), flush=True)
run = Path(tempfile.mkdtemp(prefix="p135-native.", dir=WORK))
print("NATIVE_WORK=" + str(run), flush=True)
env = dict(os.environ, APK_CLOSURE="/home/hermes/musl-apk-closure-p80",
           APK_SHA256SUMS="/home/hermes/musl-apk-closure-p80/MANIFEST.sha256",
           RUN_ROOT=str(run / "build"))
log = run / "build.log"
with log.open("wb") as stream:
    rc = subprocess.run(["timeout", "--kill-after=30s", "1200s", "bash",
                         str(SRC / MEDIA / "build_p128_unified_transport.sh"), "--verify-harness"],
                        cwd=SRC, env=env, stdout=stream, stderr=subprocess.STDOUT).returncode
print("NATIVE_BUILD_EXIT=" + str(rc), flush=True)
print("NATIVE_BUILD_LOG_SHA256=" + sha256(log), flush=True)
if rc:
    print("\n".join(log.read_text(errors="replace").splitlines()[-80:]), flush=True)
    raise SystemExit("P135_BLOCKED=NATIVE_BUILD_OR_HARNESS")
build = run / "build"
meta = build / "P128_BUILD_INFO.txt"
binary = build / "a/comelit-v4"
native_sha = sha256(binary)
need(native_sha == sha256(build / "b/comelit-v4") and native_sha != OLD_NATIVE, "NATIVE_A_B")
need(b"P135_RESERVATION_RECOVERY=%s" in binary.read_bytes(), "NATIVE_MARKER")
need("P135_NATIVE_GENERATION_RECOVERY=PASS" in log.read_text(errors="replace"), "RECOVERY_HARNESS_EVIDENCE")
need("native_binary_sha256=" + native_sha in meta.read_text(), "BUILD_INFO_IDENTITY")
print("P135_NATIVE_A_B_HARNESS=PASS", flush=True)
print("NATIVE_SHA256=" + native_sha, flush=True)
# Packaging changes only after successful native build and harness.
board_guard()
need(sha256(SRC / BINARY) == OLD_NATIVE, "PRE_INSTALL_BINARY_DRIFT")
workflow = once((SRC / WORKFLOW).read_text(), OLD_NATIVE, native_sha)
manifest = once((SRC / MANIFEST).read_text(), '"version": "1.7.32b35"', '"version": "1.7.32b36"')
info = SRC / MEDIA / "P135_BUILD_INFO.txt"
need(not info.exists(), "BUILD_INFO_EXISTS")
shutil.copyfile(binary, SRC / BINARY)
(SRC / BINARY).chmod(0o755)
need(sha256(SRC / BINARY) == native_sha, "PACKAGED_BINARY_IDENTITY")
(SRC / WORKFLOW).write_text(workflow)
(SRC / MANIFEST).write_text(manifest)
shutil.copyfile(meta, info)
info.chmod(0o644)
git("diff", "--check")
print("P135_B36_LOCAL_PACKAGING_INPUTS=PASS", flush=True)
print("BUILD_INFO_SHA256=" + sha256(info), flush=True)
print(git("diff", "--stat"), flush=True)
print(git("status", "--short", "--untracked-files=all"), flush=True)
for needle in (OLD_NATIVE, "P134_BUILD_INFO"):
    print("REFERENCE_SCAN=" + needle, flush=True)
    r = subprocess.run(["git", "-C", str(SRC), "grep", "-l", "-F", needle, "--", "tests", "safety-poc/tests"], text=True, capture_output=True)
    need(r.returncode in (0, 1), "REFERENCE_SCAN")
    print(r.stdout.strip() or "NONE", flush=True)
print("P135_LOCAL_IMPLEMENTATION=BUILD_PASS_NOT_QUALIFIED", flush=True)
