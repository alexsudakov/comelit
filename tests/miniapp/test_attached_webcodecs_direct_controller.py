from __future__ import annotations

import asyncio
import importlib
import importlib.util
from pathlib import Path
import sys
import types

import pytest


_HELPER_PATH = Path(__file__).with_name("test_controller_runtime.py")
_HELPER_NAME = "comelit_test_controller_runtime_shared"
_spec = importlib.util.spec_from_file_location(_HELPER_NAME, _HELPER_PATH)
assert _spec is not None and _spec.loader is not None
base = importlib.util.module_from_spec(_spec)
sys.modules[_HELPER_NAME] = base
_spec.loader.exec_module(base)


def _fixed_controller():
    controller, hass = base._controller(surveillance_label="Outside")
    return controller, hass, base.attached_controller_mod


async def _join(controller, event_id="ring-1", *, owner=None):
    if owner is None:
        owner = controller.attached_webcodecs_owner(event_id)
    return await controller.acquire_attached_webcodecs_entrance(
        controller.get_webcodecs_camera_target("camera.comelit_entrance"),
        event_id, owner, lambda: True,
    )


def test_direct_attached_webcodecs_does_not_start_ha_stream_before_pyav_consumer():
    controller, hass, _module = _fixed_controller()
    coordinator = base._install_attached_ring_coordinator(hass)
    transport = coordinator.attached_transport
    provider = coordinator.attached_provider
    events = transport.events

    async def run():
        await coordinator.attached_session.async_acquire(
            panel="entrance",
            reason="camera_view",
        )

        activation_started = asyncio.Event()
        pyav_bound = asyncio.Event()

        async def gated_activation(*, owner, still_current):
            assert owner is transport.owner and still_current()
            events.append("activation_waiting_for_pyav")
            activation_started.set()
            await pyav_bound.wait()
            events.append("activate_miniapp_output")
            transport.activate_miniapp_output_calls += 1
            transport.miniapp_sink_active = True

        transport.async_activate_miniapp_output = gated_activation
        lease = await _join(controller)

        await asyncio.wait_for(activation_started.wait(), timeout=1)
        assert lease.local_sdp_path == Path("/run/comelit-attached/miniapp.sdp")
        assert provider.consumers == {}
        assert events == ["activation_waiting_for_pyav"]
        assert coordinator.attached_session.status()["leases"] == {
            "camera_view": 1,
            "miniapp_attached_view": 1,
        }

        # Model PyAV binding UDP 18099. Only then may output activation finish.
        pyav_bound.set()
        await lease.wait_activation()
        assert events == [
            "activation_waiting_for_pyav",
            "activate_miniapp_output",
        ]

        await lease.release()
        assert coordinator.attached_session.status()["leases"] == {
            "camera_view": 1
        }
        assert transport.deactivate_miniapp_output_calls == 1
        assert provider.consumers == {}
        assert provider.release_calls == []

        await coordinator.attached_session.async_release(reason="camera_view")

    asyncio.run(run())


def test_direct_attached_webcodecs_fails_closed_before_activation_when_sdp_not_ready():
    controller, hass, module = _fixed_controller()
    coordinator = base._install_attached_ring_coordinator(hass)
    transport = coordinator.attached_transport

    async def run():
        await coordinator.attached_session.async_acquire(
            panel="entrance",
            reason="camera_view",
        )
        # Starting the attached session marks both SDP files ready; model the
        # failure after that transition, immediately before WebCodecs acquire.
        transport.miniapp_local_sdp_ready = False
        with pytest.raises(
            module.MiniAppOperationError,
            match="attached_webcodecs_bootstrap_not_ready",
        ):
            await _join(controller)
        assert coordinator.attached_session.status()["leases"] == {
            "camera_view": 1
        }
        assert transport.activate_miniapp_output_calls == 0
        assert coordinator.attached_provider.consumers == {}
        await coordinator.attached_session.async_release(reason="camera_view")

    asyncio.run(run())


