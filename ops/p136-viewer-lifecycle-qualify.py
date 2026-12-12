#!/usr/bin/env python3
"""P136 first local implementation: independent viewer/Ring lifecycle and card admission.
This does not change native protocol/rotation, HA, Hermes, or publish a candidate.
"""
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
PARENT = "07bf3b97e4a78a67533d0500e8fba005f5e5f846"
PARENT_TREE = "6573c7d4abebfc94d7cb7249e612fe979712dc23"
OLD = Path("/var/tmp/comelit-p135-local-20261210/p135-qualification.w3k7bmyl/src")
WORK = Path("/var/tmp/comelit-p136-local-20261212")
C = "custom_components/comelit/"
CONTROLLER = C + "miniapp/controller.py"
CARD = C + "frontend/comelit-card.js"
TEST = "tests/miniapp/test_controller_runtime.py"
GATE = "tests/miniapp/test_gate_frontend_contract.py"
BROWSER = "tests/miniapp/webcodecs.browser.cjs"
MANIFEST = C + "manifest.json"
PREIMAGE = {
    CONTROLLER: "f832b4e3deb51a6329c0c4aa07de095b9564844b",
    CARD: "67acf36d212f9adc8159cb077655f043ea6f13f1",
    TEST: "90c7e48238debb676101808decdfee1c78aa60be",
    GATE: "9f67755e8f277ec3e498d3b93a344173cb062c73",
    BROWSER: "3bf49855c092aee4509a8dedaaecf1b538cd2819",
    MANIFEST: "e97f39d207b08bb0b4c6a82636bf89a6e0fa25c6",
}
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

def count_replace(s, old, new, count):
    need(s.count(old) == count, "ANCHOR_COUNT:" + repr(old[:90]))
    return s.replace(old, new)

def function(s, name, change):
    match = re.search(r"(?m)^def " + re.escape(name) + r"\(", s)
    need(match is not None, "TEST_FUNCTION:" + name)
    start = match.start()
    following = re.search(r"(?m)^(?:def |class )", s[match.end():])
    end = match.end() + following.start() if following else len(s)
    return s[:start] + change(s[start:end]) + s[end:]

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

def patch_controller(s):
    # Viewer closure/expiry releases only its own resource. The existing Ring
    # coordinator retains its own lease through remote terminal/hard limit.
    s = once(s, '''        request_stop = False
        async with self._attached_viewer_lock:
            key = (token, viewer_id)''', '''        async with self._attached_viewer_lock:
            key = (token, viewer_id)''')
    s = once(s, '''            request_stop = not self._attached_viewers
            viewer_count = len(self._attached_viewers)
            resource = self._miniapp_attached_resource
            await self._release_miniapp_attached_resource_locked()''', '''            viewer_count = len(self._attached_viewers)
            await self._release_miniapp_attached_resource_locked()''')
    s = once(s, '''        if request_stop:
            await self._request_attached_ring_stop(
                "viewer_lease_expired",
                viewer_count=viewer_count,
                event_id=resource.ring_event_id if resource is not None else None,
            )
''', '')
    s = once(s, '''        request_stop = False
        viewer_count = 0
        resource = None
''', '''        viewer_count = 0
''')
    s = once(s, '''            existing = self._attached_viewers.pop(key, None)
            heartbeat_logged''', '''            existing = self._attached_viewers.pop(key, None)
            # A delayed heartbeat must not resurrect a closed/expired viewer.
            # Only an explicit OPEN may create a new viewer lease.
            if action == "heartbeat" and existing is None:
                raise MiniAppOperationError("attached_viewer_not_open")
            heartbeat_logged''')
    s = once(s, '''                request_stop = existing is not None and viewer_count == 0
                if existing is not None:
                    resource = self._miniapp_attached_resource
                    await self._release_miniapp_attached_resource_locked()''', '''                if existing is not None:
                    await self._release_miniapp_attached_resource_locked()''')
    s = once(s, '''        if request_stop:
            await self._request_attached_ring_stop(
                "viewer_closed",
                viewer_count=viewer_count,
                event_id=resource.ring_event_id if resource is not None else None,
            )

''', '')
    return s

