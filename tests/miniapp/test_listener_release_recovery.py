from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import time
import types


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "miniapp" / "tools"))
from optionf_pr1a_replay import _load_component_module


class _Entry:
    def __init__(self) -> None:
        self.tasks: list[asyncio.Task[None]] = []

    def async_create_background_task(self, hass, coro, name):
        task = asyncio.create_task(coro, name=name)
        self.tasks.append(task)
        return task


class _Runtime:
    def __init__(self, outcomes: list[str | None]) -> None:
        self.outcomes = list(outcomes)
        self.running = False
        self.listener_ready = False
        self.attached_media_busy = False
        self.last_error: str | None = None
        self.start_calls = 0
        self.stop_calls = 0
        self.concurrent = 0
        self.max_concurrent = 0

    async def async_start(self) -> None:
        self.start_calls += 1
        self.running = True
        self.listener_ready = False
        self.concurrent += 1
        self.max_concurrent = max(self.max_concurrent, self.concurrent)

    async def async_wait_ready(self, timeout: float) -> bool:
        outcome = self.outcomes.pop(0)
        if outcome is None:
            self.last_error = None
            self.listener_ready = True
            return True
        self.last_error = outcome
        self.running = False
        self.listener_ready = False
        self.concurrent = max(0, self.concurrent - 1)
        return False

    async def async_stop(self) -> None:
        self.stop_calls += 1
        self.running = False
        self.listener_ready = False
        self.concurrent = 0

    def status(self) -> dict[str, object]:
        return {
            "running": self.running,
            "listener_ready": self.listener_ready,
            "attached_media_busy": self.attached_media_busy,
            "last_error": self.last_error,
        }


def _module():
    module = _load_component_module(str(ROOT), "supervisor")
    module.RECONNECT_INITIAL_DELAY_SECONDS = 0
    module.RECONNECT_MAX_DELAY_SECONDS = 0
    module.MEDIA_RELEASE_RECOVERY_DEADLINE_SECONDS = 30
    return module


async def _paused_supervisor(outcomes: list[str | None]):
    module = _module()
    runtime = _Runtime(outcomes)
    supervisor = module.ComelitRuntimeSupervisor(
        object(), runtime, entry=_Entry()
    )
    supervisor._media_paused = True
    supervisor._state = module.LISTENER_STATE_PAUSED_MEDIA
    return module, runtime, supervisor


async def _confirm(supervisor, **overrides) -> None:
    values = {
        "phase": "stopping",
        "transport_active": False,
        "leases_empty": True,
        "teardown_confirmed": True,
    }
    values.update(overrides)
    await supervisor.async_confirm_media_owner_released(**values)
























def test_native_stop_after_kill_is_hard_bounded() -> None:
    async def run() -> None:
        module = _load_component_module(str(ROOT), "runtime")
        module._NATIVE_STOP_FLUSH_SECONDS = 0.01
        module._NATIVE_STOP_TERMINATE_SECONDS = 0.01
        module._NATIVE_STOP_KILL_SECONDS = 0.05
        module._touch_stop = lambda: None

        class HungProcess:
            pid = 424242
            returncode = None

            def __init__(self) -> None:
                self.killed = False

            def terminate(self) -> None:
                return None

            def kill(self) -> None:
                self.killed = True

            async def wait(self):
                await asyncio.sleep(30)
                return 0

        class Hass:
            async def async_add_executor_job(self, func, *args):
                return func(*args)

        class Stub:
            _hass = Hass()

        process = HungProcess()
        started = time.monotonic()
        confirmed = await module.ComelitRingRuntime._async_stop_native_process(
            Stub(), process
        )
        elapsed = time.monotonic() - started

        assert process.killed is True
        assert confirmed is False
        assert elapsed < 0.5, elapsed

    asyncio.run(run())