def test_direct_attached_webcodecs_release_cancels_pending_activation_without_leak():
    controller, hass, _module = _fixed_controller()
    coordinator = base._install_attached_ring_coordinator(hass)
    transport = coordinator.attached_transport

    async def run():
        await coordinator.attached_session.async_acquire(
            panel="entrance",
            reason="camera_view",
        )
        activation_started = asyncio.Event()
        never_ready = asyncio.Event()

        async def pending_activation(*, owner, still_current):
            assert owner is transport.owner and still_current()
            activation_started.set()
            await never_ready.wait()

        transport.async_activate_miniapp_output = pending_activation
        lease = await _join(controller)
        await asyncio.wait_for(activation_started.wait(), timeout=1)
        assert not lease.activation_task.done()

        await lease.release()
        assert lease.activation_task.cancelled()
        assert coordinator.attached_session.status()["leases"] == {
            "camera_view": 1
        }
        assert transport.deactivate_miniapp_output_calls == 1
        assert coordinator.attached_provider.consumers == {}
        await coordinator.attached_session.async_release(reason="camera_view")

    asyncio.run(run())


def test_old_viewer_release_cannot_deactivate_or_release_new_native_owner():
    controller, hass, _ = _fixed_controller()
    coordinator = base._install_attached_ring_coordinator(hass, inbound_call=True)
    session = coordinator.attached_session
    transport = coordinator.attached_transport

    async def run():
        lease_a = await _join(controller)
        await lease_a.wait_activation()
        await session.async_force_stop(reason="call_a_ended", owner=lease_a.native_owner)
        coordinator.active_event_id = "ring-2"
        owner_b = base._bind_attached_call(hass, coordinator, transport)
        await session.async_acquire(panel="entrance", reason="camera_view", owner=owner_b)
        lease_b = await _join(controller, "ring-2")
        await lease_b.wait_activation()

        await lease_a.release()
        assert transport.miniapp_sink_active is True
        assert transport.deactivate_miniapp_output_calls == 0
        assert session.status()["leases"] == {"camera_view": 1, "miniapp_attached_view": 1}
        await lease_b.release()
        assert transport.miniapp_sink_active is False
        assert session.status()["leases"] == {"camera_view": 1}
        assert coordinator.attached_provider.events == [
            "activate_miniapp_output", "activate_miniapp_output"
        ]
        await session.async_release(reason="camera_view", owner=owner_b)

    asyncio.run(run())


def test_public_miniapp_controller_exports_direct_attached_variant():
    source = (base.MINIAPP_ROOT / "__init__.py").read_text(encoding="utf-8")
    assert "from .attached_controller import ComelitMiniAppController" in source


def test_released_call_media_is_not_selectable_contract():
    """Contract invariant: without open call media the source is not selectable.

    The real transport derives ``active`` from the runtime's authoritative
    ``attached_media_open`` flag, which the listener clears on a confirmed
    remote release.  A transport that was started before that release must
    therefore stop being reported as ready, and a lease attempt must fail
    closed instead of reading an idle RTP channel.
    """
    controller, hass, _module = _fixed_controller()
    base._install_attached_ring_coordinator(hass)
    attached = base._attached_media_mod()
    controller_mod = importlib.import_module(
        "custom_components.comelit.miniapp.controller"
    )
    runtime = types.SimpleNamespace(running=True, attached_media_open=True)
    transport = attached.ComelitAttachedRingMediaTransport(runtime)
    transport._active = True
    session = attached.ComelitAttachedRingMediaSession(transport)
    # The fake remote-open channel is owned by an existing incoming call,
    # not by the Mini App. Never make Mini App the first call owner.
    session._panel = "entrance"
    session._leases["camera_view"] = 1
    domain_data = hass.data[controller_mod.DOMAIN]
    domain_data[controller_mod.DATA_ATTACHED_MEDIA_SESSIONS]["entry-1"] = session

    async def run():
        assert session.active is True
        lease = await session.async_acquire(
            panel="entrance", reason="miniapp_attached_view"
        )
        assert lease["leases"] == {
            "camera_view": 1,
            "miniapp_attached_view": 1,
        }

        # Confirmed remote release clears the authoritative flag.
        runtime.attached_media_open = False

        assert session.active is False
        assert controller.attached_webcodecs_owner("ring-1") is None
        with pytest.raises(_module.MiniAppOperationError) as exc:
            await _join(controller)
        assert str(exc.value) == "attached_webcodecs_bootstrap_not_ready"

        await session.async_release(reason="miniapp_attached_view")

    asyncio.run(run())