def patch_card(s):
    s = once(s, '''    this._focusedCallEventId = call.eventId;
    this._activeTab = "intercom";
    if (call.panel === "entrance" || call.panel === "gate") {
      if (this._selectedIntercomPanel !== call.panel) {
        this._intercomViewerOpen = false;
        this._intercomViewerMode = "webcodecs";
        this._intercomViewerFallbackReason = undefined;
        this._intercomEndedReason = undefined;
      }
      this._selectedIntercomPanel = call.panel;
    }''', '''    this._focusedCallEventId = call.eventId;
    this._activeTab = "intercom";
    // A new authoritative Ring ends the previous viewing intent, even on
    // the same panel. Do not mount HLS or another viewer automatically.
    this._intercomViewerOpen = false;
    this._intercomViewerMode = "webcodecs";
    this._intercomViewerFallbackReason = undefined;
    this._intercomEndedReason = undefined;
    this._forceFullRender = true;
    if (call.panel === "entrance" || call.panel === "gate") {
      this._selectedIntercomPanel = call.panel;
    }''')
    s = once(s, '''    } else if (confirmedIdle) {
      channelState = "idle";
    } else if (''', '''    } else if (confirmedIdle) {
      // The on-demand manager being idle is not sufficient during a call.
      // Only a positively reported live attached source permits a join.
      // The backend still rechecks native ownership when OPEN is requested.
      const call = model.callState?.state;
      const callAttrs = call?.attributes || {};
      if (call?.state === "idle" && callAttrs.media_attached === false) {
        channelState = "idle";
      } else if (
        call?.state === "ringing" &&
        callAttrs.panel === "entrance" &&
        typeof callAttrs.event_id === "string" &&
        callAttrs.event_id.length > 0
      ) {
        channelState = callAttrs.media_attached === true ? "attached" : "waiting";
      } else if (call?.state === "error") {
        channelState = "error";
      }
    } else if (''')
    s = once(s, '''    return camera.channelState !== "idle" && !ownsViewer;''', '''    return !["idle", "attached"].includes(camera.channelState) && !ownsViewer;''')
    s = once(s, '''    if (camera.channelState === "unknown") {
      return "Состояние канала неизвестно";
    }
    return "Освобождение канала…";''', '''    if (camera.channelState === "unknown") {
      return "Состояние канала неизвестно";
    }
    if (camera.channelState === "waiting") {
      return "Видео вызова пока недоступно";
    }
    return "Освобождение канала…";''')
    s = once(s, '''    // The device stopped the preview because of the incoming call. Explain it
    // and stay idle: no fallback and no new media session are started.
    this._intercomViewerMode = "ended";
    this._intercomEndedReason = "call_handoff";
    this._intercomViewerElement = undefined;
    currentTarget.innerHTML = this._intercomEndedNotice();''', '''    // The native handoff ended the old source. Close the old viewing intent
    // even if the authoritative Ring state update has not arrived yet.
    this._intercomViewerOpen = false;
    this._intercomViewerMode = "webcodecs";
    this._intercomViewerFallbackReason = undefined;
    this._intercomEndedReason = undefined;
    this._forceFullRender = true;
    this._render();''')
    return s

