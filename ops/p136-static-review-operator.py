#!/usr/bin/env python3
"""P136 a1 static review collector: exact tracked sources, no candidate execution."""
import ast
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile

os.umask(0o077)
os.environ.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
                  GIT_TERMINAL_PROMPT="0", LC_ALL="C", PYTHONDONTWRITEBYTECODE="1")
W = Path("/var/tmp/comelit-p136-local-20261212")
S = W / "p136-a1.__essxnn/src"
E = S.parent
BASE = "4933c98ab4f4ff5c0f176ccddc187680678b728f"
P135 = "07bf3b97e4a78a67533d0500e8fba005f5e5f846"
INITIAL = "d62b0353d8d0a018f3b317fa108f8d9093ec9ec8"
A1 = "d9307cbecc4602b07f15fc66ed57d1fc711dc040"
TREE = "bec2e8dcf9cfd0d141887663ca8464475bbb5fa9"
POLICY = "2ac1ad2ca608f86ab3de6e4850e91cb5d16a1050"
C = "custom_components/comelit/"
D = "safety-poc/research/media/v1/"
INFO = D + "P135_BUILD_INFO.txt"
BUILD = Path("/var/tmp/comelit-p135-local-20261210/p135-native.r0b_6ptf/build")
NATIVE = {
    C + "native/comelit-v4": "20e6aacb908699136922bb37af7229a84378d376ea04870458fdb3b05d8a18e9",
    C + "native/comelit-media": "b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab",
}
CHECKS = {"MINIAPP", "COMPILEALL", "JS_HOST", "JS_WEBCODECS", "JS_HLS",
          "JS_CARD", "OFFLINE_SAFETY", "BROWSER_VIEWER", "BROWSER_WEBCODECS"}

def need(ok, reason):
    if not ok:
        raise SystemExit("P136_REVIEW_BLOCKED=" + reason)

def git(*args):
    p = subprocess.run(["git", "-C", str(S), "-c", "core.fsmonitor=false", *args],
                       capture_output=True, timeout=90)
    need(p.returncode == 0, "GIT_" + args[0] + "_RC_" + str(p.returncode))
    return p.stdout

def g(*args):
    return git(*args).decode("utf-8").strip()

def sha(data):
    return hashlib.sha256(data).hexdigest()

def content(ref, path):
    return git("show", ref + ":" + path).decode("utf-8")

def identity():
    need(S.is_dir() and S.resolve() == S and S.stat().st_uid == os.getuid(), "PATH")
    need(g("rev-parse", "HEAD") == A1 and g("rev-parse", "HEAD^{tree}") == TREE, "IDENTITY")
    need(not g("status", "--porcelain", "--untracked-files=all"), "DIRTY")
    need(g("show", "-s", "--format=%P", A1) == INITIAL, "A1_PARENT")
    need(g("show", "-s", "--format=%P", INITIAL) == P135, "INITIAL_PARENT")
    need(g("rev-parse", P135 + "^{tree}") == "6573c7d4abebfc94d7cb7249e612fe979712dc23", "P135_TREE")
    need(g("rev-parse", INITIAL + "^{tree}") == "a0f26aff0b60ff40d178524232081aa1e2626324", "INITIAL_TREE")
    need(g("rev-parse", BASE + "^{tree}") == "4a17f124662dc6ef0d5ceb0ba490ed0c0ca3b859", "BASE_TREE")
    git("merge-base", "--is-ancestor", BASE, A1)
    need(g("rev-parse", BASE + ":.dev/hermes-dev.yaml") ==
         g("rev-parse", A1 + ":.dev/hermes-dev.yaml") == POLICY, "POLICY")
    need(not g("diff", "--name-only", BASE, A1, "--", "safety-poc/scripts/dev_v2_offline_safety.sh"), "OFFLINE_POLICY")
    need(g("diff", "--name-only", INITIAL, A1) == "tests/miniapp/test_miniapp_projection_gate.py", "A1_SCOPE")
    for p, h in NATIVE.items():
        need(sha(git("show", A1 + ":" + p)) == sha((S / p).read_bytes()) == h, "NATIVE_IDENTITY")
    need(json.loads(content(A1, C + "manifest.json"))["version"] == "1.7.32b37", "VERSION")

