pct exec 122 -- bash -s <<'P135'
set -euo pipefail
WORK=/var/tmp/comelit-p135-local-20261210
IMAGE=sha256:27dfc103472981531d590a4e830acf804d4cd7afbba7d14b05f4c35ac783c242
runuser -u hermes -- bash -s <<'EDIT'
set -euo pipefail
umask 077
export GIT_OPTIONAL_LOCKS=0 GIT_TERMINAL_PROMPT=0
SRC=/var/tmp/p134-qualification.mo8R2v/src
WORK=/var/tmp/comelit-p135-local-20261210
B35=bd3acfe7dc245b4deab23010e3a6692bfb92fcad
TREE=6a8c2b98e53181632f30a6d24c8b65f1b0f57172
python3 -I - <<'PY'
import json, pathlib, sqlite3
h = pathlib.Path.home()/'.hermes'
b = 'dev-native-comelit'
def need(ok, reason):
    if not ok:
        raise SystemExit('P135_BLOCKED='+reason)
need(not (h/'ESTOP').exists(), 'ESTOP')
p = h/'dev-v2/publication'/b/'state.json'
d = json.loads(p.read_text())
need(d.get('board') == b and d.get('state') == 'OPEN' and d.get('pending') is None, 'PUBLICATION')
db = h/'kanban-native-auto/kanban/boards'/b/'kanban.db'
with sqlite3.connect(db.as_uri()+'?mode=ro', uri=True, timeout=2) as c:
    c.execute('PRAGMA query_only=ON')
    c.execute('BEGIN')
    need(c.execute("SELECT count(*) FROM tasks WHERE status='running' OR (claim_lock IS NOT NULL AND claim_lock != '')").fetchone()[0] == 0, 'ACTIVE_TASK')
    need(c.execute('SELECT count(*) FROM task_runs WHERE ended_at IS NULL').fetchone()[0] == 0, 'OPEN_RUNS')
    scheduled = {r[0] for r in c.execute("SELECT id FROM tasks WHERE status='scheduled'")}
    need(scheduled == set('t_00a9c4ce t_1f50ee2f t_3d9b1e31 t_43006967 t_6fddd3b7 t_83171381 t_90b46044 t_cd200316 t_ec7c95fe t_ef238efe t_fe75b5a3'.split()), 'BOARD_DRIFT')
print('LOCAL_CHANGE_GUARD=PASS')
PY
if pgrep -u "$(id -u)" -x codex >/dev/null; then
  echo P135_BLOCKED=COMPETING_CODEX; exit 1
fi
test "$(git -C "$SRC" rev-parse HEAD)" = "$B35"
test "$(git -C "$SRC" rev-parse HEAD^{tree})" = "$TREE"
if [[ ! -e "$WORK" ]]; then
  mkdir -m 700 "$WORK"
  git clone --no-hardlinks --no-checkout "$SRC" "$WORK/src" >"$WORK/clone.log" 2>&1
  git -C "$WORK/src" checkout -b p135-b36-local "$B35" >>"$WORK/clone.log" 2>&1
  git -C "$WORK/src" remote remove origin
fi
test ! -L "$WORK"
test ! -L "$WORK/src"
test -d "$WORK/src/.git"
cd "$WORK/src"
test "$(git rev-parse --show-toplevel)" = "$WORK/src"
test "$(git rev-parse HEAD)" = "$B35"
test "$(git rev-parse HEAD^{tree})" = "$TREE"
test "$(git rev-parse --is-shallow-repository)" = false
test ! -e .git/objects/info/alternates
test -z "$(git remote)"
test -z "$(git status --porcelain --untracked-files=all)"
python3 -I - <<'PY'
import pathlib, subprocess
runtime = pathlib.Path('custom_components/comelit/runtime.py')
tests = pathlib.Path('safety-poc/tests/test_call_state_sensor.py')
for p, sha in [(runtime, '8688711deadad2a13404edf23d07c67761c4e671'), (tests, 'f55fdc91685aa97e8e1e83d3ac929690c5aeed11')]:
    assert subprocess.check_output(['git', 'hash-object', str(p)], text=True).strip() == sha, f'Unexpected blob: {p}'