def test_direct_attached_webcodecs_release_race_cannot_start_new_native_owner():
    """A call may close after readiness, before the join-only lock is taken."""
    controller, hass, module = _fixed_controller()
    coordinator = base._install_attached_ring_coordinator(hass)
    native = coordinator.attached_session
    transport = coordinator.attached_transport

    async def run():
        await native.async_acquire(panel="entrance", reason="camera_view")
        async with native._lock:
            native_release = asyncio.create_task(
                native.async_release(reason="camera_view")
            )
            await asyncio.sleep(0)
            direct_join = asyncio.create_task(
                _join(controller)
            )
            await asyncio.sleep(0)
        await native_release
        with pytest.raises(
            module.MiniAppOperationError,
            match="attached_webcodecs_bootstrap_not_ready",
        ):
            await direct_join

    asyncio.run(run())
    assert transport.start_calls == 1
    assert transport.stop_calls == 1
    assert transport.activate_miniapp_output_calls == 0
    assert coordinator.attached_provider.consumers == {}
    assert native.status()["leases"] == {}


def test_miniapp_reason_cannot_bootstrap_native_attached_media_even_without_flag():
    """The invariant is intrinsic to the trusted session, not one caller."""
    _, hass, _ = _fixed_controller()
    coordinator = base._install_attached_ring_coordinator(hass)
    native = coordinator.attached_session

    async def run():
        with pytest.raises(
            base._attached_media_mod().ComelitAttachedMediaError,
            match="attached_media_not_active",
        ):
            await native.async_acquire(
                panel="entrance", reason="miniapp_attached_view"
            )

    asyncio.run(run())
    assert coordinator.attached_transport.start_calls == 0
    assert coordinator.attached_transport.stop_calls == 0
    assert native.status()["leases"] == {}


def test_decoder_seed_is_scoped_to_activated_current_lease():
    controller, hass, _module = _fixed_controller()
    coordinator = base._install_attached_ring_coordinator(hass, inbound_call=True)
    transport = coordinator.attached_transport
    reads = []
    def read_seed(*, owner):
        reads.append(owner)
        return b"seed" if transport.owner is owner and transport.active else None
    transport.miniapp_decoder_seed = read_seed

    async def run():
        lease_a = await _join(controller)
        assert lease_a.decoder_seed() is None
        await lease_a.wait_activation()
        assert lease_a.decoder_seed() == b"seed"
        await coordinator.attached_session.async_force_stop(reason="call_a_ended", owner=lease_a.native_owner)
        coordinator.active_event_id = "ring-2"
        owner_b = base._bind_attached_call(hass, coordinator, transport)
        await coordinator.attached_session.async_acquire(panel="entrance", reason="camera_view", owner=owner_b)
        lease_b = await _join(controller, "ring-2")
        await lease_b.wait_activation()
        assert lease_a.decoder_seed() is None
        assert lease_b.decoder_seed() == b"seed"
        await lease_b.release()
        assert lease_b.decoder_seed() is None
        await lease_a.release()
        await coordinator.attached_session.async_release(reason="camera_view", owner=owner_b)

    asyncio.run(run())
    assert len(set(map(id, reads))) == 2