def patch_controller_tests(s):
    # Rewrite the obsolete expectation only at the actual viewer endpoints.
    # The explicit coordinator shutdown/remote/hard-limit tests stay intact.
    start = s.index("def test_attached_viewer_open_and_explicit_close_requests_ring_stop_once")
    end = s.index("class _FakeRingManager:", start)
    t = s[start:end]
    t = count_replace(t, 'assert coordinator.requests == ["viewer_closed"]',
                      'assert coordinator.requests == []', 5)
    t = count_replace(t, 'assert coordinator.requests == ["viewer_lease_expired"]',
                      'assert coordinator.requests == []', 4)
    t = once(t, 'assert coordinator.requests == ([] if next_ring_during_cleanup else ["viewer_closed"])',
             'assert coordinator.requests == []')
    t = once(t, 'assert coordinator.requests == ["viewer_closed", "viewer_lease_expired"]',
             'assert coordinator.requests == []')
    t = once(t, 'await asyncio.wait_for(_wait_for(lambda: coordinator.requests), timeout=1)',
             'await asyncio.wait_for(_wait_for(lambda: not controller._attached_viewers and controller._miniapp_attached_resource is None), timeout=1)')
    t = once(t, 'await _wait_for(lambda: coordinator.requests == ["viewer_closed"])',
             'assert controller._miniapp_attached_resource is None\n        assert coordinator.requests == []')
    t = once(t, '''        assert duplicate["viewer_count"] == 0
        await controller.async_close_attached_viewers_for_shutdown()''', '''        assert duplicate["viewer_count"] == 0
        assert coordinator.attached_session.active
        assert coordinator.attached_transport.stop_calls == 0
        with pytest.raises(controller_mod.MiniAppOperationError, match="attached_viewer_not_open"):
            await controller.async_attached_viewer_event(
                token, session, action="heartbeat", viewer_id="viewer_001"
            )
        reopened = await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_002"
        )
        assert reopened["viewer_count"] == 1
        assert coordinator.attached_transport.stop_calls == 0
        await controller.async_attached_viewer_event(
            token, session, action="close", viewer_id="viewer_002"
        )
        assert controller._miniapp_attached_resource is None
        await controller.async_close_attached_viewers_for_shutdown()''')
    t = once(t, '''    assert any(
        message.startswith(
            "Comelit ring_media_stop_requested reason=viewer_closed "
            "viewer_count=0 elapsed_ms="
        )
        and message.endswith(" requested=False")
        for message in messages
    )''', '''    assert any("Comelit attached_viewer_close viewer_count=0" in message
               for message in messages)
    assert not any("ring_media_stop_requested" in message for message in messages)''')
    t = once(t, "test_attached_viewer_open_and_explicit_close_requests_ring_stop_once",
             "test_attached_viewer_close_and_explicit_reopen_preserve_ring_owner")
    t = once(t, "test_attached_viewer_expiry_requests_single_teardown",
             "test_attached_viewer_expiry_releases_viewer_not_ring")
    t = once(t, "test_attached_viewer_stop_marker_includes_requested_result",
             "test_attached_viewer_close_does_not_log_ring_stop")
    s = s[:start] + t + s[end:]
    for name in (
        "test_attached_ring_close_preserves_camera_view_then_stops_once",
        "test_attached_miniapp_close_preserves_concurrent_camera_view_acquire",
        "test_attached_ring_lease_expiry_preserves_camera_view_and_stops_once",
        "test_attached_ring_close_defers_camera_view_release_for_other_provider_consumer",
        "test_attached_ring_reopen_after_teardown_fails_closed_with_exact_reason",
    ):
        def change(t):
            anchor = "        await asyncio.wait_for(_wait_for(lambda: not coordinator.running), timeout=1)"
            before = '''        assert coordinator.running
        assert session.status()["leases"] == {"ring_media": 1, "camera_view": 1}
        assert transport.stop_calls == 0
'''
            if name == "test_attached_ring_close_preserves_camera_view_then_stops_once":
                before += '''        await controller.async_attached_viewer_event(
            token, miniapp_session, action="open", viewer_id="viewer_full2"
        )
        assert session.status()["leases"] == {
            "ring_media": 1, "camera_view": 1, "miniapp_attached_view": 1
        }
        await controller.async_attached_viewer_event(
            token, miniapp_session, action="close", viewer_id="viewer_full2"
        )
        assert coordinator.running and transport.stop_calls == 0
'''
            before += '''        # Stop the coordinator explicitly, independently of the viewer.
        assert await coordinator.async_request_stop("shutdown")
'''
            return once(t, anchor, before + anchor)
        s = function(s, name, change)
    return s