old = '''            snapshot = self._call_state_tracker().snapshot()
            if snapshot.event_id != event_id:
                return
            # Feed the actual 120-second boundary to the bounded shadow model.
            # This has no production effect: the shadow emit gate is hard-off.
            shadow_hook = getattr(self, "_shadow_hook", None)
            if shadow_hook is not None:
                shadow_hook.note_watchdog_boundary_crossed()
            if self._call_state_tracker().fail_active("call_state_timeout"):
                self._attached_call_handoff = False
                _LOGGER.warning(
                    "Comelit call-state watchdog expired after %ss; "
                    "remote release was not observed",
                    int(_CALL_STATE_TIMEOUT_SECONDS),
                )
                self._notify_status()
'''
new = '''            tracker = self._call_state_tracker()
            snapshot = tracker.snapshot()
            if snapshot.event_id != event_id or not tracker.active:
                return
            # A local observation deadline is neither a call terminal nor
            # evidence of transport failure. Keep the active call and media
            # ownership unchanged until an attributed lifecycle event.
            shadow_hook = getattr(self, "_shadow_hook", None)
            if shadow_hook is not None:
                shadow_hook.note_watchdog_boundary_crossed()
            _LOGGER.warning(
                "Comelit call-state watchdog reached %ss; "
                "remote release was not observed; call state unchanged",
                int(_CALL_STATE_TIMEOUT_SECONDS),
            )
'''
anchor = '    def test_media_close_does_not_end_call_state(self) -> None:\n'
addition = '''    def test_watchdog_is_diagnostic_for_current_active_call(self) -> None:
        import asyncio
        import types
        from unittest.mock import Mock, patch

        tools = str(ROOT / "tests" / "miniapp" / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        from optionf_pr1a_replay import _load_component_module

        runtime = _load_component_module(str(ROOT), "runtime")

        async def run():
            hass = types.SimpleNamespace()
            entry = types.SimpleNamespace(
                async_create_background_task=lambda hass, coro, name: asyncio.create_task(coro)
            )
            instance = runtime.ComelitRingRuntime(
                hass, None, entry=entry, device_uuid="", vip_token="", oauth=None
            )
            tracker = instance._call_state_tracker()
            tracker.begin(panel="entrance", event_id="watchdog-old", started_at="t0")
            instance._attached_media_open.set()
            instance._attached_media_busy.set()
            instance._attached_call_handoff = True
            boundary = Mock()
            with patch.object(runtime, "_CALL_STATE_TIMEOUT_SECONDS", 0), \\
                    patch.object(instance, "_shadow_hook", types.SimpleNamespace(
                        note_watchdog_boundary_crossed=boundary)), \\
                    patch.object(instance, "_notify_status") as notify:
                before = instance.call_status()
                with self.assertLogs(runtime._LOGGER, level="WARNING") as log:
                    instance._schedule_call_state_timeout("watchdog-old")
                    task = instance._call_state_timeout_task
                    await task
                self.assertIn("call state unchanged", " ".join(log.output))
                self.assertEqual(instance.call_status(), before)
                self.assertEqual(tracker.state, CALL_STATE_RINGING)
                self.assertTrue(instance.attached_media_busy)
                self.assertTrue(instance.attached_call_handoff)
                self.assertIsNone(instance._call_state_timeout_task)
                boundary.assert_called_once_with()
                notify.assert_not_called()

                # The old event cannot affect a new call or consume its watchdog.
                tracker.begin(panel="entrance", event_id="watchdog-new", started_at="t1")
                before = instance.call_status()
                await instance._async_expire_call_state("watchdog-old")
                self.assertEqual(instance.call_status(), before)
                boundary.assert_called_once_with()
                notify.assert_not_called()

                # A terminal event can still end a call after the watchdog.
                self.assertTrue(tracker.remote_release())
                self.assertEqual(tracker.state, CALL_STATE_IDLE)

                # Actual loss, unlike elapsed time, still produces error.
                tracker.begin(panel="entrance", event_id="watchdog-loss", started_at="t2")
                self.assertTrue(tracker.fail_active("listener_failure"))
                await instance._async_expire_call_state("watchdog-loss")
                self.assertEqual(tracker.state, CALL_STATE_ERROR)
                self.assertEqual(tracker.snapshot().last_error, "listener_failure")
                boundary.assert_called_once_with()
                self.assertTrue(tracker.remote_release())
                self.assertEqual(tracker.state, CALL_STATE_IDLE)

        asyncio.run(run())

'''
a, b = runtime.read_text(), tests.read_text()
assert a.count(old) == 1 and b.count(anchor) == 1
changes = {runtime: a.replace(old,new,1), tests: b.replace(anchor,addition+anchor,1)}
for p, s in changes.items():
    compile(s, str(p), 'exec')
for p, s in changes.items():
    p.write_text(s)
print('P135_WATCHDOG_EDIT=PASS')
PY
git diff --check
git diff --stat
printf 'WORK=%s\n' "$WORK"
EDIT

# Focused test only, using the existing immutable offline qualification image.
# No network, no credentials, no HA mount, no Docker socket in test container.
if [[ "$(docker image inspect --format '{{.Id}}' "$IMAGE" 2>/dev/null || true)" != "$IMAGE" ]]; then
  echo FOCUSED_TEST=BLOCKED_IMAGE_UNAVAILABLE
  exit 2
fi
set +e
docker run --rm --pull never --network none --read-only \
  --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,size=64m \
  --user "$(id -u hermes):$(id -g hermes)" --env HOME=/tmp \
  --mount "type=bind,src=$WORK/src,dst=/repo,readonly" -w /repo \
  --entrypoint python3.12 "$IMAGE" -B safety-poc/tests/test_call_state_sensor.py -v \
  >"$WORK/p135-watchdog-focused.log" 2>&1
RC=$?
set -e
printf 'FOCUSED_EXIT_CODE=%s\n' "$RC"
sha256sum "$WORK/p135-watchdog-focused.log"
tail -n 40 "$WORK/p135-watchdog-focused.log"
echo P135_STATUS=PARTIAL_WORKTREE_NOT_QUALIFIED
exit "$RC"
P135