def board():
    h = Path.home() / ".hermes"
    b = "dev-native-comelit"
    pub = json.loads((h / "dev-v2/publication" / b / "state.json").read_text())
    need(pub.get("board") == b, "BOARD_BINDING")
    db = h / "kanban-native-auto/kanban/boards" / b / "kanban.db"
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2) as c:
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        active = c.execute("SELECT count(*) FROM tasks WHERE status='running' OR (claim_lock IS NOT NULL AND claim_lock != '')").fetchone()[0]
        runs = c.execute("SELECT count(*) FROM task_runs WHERE ended_at IS NULL").fetchone()[0]
    state = pub.get("state")
    print("BOARD_STATE=" + (state if state in ("OPEN", "HOLD") else "OTHER"))
    print("PUBLICATION_PENDING=" + str(pub.get("pending") is not None).upper())
    print("ESTOP_PRESENT=" + str((h / "ESTOP").exists()).upper())
    print("ACTIVE_TASKS=" + str(active) + " OPEN_RUNS=" + str(runs))
    need(active == runs == 0, "COMPETING_WORKFLOW")
    need(subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "codex"],
                        stdout=subprocess.DEVNULL).returncode == 1, "CODEX_PROCESS_OR_PROBE_FAILURE")
    # Read-only collection does not release HOLD or alter any STOP.

def evidence():
    data = (E / "checks.tsv").read_bytes()
    need(sha(data) == "894df41ffcd78c404f82cac733519a7950f13d957cded28aa054dd7d8b3cc3c4", "CHECKS_TSV")
    names = set()
    for line in data.decode().splitlines():
        n, rc, digest = line.split("\t")
        need(n in CHECKS and n not in names and rc == "0", "CHECK_RECORD")
        need(re.fullmatch(r"[a-f0-9]{64}", digest) and sha((E / (n + ".log")).read_bytes()) == digest, "CHECK_LOG_" + n)
        names.add(n)
    need(names == CHECKS, "CHECK_SET")
    print("EXISTING_OPERATOR_EVIDENCE=9/9_HASH_BOUND_PASS")

def py_methods(s):
    lines = s.splitlines(keepends=True)
    found = {}
    def walk(body, parent=""):
        for n in body:
            if isinstance(n, ast.ClassDef):
                walk(n.body, parent + n.name + ".")
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start = min([n.lineno] + [x.lineno for x in n.decorator_list])
                found[parent + n.name] = "".join(lines[start-1:n.end_lineno])
    walk(ast.parse(s).body)
    return found

def method_delta(path, names):
    old = py_methods(content(BASE, path))
    cur = py_methods(content(A1, path))
    out = ["FILE " + path + " BLOB=" + g("rev-parse", A1 + ":" + path)]
    keys = sorted(k for k in old.keys() | cur.keys() if k.split(".")[-1] in names)
    for k in keys:
        a, b = old.get(k, ""), cur.get(k, "")
        out.append("METHOD " + k)
        if a == b:
            out.append("SAME_AS_BASE")
        else:
            out.extend(difflib.unified_diff(a.splitlines(), b.splitlines(), fromfile="BASE", tofile="A1", lineterm="", n=3))
    for n in sorted(names - {k.split(".")[-1] for k in keys}):
        out.append("METHOD_NOT_FOUND " + n)
    return "\n".join(out)

def c_function(src, name):
    m = re.search(r"(?m)^" + re.escape(name) + r"\s*\([^;]*?\)\s*\{", src)
    if not m:
        return "FUNCTION_NOT_FOUND " + name
    end = re.search(r"(?m)^}\s*$", src[m.end():])
    if not end:
        return "FUNCTION_END_NOT_FOUND " + name
    return src[m.start():m.end()+end.end()].strip()

def line_context(src, pattern, before=2, after=2):
    lines = src.splitlines()
    ix = set()
    for i, line in enumerate(lines):
        if re.search(pattern, line):
            ix.update(range(max(0, i-before), min(len(lines), i+after+1)))
    return "\n".join(f"{i+1}: {lines[i]}" for i in sorted(ix))

def write_section(outdir, name, text):
    # Pages are bounded; exact excerpts are not silently truncated.
    chunks, page = [], ""
    for line in text.splitlines(keepends=True):
        if page and len((page + line).encode()) > 6500:
            chunks.append(page)
            page = ""
        if len(line.encode()) > 6500:
            # No generated/minified frontend bundles or whole data constants.
            raise SystemExit("P136_REVIEW_BLOCKED=OVERSIZE_SOURCE_LINE_" + name)
        page += line
    if page:
        chunks.append(page)
    for i, chunk in enumerate(chunks, 1):
        p = outdir / f"{name}-{i:02}.txt"
        p.write_text(chunk, encoding="utf-8")
    print("SECTION=" + name + " PAGES=" + str(len(chunks)))

