#!/usr/bin/env python3
"""P136 local corrective a1: align the end-to-end projection fixture with call state."""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import zipfile

BASE = "4933c98ab4f4ff5c0f176ccddc187680678b728f"
PARENT = "d62b0353d8d0a018f3b317fa108f8d9093ec9ec8"
PARENT_TREE = "a0f26aff0b60ff40d178524232081aa1e2626324"
OLD = Path("/var/tmp/comelit-p136-local-20261212/p136-viewer.aec2ffzn/src")
WORK = Path("/var/tmp/comelit-p136-local-20261212")
C = "custom_components/comelit/"
PROJECTION = "tests/miniapp/test_miniapp_projection_gate.py"
PREIMAGE = "632afaf60e3bef042db629df3de2f7eb2501234c"
FAILED_LOG_SHA = "8723571e2a2bed02d538e2f17869d710f5bfd6f3e30025b4a9027595546fbacc"
NATIVE = {
    C + "native/comelit-v4": "20e6aacb908699136922bb37af7229a84378d376ea04870458fdb3b05d8a18e9",
    C + "native/comelit-media": "b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab",
}
POLICY = "2ac1ad2ca608f86ab3de6e4850e91cb5d16a1050"
IMAGE = "sha256:27dfc103472981531d590a4e830acf804d4cd7afbba7d14b05f4c35ac783c242"
BROWSER_IMAGE = "sha256:dcc5531e97840b9b5e794f2814476b21571c5124a3fca2267d73041f56e7580e"
DEPS = Path("/var/tmp/p134-browser.zZ5bKj/deps")
os.umask(0o022)
os.environ.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
                  GIT_TERMINAL_PROMPT="0", LC_ALL="C", PYTHONDONTWRITEBYTECODE="1")
ENV = dict(os.environ, GIT_AUTHOR_NAME="Comelit local operator",
           GIT_AUTHOR_EMAIL="local-operator@invalid",
           GIT_COMMITTER_NAME="Comelit local operator",
           GIT_COMMITTER_EMAIL="local-operator@invalid")

def need(ok, reason):
    if not ok:
        raise SystemExit("P136_BLOCKED=" + reason)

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
    need(s.count(old) == 1, "ANCHOR:" + repr(old[:90]))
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
    need(subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "codex"],
                        stdout=subprocess.DEVNULL).returncode == 1, "CODEX_PROCESS_OR_PROBE_FAILURE")

def identity(root, commit, tree):
    need(git(root, "rev-parse", "HEAD") == commit, "HEAD")
    need(git(root, "rev-parse", "HEAD^{tree}") == tree, "TREE")
    need(not git(root, "status", "--porcelain", "--untracked-files=all"), "DIRTY")
    for p, h in NATIVE.items():
        need(sha(root / p) == h, "NATIVE_DRIFT:" + p)
    need(git(root, "rev-parse", "HEAD:.dev/hermes-dev.yaml") == POLICY, "POLICY_DRIFT")


def patch_projection(s):
    # The existing shared fixture defaults to an incoming call. For the
    # release matrix, explicitly supply the authoritative idle call state.
    # Do not fake the projection or bypass the actual card predicates.
    s = once(s, 'def _projection(camera_attributes):', '''def _projection(camera_attributes, *, call_state="idle", call_attributes=None):''')
    s = once(s, '''    """Run the real controller projection over one entrance-camera state."""''',
             '''    """Run the real controller projection over camera and call states."""''')
    s = once(s, '''    hass.states._values[ENTRANCE] = fixture.FakeState("idle", dict(camera_attributes))
''', '''    hass.states._values[ENTRANCE] = fixture.FakeState("idle", dict(camera_attributes))
    call_entity = "sensor.comelit_call_state"
    if call_state is None:
        hass.states._values.pop(call_entity, None)
    else:
        hass.states._values[call_entity] = fixture.FakeState(
            call_state,
            {"media_attached": False} if call_attributes is None else dict(call_attributes),
        )
''')
    s = once(s, '''def _case(name, attributes):
    bootstrap, state = _projection(attributes)''',
             '''def _case(name, attributes, **call):
    bootstrap, state = _projection(attributes, **call)''')
    # Preserve the full historical release/unknown/busy/error matrix.
    # Exercise the new contract through the identical production projection,
    # registry adapter, card model and periodic refresh.
    s += '''

def test_projected_call_state_controls_attached_join_without_auto_open(tmp_path):
    live = {"panel": "entrance", "event_id": "evt-projection",
            "media_attached": True, "private_runtime_field": "not-projected"}
    cases = [
        _case("attached", _RELEASED, call_state="ringing", call_attributes=live),
        _case("waiting", _RELEASED, call_state="ringing",
              call_attributes=dict(live, media_attached=False)),
        _case("foreign-panel", _RELEASED, call_state="ringing",
              call_attributes=dict(live, panel="gate")),
        _case("missing-event", _RELEASED, call_state="ringing",
              call_attributes=dict(live, event_id="")),
        _case("missing-call", _RELEASED, call_state=None),
        _case("missing-attachment", _RELEASED, call_state="idle",
              call_attributes={}),
        _case("unknown", _RELEASED, call_state="unavailable",
              call_attributes=live),
        _case("contradictory-idle", _RELEASED, call_state="idle",
              call_attributes=live),
        _case("malformed-attachment", _RELEASED, call_state="ringing",
              call_attributes=dict(live, media_attached="true")),
        _case("call-error", _RELEASED, call_state="error",
              call_attributes=live),
        _case("manager-stopping", dict(_RELEASED, media_phase="stopping"),
              call_state="ringing", call_attributes=live),
        _case("manager-error", dict(_RELEASED, media_phase="error"),
              call_state="ringing", call_attributes=live),
    ]
    for payload in (cases[0]["bootstrap"], cases[0]["state"]):
        attrs = payload["states"]["sensor.comelit_call_state"]["attributes"]
        assert attrs == {k: v for k, v in live.items() if k != "private_runtime_field"}
    rows = {row["name"]: row for row in _run_card(cases, tmp_path)}
    joined = rows["attached"]["before"]
    assert joined["channelState"] == "attached", rows["attached"]
    assert joined["disabled"] is False, rows["attached"]
    assert joined["text"] == "Показать камеру", rows["attached"]
    assert rows["waiting"]["before"]["channelState"] == "waiting", rows["waiting"]
    for row in rows.values():
        assert row["after"] == row["before"], row
        assert row["registryError"] is None, row
        assert row["viewerOpen"] is False, row
    for name in set(rows) - {"attached"}:
        assert rows[name]["before"]["disabled"] is True, rows[name]
'''
    ast.parse(s, filename=PROJECTION)
    return s