def test_stop_locked_propagates_external_cancellation() -> None:
    async def run() -> None:
        module = _module()
        supervisor = module.ComelitRuntimeSupervisor(
            object(), _Runtime([]), entry=_Entry()
        )

        async def stubborn() -> None:
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                # Ignores the child cancellation; only a cancellation of the
                # caller itself may end this await.
                await asyncio.sleep(5)

        task = asyncio.create_task(stubborn())
        # Let the task enter its try block so the cancellation is swallowed
        # exactly as intended by this regression scenario.
        await asyncio.sleep(0)
        supervisor._task = task
        timed_out = False
        started = time.monotonic()
        try:
            async with asyncio.timeout(0.1):
                await supervisor._async_stop_locked(module.LISTENER_STATE_ERROR)
        except TimeoutError:
            timed_out = True
        elapsed = time.monotonic() - started

        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

        assert timed_out is True
        assert elapsed < 0.5, elapsed
        assert supervisor._lifecycle_lock.locked() is False

    asyncio.run(run())














def test_media_manager_never_issues_proof_when_teardown_is_unconfirmed() -> None:
    class Listener:
        media_paused = False
        attached_media_busy = False

        def __init__(self) -> None:
            self.proof_calls = 0
            self.resume_calls = 0

        async def async_pause_for_media(self) -> None:
            self.media_paused = True

        async def async_confirm_media_owner_released(self, **proof) -> None:
            self.proof_calls += 1

        async def async_resume_after_media(self) -> None:
            self.resume_calls += 1

    class Transport:
        active = False

        async def async_start(self, panel: str) -> None:
            self.active = True

        async def async_stop(self) -> None:
            raise RuntimeError("stop_not_confirmed")

    async def run() -> None:
        module = _load_component_module(str(ROOT), "media_session")
        listener = Listener()
        manager = module.ComelitMediaSessionManager(listener, Transport())
        await manager.async_acquire(panel="entrance", reason="camera")
        await manager.async_release(reason="camera")
        assert listener.proof_calls == 0
        assert listener.resume_calls == 0
        assert manager.status()["phase"] == "error"

    asyncio.run(run())










class _FakeHass:
    async def async_add_executor_job(self, func, *args):
        try:
            return func(*args)
        except OSError:
            return None


def _runtime_instance():
    module = _load_component_module(str(ROOT), "runtime")
    instance = module.ComelitRingRuntime(
        _FakeHass(),
        object(),
        entry=_Entry(),
        device_uuid="device",
        vip_token="0" * 32,
        oauth=object(),
    )
    return module, instance


class _LiveProcess:
    returncode = None
    pid = 4242


def test_runtime_refuses_second_owner_when_stop_unconfirmed() -> None:
    async def run() -> None:
        module, instance = _runtime_instance()
        live = _LiveProcess()
        instance._process = live
        instance._stop_unconfirmed = True

        try:
            await instance.async_start()
        except module.ComelitRingRuntimeError as exc:
            assert str(exc) == "runtime_previous_owner_unconfirmed"
        else:
            raise AssertionError("runtime admitted a second native owner")

        assert instance._process is live
        assert instance._task is None

    asyncio.run(run())


def test_run_once_retains_process_identity_when_stop_unconfirmed() -> None:
    async def run() -> None:
        module, instance = _runtime_instance()
        live = _LiveProcess()
        instance._process = live

        async def failing_cycle() -> None:
            instance._stop_unconfirmed = True
            raise module.ComelitRingRuntimeError("runtime_stop_not_confirmed")

        instance._async_run_cycle = failing_cycle

        await instance._async_run_once()

        assert instance._process is live
        assert instance._last_error == "runtime_stop_not_confirmed"
        assert instance._stop_unconfirmed is True

    asyncio.run(run())