def patch_gate_tests(s):
    s = once(s, '''    assert 'return camera.channelState !== "idle" && !ownsViewer;' in busy''',
             '''    assert 'return !["idle", "attached"].includes(camera.channelState) && !ownsViewer;' in busy''')
    s = once(s, '''const model = (attributes) => ({
  entranceCamera: {''', '''const model = (attributes) => ({
  callState: {
    state: Object.hasOwn(attributes, "_call") ? attributes._call :
      {state: "idle", attributes: {media_attached: false}},
  },
  entranceCamera: {''')
    addition = '''
def test_channel_gate_distinguishes_live_attached_join_from_preview(tmp_path):
    base = {"media_phase": "inactive", "media_active": False}
    def call(state, attached, panel="entrance", event_id="ring-1"):
        return {"state": state, "attributes": {
            "panel": panel, "event_id": event_id, "media_attached": attached,
        }}
    cases = [
        dict(base, _call=call("ringing", True)),
        dict(base, _call=call("ringing", False)),
        dict(base, _call=call("ringing", True, "gate")),
        dict(base, _call=call("ringing", True, event_id="")),
        dict(base, _call=call("error", True)),
        dict(base, _call=None),
        dict(base, _call=call("idle", True)),
        dict(base, media_phase="error", _call=call("ringing", True)),
    ]
    rows = _channel_gate(cases, tmp_path)
    assert rows[0] == {
        "state": "attached", "closedBusy": False,
        "closedLabel": None, "openBusy": False,
    }
    assert rows[1]["state"] == "waiting"
    assert all(row["closedBusy"] for row in rows[1:])
    assert all(not row["openBusy"] for row in rows)

'''
    s = once(s, "\ndef test_reopen_click_is_refused_while_the_channel_is_still_released():",
             addition + "\ndef test_reopen_click_is_refused_while_the_channel_is_still_released():")
    return s

def patch_browser(s):
    s = once(s, '''          "camera.comelit_entrance": {
            state: "idle",''', '''          "sensor.comelit_call_state": {
            state: "idle",
            attributes: {media_attached: false},
          },
          "camera.comelit_entrance": {
            state: "idle",''')
    s = once(s, '''            return [
              {
                entity_id: "camera.comelit_entrance",''', '''            return [
              {
                entity_id: "sensor.comelit_call_state",
                platform: "comelit",
                unique_id: "comelit_call_state",
                labels: [],
              },
              {
                entity_id: "camera.comelit_entrance",''')
    addition = '''
    // P136: a real shared-card state update closes the old viewer on a new
    // Ring, never mounts a fallback automatically, and permits exactly one
    // explicit attached join. Repeated state updates preserve that viewer.
    const beforeRing = await page.evaluate(() => {
      const card = document.getElementById("card");
      card.setConfig({
        default_tab: "intercom",
        webcodecs: {intercom_primary: true, surveillance_primary: true},
        surveillance: {include: ["camera.parking_6048", "camera.dvor_1"]},
      });
      const base = window.__webcodecs.sockets.length;
      card.shadowRoot.querySelector("[data-intercom-camera-toggle]").click();
      return base;
    });
    await page.waitForFunction(base => window.__webcodecs.sockets.length === base + 1, beforeRing);
    await page.waitForFunction(base => window.__webcodecs.sockets[base].sent.length === 1, beforeRing);
    const handoff = await page.evaluate(base => {
      const card = document.getElementById("card");
      const oldViewer = card._intercomViewerElement;
      const legacy = window.__webcodecs.legacyMounts;
      const update = (attached) => {
        card.hass = {...card._hass, states: {...card._hass.states,
          "sensor.comelit_call_state": {
            state: "ringing", attributes: {
              panel: "entrance", event_id: "p136-synthetic-ring",
              media_attached: attached,
            },
          },
        }};
      };
      update(false);
      const waiting = card.shadowRoot.querySelector("[data-intercom-camera-toggle]").disabled;
      // Simulate a delayed event from the already-disconnected old viewer.
      oldViewer.dispatchEvent(new CustomEvent("comelit-webcodecs-terminal", {
        detail: {reason: "source_open_failed"},
      }));
      update(true);
      const button = card.shadowRoot.querySelector("[data-intercom-camera-toggle]");
      const result = {
        waiting,
        open: card._intercomViewerOpen,
        oldClosed: window.__webcodecs.sockets[base].readyState === WebSocket.CLOSED,
        buttonEnabled: !button.disabled,
        buttonText: button.textContent.trim(),
        sockets: window.__webcodecs.sockets.length,
        legacyUnchanged: window.__webcodecs.legacyMounts === legacy,
      };
      button.click();
      window.__p136RepeatState = () => update(true);
      return result;
    }, beforeRing);
    assert.deepEqual(handoff, {
      waiting: true, open: false, oldClosed: true, buttonEnabled: true,
      buttonText: "Показать камеру", sockets: beforeRing + 1, legacyUnchanged: true,
    });
    await page.waitForFunction(base => window.__webcodecs.sockets.length === base + 2, beforeRing);
    await page.waitForFunction(base => window.__webcodecs.sockets[base + 1].sent.length === 1, beforeRing);
    assert.equal(await page.evaluate(() => {
      const card = document.getElementById("card");
      const viewer = card._intercomViewerElement;
      window.__p136RepeatState();
      return card._intercomViewerOpen && viewer === card._intercomViewerElement && viewer.isConnected;
    }), true);
    assert.equal(await page.evaluate(() => window.__webcodecs.sockets.length), beforeRing + 2);
    await page.evaluate(() => {
      document.getElementById("card").shadowRoot.querySelector("[data-intercom-camera-toggle]").click();
    });
    await page.waitForFunction(base => window.__webcodecs.sockets[base + 1].readyState === WebSocket.CLOSED, beforeRing);
    console.log("P136_RING_EXPLICIT_REOPEN_BROWSER=PASS");
'''
    return once(s, '    console.log("webcodecs mock canary: PASS");',
                addition + '\n    console.log("webcodecs mock canary: PASS");')