def main():
    need(os.getuid() != 0 and Path.home() == Path("/home/hermes"), "WRONG_OPERATOR")
    board_guard()
    identity(OLD, PARENT, PARENT_TREE)
    git(OLD, "merge-base", "--is-ancestor", BASE, PARENT)
    need(git(OLD, "rev-parse", PARENT + ":" + PROJECTION) == PREIMAGE, "PROJECTION_PREIMAGE")
    log = OLD.parent / "MINIAPP.log"
    need(sha(log) == FAILED_LOG_SHA, "FAILED_LOG_IDENTITY")
    failure = log.read_text(errors="replace")
    fail_lines = re.findall(r"(?m)^FAILED .*$", failure)
    expected = "FAILED " + PROJECTION + "::test_card_opens_only_on_the_projected_release_state"
    need(len(fail_lines) == 1 and fail_lines[0].startswith(expected), "FAILURE_SCOPE")
    # Refuse to alter the test if its actual failure was not the state
    # mismatch diagnosed from the exact source fixture.
    if not ('assert released["before"]["channelState"] == "idle"' in failure and
            re.search(r"assert ['\"]attached['\"] == ['\"]idle['\"]", failure)):
        for line in failure.splitlines():
            if line.startswith(("E ", "> ", "FAILED ")):
                say(line[:350])
        need(False, "FAILURE_NOT_EXPECTED_ATTACHED_VS_IDLE")
    say("FAILURE_CAUSE=FIXTURE_RINGING_IN_RELEASE_CASE")
    need(DEPS.is_dir(), "BROWSER_DEPS")
    need(WORK.resolve() == WORK and WORK.stat().st_uid == os.getuid(), "WORK_ROOT")
    run = Path(tempfile.mkdtemp(prefix="p136-a1.", dir=WORK))
    candidate = run / "src"
    say("QUALIFICATION_DIR=" + str(run))
    subprocess.run(["git", "clone", "--no-hardlinks", "--no-checkout", "--", str(OLD), str(candidate)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
    git(candidate, "checkout", "--detach", PARENT)
    git(candidate, "remote", "remove", "origin")
    need(not (candidate / ".git/objects/info/alternates").exists(), "ALTERNATES")
    identity(candidate, PARENT, PARENT_TREE)
    p = candidate / PROJECTION
    p.write_text(patch_projection(p.read_text(encoding="utf-8")), encoding="utf-8")
    git(candidate, "diff", "--check")
    need(git(candidate, "diff", "--name-only") == PROJECTION, "CHANGE_SCOPE")
    git(candidate, "add", "--", PROJECTION)
    tree = git(candidate, "write-tree")
    commit = git(candidate, "commit-tree", tree, "-p", PARENT, "-m",
                 "P136 a1: exercise authoritative idle and attached call state in projection gate")
    git(candidate, "checkout", "--detach", commit)
    identity(candidate, commit, tree)
    need(git(candidate, "rev-parse", commit + "^") == PARENT, "PARENT_DRIFT")
    need(git(candidate, "diff", "--name-only", PARENT, commit) == PROJECTION, "TEST_ONLY_SCOPE")
    git(candidate, "diff", "--check", BASE, commit)
    say("BASE=" + BASE)
    say("PARENT=" + PARENT)
    say("CANDIDATE=" + commit)
    say("TREE=" + tree)
    say("CORRECTIVE=TEST_ONLY")
    say("PRODUCTION_DIFF_FROM_PARENT=NONE")
    say("NATIVE_REBUILT=NO")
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
    say("P136_VIEWER_OFFLINE=PASS_REVIEW_PENDING")
    say("FULL_P136_ACCEPTANCE=NOT_COMPLETE")
    say("OFFICIAL_VERIFY=NOT_RUN")
    say("INDEPENDENT_REVIEW=NOT_RUN")
    say("HA_CHANGED=NO")
    say("PUSH=NO")

if __name__ == "__main__":
    main()