def test_async_stop_failure_keeps_owner_and_blocks_restart() -> None:
    """The public stop path must retain the owner and close admission."""

    async def run() -> None:
        module, instance = _runtime_instance()
        live = _LiveProcess()
        instance._process = live
        instance._task = None

        async def _not_stopped(process) -> bool:
            return False

        instance._async_stop_native_process = _not_stopped

        try:
            await instance.async_stop()
        except module.ComelitRingRuntimeError as exc:
            assert str(exc) == "runtime_stop_not_confirmed"
        else:
            raise AssertionError("stop unexpectedly succeeded")

        assert instance._process is live
        assert instance._stop_unconfirmed is True

        try:
            await instance.async_start()
        except module.ComelitRingRuntimeError as exc:
            assert str(exc) == "runtime_previous_owner_unconfirmed"
        else:
            raise AssertionError("runtime admitted a second native owner")

        assert instance._task is None

    asyncio.run(run())


def test_confirmed_remote_release_clears_attached_media_open() -> None:
    """A released call must not keep the attached media channel selectable."""

    class _Stdout:
        def __init__(self, lines):
            self._lines = list(lines)

        async def readline(self):
            if not self._lines:
                return b""
            return (self._lines.pop(0) + "\n").encode()

    class _Process:
        def __init__(self, lines):
            self.stdout = _Stdout(lines)

    async def run() -> None:
        _module, instance = _runtime_instance()
        instance._attached_media_open.set()
        instance._attached_media_busy.set()
        instance._attached_media_closed.clear()
        instance._listener_ready.set()
        await instance._async_read_output(
            _Process(["R37_REMOTE_RELEASE_OBSERVED=true"])
        )
        assert instance.attached_media_open is False
        # Exclusivity is kept: the busy gate is released only by the native
        # CLOSED marker, never by a release assumption.
        assert instance.attached_media_busy is True

    asyncio.run(run())


def test_release_during_a_live_call_latches_the_attached_handoff() -> None:
    class _Stdout:
        def __init__(self, lines):
            self._lines = list(lines)

        async def readline(self):
            if not self._lines:
                return b""
            return (self._lines.pop(0) + "\n").encode()

    class _Process:
        def __init__(self, lines):
            self.stdout = _Stdout(lines)

    async def run() -> None:
        _module, instance = _runtime_instance()
        instance._call_state_tracker().begin(
            panel="entrance",
            event_id="event-1",
            started_at="2026-11-19T20:00:00+00:00",
        )
        await instance._async_read_output(
            _Process(["R37_REMOTE_RELEASE_OBSERVED=true"])
        )
        assert instance.attached_call_handoff is True

        # A fresh call-bound channel belongs to a new call.
        await instance._async_read_output(
            _Process(["R42_ATTACHED_MEDIA_ACTIVE=true"])
        )
        assert instance.attached_call_handoff is False

    asyncio.run(run())


def test_a_duplicate_ring_does_not_clear_the_handoff_latch() -> None:
    """A repeated ring batch of the same call must keep an in-flight hand-off."""

    class _Stdout:
        def __init__(self, lines):
            self._lines = list(lines)

        async def readline(self):
            if not self._lines:
                return b""
            return (self._lines.pop(0) + "\n").encode()

    class _Process:
        def __init__(self, lines):
            self.stdout = _Stdout(lines)

    async def run() -> None:
        _module, instance = _runtime_instance()
        instance._hass.bus = types.SimpleNamespace(async_fire=lambda *a, **k: None)
        instance._call_state_tracker().begin(
            panel="entrance",
            event_id="event-1",
            started_at="2026-11-19T20:00:00+00:00",
        )
        await instance._async_read_output(
            _Process(["R37_REMOTE_RELEASE_OBSERVED=true"])
        )
        assert instance.attached_call_handoff is True

        # The same call can publish another ring batch; it is not a new call.
        await instance._async_emit_ring_event(
            {
                "direction": "inbound",
                "kind": "CALL_INIT",
                "door": "entrance",
                "source": "00000643",
            }
        )
        assert instance.attached_call_handoff is True

    asyncio.run(run())