def main():
    need(os.getuid() != 0 and Path.home() == Path("/home/hermes"), "WRONG_OPERATOR")
    identity()
    board()
    evidence()
    print("CANDIDATE=" + A1)
    print("TREE=" + TREE)
    info = git("show", A1 + ":" + INFO)
    need(sha(info) == "172a4daeb2f41dc7016d105c66bc52be0f39b8dd96763261ef6649e8c4f03e60", "BUILD_INFO")
    meta = dict(x.split("=", 1) for x in info.decode().splitlines() if "=" in x)
    generated = BUILD / "a/comelit-v4.c"
    need(generated.is_file() and not generated.is_symlink() and
         sha(generated.read_bytes()) == meta.get("generated_source_sha256"), "GENERATED_SOURCE")
    need(meta.get("native_binary_sha256") == NATIVE[C + "native/comelit-v4"], "GENERATED_BINARY_BINDING")
    src = generated.read_text()
    print("GENERATED_C_SHA256=" + meta["generated_source_sha256"])
    out = Path(tempfile.mkdtemp(prefix="p136-static-review.", dir=W))
    print("REPORT_DIR=" + str(out))
    f1 = [
        "EXACT GENERATED NATIVE TIMEOUT",
        c_function(src, "absolute_timeout_cb"),
        "TIMER REGISTRATION",
        line_context(src, r"\b3300\b|absolute_timeout_cb", 3, 4),
        "PYTHON TIMEOUT / SUPERVISOR DELTA",
        method_delta(C+"runtime.py", {"_async_run_cycle", "_async_run_once", "_async_expire_call_state", "call_status"}),
        method_delta(C+"supervisor.py", {"_async_run"}),
        "CONSTANT",
        line_context(content(A1, C+"const.py"), r"LISTENER_CYCLE_SECONDS", 0, 0),
    ]
    write_section(out, "F1", "\n\n".join(f1)+"\n")
    # Narrow native lifecycle anchors; no raw capture, no runtime logs, no whole generated source.
    native = [
        c_function(src, n) for n in ("r35_call_ready", "p128_attached_stop", "p128_tick",
                                     "preview_stop", "preview_tick", "p128_preview_tick")
    ]
    native += [line_context(src, r"P128_CALL_RELEASED|P128_CALL_ACTIVE|P128_CALL_INIT|P128_CALL_UNKNOWN|p128_call_admission_deadline|p128_attached_generation\s*=\s*0|v4_listener_ready\s*=\s*FALSE", 2, 3)]
    write_section(out, "F1-native-context", "\n\n".join(native)+"\n")
    f2 = [
        method_delta(C+"attached_media.py", {"active", "async_stop", "async_force_stop", "async_release", "async_acquire", "async_shutdown", "set_stop_failure_recovery", "_async_recover_stop_not_confirmed"}),
        method_delta(C+"supervisor.py", {"async_recover_attached_media_stop_failure", "async_confirm_media_owner_released", "_raise_if_attached_stop_recovery_blocked"}),
        method_delta(C+"runtime.py", {"request_attached_stop", "async_stop_attached_media", "_async_wait_media_terminal", "_observe_media_control", "attached_media_open", "attached_media_owner"}),
        "RECOVERY WIRING (tracked integration source only)",
    ]
    for p in (C+"__init__.py", C+"attached_media.py", C+"supervisor.py", C+"runtime.py"):
        f2.append(p+"\n"+line_context(content(A1,p), r"set_stop_failure_recovery|async_recover_attached_media_stop_failure|_stop_failure_recovery|_async_recover_stop_not_confirmed", 2, 3))
    write_section(out, "F2", "\n\n".join(f2)+"\n")
    viewer = [
        method_delta(C+"miniapp/controller.py", {"_miniapp_attached_runtime", "_ensure_miniapp_attached_resource_locked", "_release_miniapp_attached_resource_locked", "_attached_webcodecs_source_path_locked", "attached_webcodecs_entrance_ready", "acquire_attached_webcodecs_entrance", "_request_attached_ring_stop", "_expire_attached_viewer", "async_attached_viewer_event", "async_close_attached_viewers_for_shutdown", "acquire_webcodecs_entrance", "entrance_ring_handoff_for_current_session", "attached_call_handoff_for_current_session"}),
        method_delta(C+"media_session.py", {"async_acquire", "_async_stop_locked"}),
        method_delta(C+"media_transport.py", {"_async_start_preview", "_async_stop_preview"}),
        method_delta(C+"runtime.py", {"request_preview", "call_status", "attached_media_open"}),
        method_delta(C+"ring_media.py", {"async_request_stop", "_async_wait_for_remote_call_end", "_async_run_lifecycle"}),
        "VIEWS ADMISSION",
        line_context(content(A1,C+"miniapp/views.py"), r"attached_webcodecs_candidate|acquire_attached_webcodecs_entrance|acquire_webcodecs_entrance", 4, 6),
    ]
    write_section(out, "viewer", "\n\n".join(viewer)+"\n")
    write_section(out, "inventory", g("diff","--no-renames","--name-status",BASE,A1)+"\n")
    # Only existing evidence and exact static source were read.
    identity()
    print("STATIC_COLLECTION=PASS")
    print("CANDIDATE_TESTS_RERUN=NO")
    print("HA_CHANGED=NO")
    print("CANDIDATE_PUBLISHED=NO")
    print("=== F1 FIRST PAGE ===")
    print((out/"F1-01.txt").read_text())

if __name__ == "__main__":
    main()