def patch_manifest(s):
    return once(s, '"version": "1.7.32b36"', '"version": "1.7.32b37"')

PATCHES = {
    CONTROLLER: patch_controller,
    CARD: patch_card,
    TEST: patch_controller_tests,
    GATE: patch_gate_tests,
    BROWSER: patch_browser,
    MANIFEST: patch_manifest,
}

def main():
    need(os.getuid() != 0 and Path.home() == Path("/home/hermes"), "WRONG_OPERATOR")
    board_guard()
    need(OLD.resolve() == OLD and OLD.is_dir(), "SOURCE_PATH")
    identity(OLD, PARENT, PARENT_TREE)
    git(OLD, "merge-base", "--is-ancestor", BASE, PARENT)
    for path, blob in PREIMAGE.items():
        need(git(OLD, "rev-parse", PARENT + ":" + path) == blob, "PREIMAGE:" + path)
        need(git(OLD, "hash-object", str(OLD / path)) == blob, "FILE_DRIFT:" + path)
    need(DEPS.is_dir(), "BROWSER_DEPS")
    WORK.mkdir(mode=0o700, exist_ok=True)
    need(WORK.resolve() == WORK and WORK.stat().st_uid == os.getuid(), "WORK_ROOT")
    run = Path(tempfile.mkdtemp(prefix="p136-viewer.", dir=WORK))
    candidate = run / "src"
    say("QUALIFICATION_DIR=" + str(run))
    subprocess.run(["git", "clone", "--no-hardlinks", "--no-checkout", "--", str(OLD), str(candidate)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
    git(candidate, "checkout", "--detach", PARENT)
    git(candidate, "remote", "remove", "origin")
    need(not (candidate / ".git/objects/info/alternates").exists(), "ALTERNATES")
    identity(candidate, PARENT, PARENT_TREE)
    # Prepare all replacements in memory first; an anchor failure never
    # leaves a half-edited candidate or modifies the frozen source.
    patched = {}
    for path, change in PATCHES.items():
        before = (candidate / path).read_text(encoding="utf-8")
        after = change(before)
        need(after != before, "EMPTY_PATCH:" + path)
        if path.endswith(".py"):
            ast.parse(after, filename=path)
        patched[path] = after
    for path, data in patched.items():
        (candidate / path).write_text(data, encoding="utf-8")
    git(candidate, "diff", "--check")
    need(set(git(candidate, "diff", "--name-only").splitlines()) == set(PATCHES), "CHANGE_SCOPE")
    git(candidate, "add", "--", *PATCHES)
    tree = git(candidate, "write-tree")
    commit = git(candidate, "commit-tree", tree, "-p", PARENT, "-m",
                 "P136: separate viewer lifecycle from Ring media and explicit attached reopen")
    git(candidate, "checkout", "--detach", commit)
    identity(candidate, commit, tree)
    need(git(candidate, "rev-parse", commit + "^") == PARENT, "PARENT_DRIFT")
    git(candidate, "diff", "--check", BASE, commit)
    say("BASE=" + BASE)
    say("PARENT=" + PARENT)
    say("CANDIDATE=" + commit)
    say("TREE=" + tree)
    say("CHANGED_FILES=" + str(len(PATCHES)))
    say("NATIVE_REBUILT=NO")
    say("IMPLEMENTATION_SCOPE=VIEWER_RING_SEPARATION_AND_UI")
    say("NATIVE_ROTATION=UNCHANGED")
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
