from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
import copy
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
from time import monotonic, time
from typing import TYPE_CHECKING, Any, Protocol

from homeassistant.core import HomeAssistant

try:  # pragma: no cover - import-shape guard around HA internals
    from homeassistant.components.stream import (
        ATTR_SETTINGS,
        ATTR_STREAMS,
        DOMAIN as STREAM_DOMAIN,
        Stream,
    )
    from homeassistant.components.camera import get_dynamic_camera_stream_settings
except Exception:  # pragma: no cover - keeps static tooling importable
    ATTR_SETTINGS = "settings"
    ATTR_STREAMS = "streams"
    STREAM_DOMAIN = "stream"
    Stream = None
    get_dynamic_camera_stream_settings = None

from .const import (
    ATTR_CAMERA_ENTITY,
    ATTR_DOOR,
    ATTR_DURATION_ACTUAL_SECONDS,
    ATTR_DURATION_TARGET_SECONDS,
    ATTR_EVENT_ID,
    ATTR_RECORDING_PATH,
    ATTR_SEQUENCE,
    ATTR_SNAPSHOT_PATH,
    ATTR_STATE,
    ATTR_TIMESTAMP,
    DOOR_ENTRANCE,
    ENTRANCE_CAMERA_ENTITY_ID,
    EVENT_RECORDING_COMPLETE,
    EVENT_SNAPSHOT_UPDATED,
    RECORDING_STATE_COMPLETED,
    RECORDING_STATE_FAILED,
    RECORDING_STATE_TRUNCATED,
    RECORDING_TARGET_SECONDS,
    RECORDING_EXTENDED_TARGET_SECONDS,
    RECORDING_EXTENDED_MAX_VIDEO_SECONDS,
    RECORDING_FINALIZE_GRACE_SECONDS,
    RECORDING_OUTPUT_FINALIZE_SECONDS,
    RECORDING_RELEASE_CLASSIFICATION_GRACE_SECONDS,
    RING_MEDIA_HARD_LIMIT_SECONDS,
    SNAPSHOT_REFRESH_TARGET_SECONDS,
)
from .media_session import ComelitMediaSessionError
from .ring_audio import (RingAudioCapture, StagedRingAudio, stage_ring_audio,
                         validate_extended_video_bound)
if TYPE_CHECKING:
    from .runtime import NativeMediaReservation

_LOGGER = logging.getLogger(__name__)

_SAFE_EVENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_SAFE_STREAM_CONSUMER = re.compile(r"^[a-z0-9_]{1,64}$")
_RING_MEDIA_REASON = "ring_media"
_RECORDER_PROVIDER = "recorder"
_JPEG_SOI = b"\xff\xd8"
_JPEG_EOI = b"\xff\xd9"
RING_END_REMOTE_CLOSED = "remote_closed"
RING_END_VIEWER_CLOSED = "viewer_closed"
RING_END_VIEWER_LEASE_EXPIRED = "viewer_lease_expired"
RING_END_HARD_LIMIT = "hard_limit"
RING_END_SHUTDOWN = "shutdown"
RING_END_MEDIA_ERROR = "media_error"
_REQUEST_STOP_REASONS = frozenset(
    {
        RING_END_REMOTE_CLOSED,
        RING_END_VIEWER_CLOSED,
        RING_END_VIEWER_LEASE_EXPIRED,
        RING_END_HARD_LIMIT,
        RING_END_SHUTDOWN,
        RING_END_MEDIA_ERROR,
    }
)


class MediaSession(Protocol):
    @property
    def active(self) -> bool: ...

    async def async_acquire(
        self,
        *,
        panel: str,
        reason: str,
    ) -> dict[str, object]: ...

    async def async_release(self, *, reason: str) -> dict[str, object]: ...


class SnapshotProvider(Protocol):
    async def async_capture_jpeg(self) -> bytes | None: ...


class RecordingProvider(Protocol):
    async def async_record_mp4(
        self,
        path: Path,
        *,
        target_seconds: int,
        stop_event: asyncio.Event,
        owner: NativeMediaReservation | None = None,
    ) -> str: ...


TaskFactory = Callable[
    [Coroutine[Any, Any, None], str],
    asyncio.Task[None],
]
@dataclass(frozen=True)
class RingMediaPaths:
    root: Path
    snapshot_path: Path
    recording_path: Path


def _default_task_factory(
    coro: Coroutine[Any, Any, None],
    name: str,
) -> asyncio.Task[None]:
    return asyncio.create_task(coro, name=name)


def safe_ring_media_paths(media_root: Path, event_id: str) -> RingMediaPaths:
    """Return stable per-event paths derived only from a safe event id."""
    if not _SAFE_EVENT_ID.fullmatch(event_id) or ".." in event_id:
        raise ValueError("unsafe_event_id")
    root = media_root / "comelit" / "rings" / event_id
    return RingMediaPaths(
        root=root,
        snapshot_path=root / "latest.jpg",
        recording_path=root / "recording.mp4",
    )


def _is_decodable_jpeg(data: bytes | None) -> bool:
    return (
        isinstance(data, bytes)
        and len(data) >= 4
        and data.startswith(_JPEG_SOI)
        and data.endswith(_JPEG_EOI)
    )


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _timestamp() -> str:
    return datetime.now(UTC).isoformat()


class HAStreamMediaProvider:
    """Capture snapshots and recordings from the active local HA Stream path."""

    def __init__(
        self,
        hass: HomeAssistant,
        manager: MediaSession,
        transport: Any,
        *,
        camera_entity: str = ENTRANCE_CAMERA_ENTITY_ID,
        local_sdp_path_attr: str = "local_sdp_path",
        local_sdp_ready_attr: str = "local_sdp_ready",
        stream_label: str | None = None,
        record_visitor_audio: Callable[[], bool] | None = None,
        record_visitor_audio_revision: Callable[[], object] | None = None,
        record_visitor_audio_full_clip: Callable[[], bool] | None = None,
        record_visitor_audio_extended_clip: Callable[[], bool] | None = None,
    ) -> None:
        self._hass = hass
        self._manager = manager
        self._transport = transport
        self._camera_entity = camera_entity
        self._local_sdp_path_attr = local_sdp_path_attr
        self._local_sdp_ready_attr = local_sdp_ready_attr
        self._stream_label = stream_label or camera_entity
        self._record_visitor_audio = record_visitor_audio
        self._record_visitor_audio_revision = record_visitor_audio_revision
        self._record_visitor_audio_full_clip = record_visitor_audio_full_clip
        self._record_visitor_audio_extended_clip = record_visitor_audio_extended_clip
        self._stream: Any | None = None
        self._create_stream_lock: asyncio.Lock | None = None
        self._consumer_lock = asyncio.Lock()
        self._consumers: dict[str, int] = {}
        self.last_failure_reason: str | None = None
        self.last_recording_finished_at: float | None = None
        self.last_completed_video_path: Path | None = None
        self.last_recording_ended_normally = False
        self._extended_publication_guard: Callable[[], bool] | None = None
        self._extended_publication_identity: tuple[int, int, int] | None = None
        self._extended_finalizers: set[asyncio.Future] = set()

    def extended_delivery_permitted(self, path: Path) -> bool:
        """Recheck exact extended consent at the recording event boundary."""
        guard = self._extended_publication_guard
        if guard is None or self.last_completed_video_path != path:
            return True  # ordinary/default recording or no extended publication
        try:
            if guard():
                return True
        except Exception:
            pass
        # This is our unique generated artifact, not a user file. Suppress
        # delivery and unlink only the identity we actually published.
        try:
            stat = path.stat()
            if (stat.st_ino, stat.st_size, stat.st_mtime_ns) == self._extended_publication_identity:
                path.unlink()
        except OSError:
            _LOGGER.warning("Comelit ring revoked extended output cleanup failed")
        self.last_completed_video_path = None
        self.last_recording_ended_normally = False
        self.last_failure_reason = "extended_recording_consent_revoked"
        return False

    @property
    def stream(self) -> Any | None:
        return self._stream

    @property
    def consumers(self) -> dict[str, int]:
        return dict(self._consumers)

    async def async_acquire_consumer(self, reason: str) -> None:
        if not _SAFE_STREAM_CONSUMER.fullmatch(reason):
            raise ValueError("invalid_stream_consumer_reason")
        async with self._consumer_lock:
            self._consumers[reason] = self._consumers.get(reason, 0) + 1

    async def async_release_consumer(self, reason: str) -> None:
        if not _SAFE_STREAM_CONSUMER.fullmatch(reason):
            raise ValueError("invalid_stream_consumer_reason")
        async with self._consumer_lock:
            count = self._consumers.get(reason, 0)
            if count <= 1:
                self._consumers.pop(reason, None)
            else:
                self._consumers[reason] = count - 1
            if not self._consumers:
                await self._async_close_unlocked()

    async def _async_stream_source(self) -> str | None:
        if not self._manager.active:
            return None
        path = getattr(self._transport, self._local_sdp_path_attr, None)
        if path is None:
            return None
        ready = await self._hass.async_add_executor_job(
            lambda: bool(getattr(self._transport, self._local_sdp_ready_attr, False))
        )
        if not ready:
            return None
        return str(path)

    async def async_get_stream(self) -> Any | None:
        """Return the one shared HA Stream for this upstream RTP transport."""
        return await self._async_create_stream()

    async def _async_create_stream(self) -> Any | None:
        if self._stream is not None:
            return self._stream
        if Stream is None or get_dynamic_camera_stream_settings is None:
            return None
        if not self._create_stream_lock:
            self._create_stream_lock = asyncio.Lock()
        async with self._create_stream_lock:
            if self._stream is not None:
                return self._stream
            source = await self._async_stream_source()
            if source is None:
                return None
            stream = Stream(
                self._hass,
                source,
                pyav_options={"protocol_whitelist": "file,udp,rtp"},
                stream_settings=copy.copy(
                    self._hass.data[STREAM_DOMAIN][ATTR_SETTINGS]
                ),
                dynamic_stream_settings=await get_dynamic_camera_stream_settings(
                    self._hass,
                    self._camera_entity,
                ),
                stream_label=self._stream_label,
            )
            self._hass.data[STREAM_DOMAIN][ATTR_STREAMS].append(stream)
            self._stream = stream
            try:
                _LOGGER.info(
                    "ha_stream_created stream_label=%s source_basename=%s",
                    self._stream_label,
                    Path(source).name,
                )
            except Exception:
                pass
            return stream

    async def async_capture_jpeg(self) -> bytes | None:
        stream = await self._async_create_stream()
        if stream is None:
            return None
        return await stream.async_get_image()

    async def _async_close_unlocked(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is None:
            return
        if hasattr(stream, "stop"):
            await stream.stop()
        stream_domain = self._hass.data.get(STREAM_DOMAIN, {})
        streams = stream_domain.get(ATTR_STREAMS)
        if isinstance(streams, list):
            try:
                streams.remove(stream)
            except ValueError:
                pass

    async def async_dispose(self) -> None:
        """Stop and unregister the provider Stream during config-entry unload."""
        async with self._consumer_lock:
            self._consumers.clear()
            stream = self._stream
            self._stream = None
            if stream is None:
                return
            if hasattr(stream, "stop"):
                await stream.stop()
            stream_domain = self._hass.data.get(STREAM_DOMAIN, {})
            streams = stream_domain.get(ATTR_STREAMS)
            if isinstance(streams, list):
                try:
                    streams.remove(stream)
                except ValueError:
                    pass

    async def async_close(self) -> None:
        """Close only when no named stream consumer still owns the provider."""
        async with self._consumer_lock:
            if self._consumers:
                return
            await self._async_close_unlocked()

    async def _async_record_extended(
        self,
        stream: Any,
        path: Path,
        *,
        target_seconds: int,
        stop_event: asyncio.Event,
        owner: NativeMediaReservation,
        allowed: Callable[[], bool],
        capture: RingAudioCapture | None = None,
        defer_cleanup: Callable[[asyncio.Task], None],
        register_writer: Callable[[asyncio.Task], None] = lambda _: None,
    ) -> str:
        """Drive HA's own RecorderOutput without its initial HLS wait.

        HA 2026.12.3 Stream.async_record adds a recorder, then awaits HLS
        recv even when lookback=0. On short calls that wait can survive
        recorder cleanup. Use its same add_provider/start/RecorderOutput
        calls directly: no HLS prepend/wait or second recording mechanism.
        """
        call_ended = getattr(owner, "call_ended", None)
        if (stop_event.is_set() or owner.inactive.is_set()
                or getattr(self._manager, "owner", None) is not owner
                or (isinstance(call_ended, asyncio.Event) and call_ended.is_set())):
            raise asyncio.CancelledError
        if stream.outputs().get(_RECORDER_PROVIDER) is not None:
            raise RuntimeError("recording_output_busy")
        recorder = stream.add_provider(_RECORDER_PROVIDER, timeout=target_seconds)
        if stream.outputs().get(_RECORDER_PROVIDER) is not recorder:
            raise RuntimeError("recording_output_unverified")
        recorder.video_path = str(path)
        # Bind the provider before yielding to the HLS/snapshot task.
        async def write_video() -> None:
            await stream.start()
            await recorder.async_record()

        task = asyncio.create_task(write_video())
        register_writer(task)
        waiters: set[asyncio.Task] = set()
        deadline = monotonic() + target_seconds
        detached = False
        attempted_finalize = False

        def still_ours() -> bool:
            return (stream.outputs().get(_RECORDER_PROVIDER) is recorder
                    and recorder.video_path == str(path))

        def stop_capture() -> None:
            if capture is not None:
                # The exact old recorder may hold the first segment even
                # after native media becomes inactive. Read only its anchor
                # metadata while still installed, then stop admission now.
                if still_ours():
                    capture.observe_segments(stream, path, final_recorder=recorder)
                capture.close()

        async def detach_and_finish() -> None:
            nonlocal detached, attempted_finalize
            attempted_finalize = True
            stop_capture()
            async with asyncio.timeout(RECORDING_OUTPUT_FINALIZE_SECONDS):
                # Native HA remove_provider removes by name; check exact
                # identity + private path immediately before awaiting it.
                if still_ours():
                    await stream.remove_provider(recorder)
                detached = stream.outputs().get(_RECORDER_PROVIDER) is not recorder
                if not detached:
                    raise RuntimeError("recording_output_detach_failed")
                # HA's worker can have queued the old Segment._async_put
                # before removal. That callback can rearm IdleTimer even on
                # a detached output. Reassert cleanup ONLY on this old
                # detached recorder until the real writer exits. A new
                # recorder/HLS output is never touched by this loop.
                while not task.done():
                    recorder.cleanup()
                    await asyncio.wait({task}, timeout=0.05)
                task.result()

        def consent_current() -> bool:
            try:
                return allowed() is True
            except Exception:
                return False

        try:
            waiters = {asyncio.create_task(stop_event.wait()),
                       asyncio.create_task(owner.inactive.wait())}
            if isinstance(call_ended, asyncio.Event):
                waiters.add(asyncio.create_task(call_ended.wait()))
            while True:
                if stop_event.is_set():
                    raise asyncio.CancelledError
                if not consent_current():
                    reason = "consent_revoked"
                    break
                if isinstance(call_ended, asyncio.Event) and call_ended.is_set():
                    reason = "call_ended"
                    break
                if (owner.inactive.is_set()
                        or getattr(self._manager, "owner", None) is not owner):
                    reason = "owner_inactive"
                    break
                if task.done():
                    reason = "natural"
                    break
                remaining = deadline - monotonic()
                if remaining <= 0:
                    reason = "cap"
                    break
                # Cheap option state only; no polling of media or protocol.
                await asyncio.wait({task, *waiters}, timeout=min(remaining, 0.25),
                                   return_when=asyncio.FIRST_COMPLETED)

            await detach_and_finish()
            if stop_event.is_set():
                raise asyncio.CancelledError
            # A scoped release may arrive during the media-inactive grace.
            # Do not mark an unconfirmed release or consent stop complete.
            if (reason in ("owner_inactive", "natural")
                    and isinstance(call_ended, asyncio.Event) and call_ended.is_set()):
                reason = "call_ended"
            return reason
        finally:
            # Even explicit stop closes RX and detaches the exact recorder.
            # We never publish a result from this cleanup path.
            for waiter in waiters:
                waiter.cancel()
            if waiters:
                await asyncio.gather(*waiters, return_exceptions=True)
            stop_capture()
            if not attempted_finalize:
                try:
                    await detach_and_finish()
                except Exception:
                    _LOGGER.warning("Comelit ring extended recorder cleanup failed")
            if not task.done():
                # Do not cancel HA's writer while an executor may be writing
                # into its private directory. Detach/wait was bounded; keep
                # one private quarantined finalizer and clean only when its
                # actual write task settles. No late callback can publish.
                defer_cleanup(task)
            elif not task.cancelled():
                task.exception()

    async def async_record_mp4(
        self,
        path: Path,
        *,
        target_seconds: int,
        stop_event: asyncio.Event,
        owner: NativeMediaReservation | None = None,
    ) -> str:
        self.last_failure_reason = None
        self.last_recording_finished_at = None
        self.last_completed_video_path = None
        self.last_recording_ended_normally = False
        self._extended_publication_guard = None
        self._extended_publication_identity = None
        config = getattr(self._hass, "config", None)
        is_allowed_path = getattr(config, "is_allowed_path", None)
        if callable(is_allowed_path) and not is_allowed_path(str(path)):
            self.last_failure_reason = "recording_path_not_allowlisted"
            return RECORDING_STATE_FAILED

        stream = await self._async_create_stream()
        if stream is None:
            self.last_failure_reason = "stream_unavailable"
            return RECORDING_STATE_FAILED

        record = getattr(stream, "async_record", None)
        if record is None:
            _LOGGER.warning("HA Stream recording API is unavailable for Comelit MVP recording")
            self.last_failure_reason = "recording_api_unavailable"
            return RECORDING_STATE_FAILED

        capture: RingAudioCapture | None = None
        watcher: asyncio.Task[None] | None = None
        enabled = self._record_visitor_audio
        revision = self._record_visitor_audio_revision
        full_clip_option = self._record_visitor_audio_full_clip
        extended_option = self._record_visitor_audio_extended_clip
        extended_recording = owner is not None and target_seconds == RECORDING_EXTENDED_TARGET_SECONDS
        admitted_revision = None

        def extended_allowed() -> bool:
            try:
                return bool(
                    enabled is not None and enabled()
                    and full_clip_option is not None and full_clip_option() is True
                    and extended_option is not None and extended_option() is True
                    and (revision is None or revision() == admitted_revision)
                )
            except Exception:
                return False

        if extended_recording:
            # A stalled detached writer cannot accumulate unbounded staging
            # tasks. Ordinary default behavior remains available meanwhile.
            if self._extended_finalizers:
                extended_recording = False
            try:
                admitted_revision = revision() if revision is not None else None
            except Exception:
                extended_recording = False
            if not extended_recording or not extended_allowed():
                # Opt-in disappeared between Ring admission and recorder start.
                # Retain only the pre-existing ordinary video duration.
                extended_recording = False
                target_seconds = RECORDING_TARGET_SECONDS

        staged_dir: Path | None = None
        staged_cleanup_deferred = False
        extended_writer: asyncio.Task | None = None
        extended_mux_job: asyncio.Future | None = None
        extended_reason: str | None = None
        record_path = path

        def register_writer(task: asyncio.Task) -> None:
            nonlocal extended_writer
            extended_writer = task

        def cleanup_staging() -> None:
            if staged_dir is not None:
                try:
                    shutil.rmtree(staged_dir)
                except OSError:
                    _LOGGER.warning("Comelit ring extended video staging cleanup failed")

        def defer_staging_cleanup(task: asyncio.Future) -> None:
            nonlocal staged_cleanup_deferred
            if staged_cleanup_deferred:
                return
            staged_cleanup_deferred = True
            self._extended_finalizers.add(task)
            _LOGGER.warning("Comelit ring extended video writer still settling privately")

            def settled(done: asyncio.Future) -> None:
                self._extended_finalizers.discard(done)
                if done.cancelled():
                    # During HA shutdown a canceled task may no longer own
                    # the executor future. Retain the private quarantine,
                    # never delete while a writer might still be running.
                    _LOGGER.warning("Comelit ring canceled writer staging quarantined")
                    return
                done.exception()
                cleanup_staging()

            task.add_done_callback(settled)

        if extended_recording:
            # Do not start RX or a writer if a different existing HA
            # recorder owns the output; default path untouched.
            if stream.outputs().get(_RECORDER_PROVIDER) is not None:
                self.last_failure_reason = "recording_output_busy"
                return RECORDING_STATE_FAILED
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                staged_dir = Path(tempfile.mkdtemp(prefix=".ring-video-", dir=path.parent))
                record_path = staged_dir / "recording.mp4"
                if callable(is_allowed_path) and not is_allowed_path(str(record_path)):
                    cleanup_staging()
                    self.last_failure_reason = "recording_path_not_allowlisted"
                    return RECORDING_STATE_FAILED
            except OSError:
                cleanup_staging()
                self.last_failure_reason = "recording_staging_failed"
                return RECORDING_STATE_FAILED

        try:
            # Only the physical Ring coordinator supplies its exact attached owner.
            # Ordinary HA camera.record, preview and synthetic Ring never subscribe.
            try:
                if enabled is not None and enabled() and owner is not None:
                    if not extended_recording:
                        admitted_revision = revision() if revision is not None else None
                    full_clip = full_clip_option is not None and full_clip_option() is True
                    extended_opt_in = extended_option is not None and extended_option() is True
                    extended_clip = full_clip and extended_opt_in and extended_recording
                    capture = RingAudioCapture(
                        owner,
                        lambda: (getattr(self._manager, "owner", None) is owner
                                 and not stop_event.is_set() and not owner.stopping
                                 and not (getattr(owner, "inactive", None) is not None and owner.inactive.is_set())
                                 and not (extended_recording
                                          and getattr(owner, "call_ended", None) is not None
                                          and owner.call_ended.is_set())),
                        clock=monotonic, wall=time, seconds=target_seconds, full_clip=full_clip,
                        extended_clip=extended_clip,
                        consent=lambda: enabled() and (revision is None or revision() == admitted_revision)
                            and (full_clip_option is None or (full_clip_option() is True) == full_clip)
                            and (extended_option is None or (extended_option() is True) == extended_opt_in),
                    )
                    if capture.start():
                        capture.observe_segments(stream, record_path)
                        watcher = asyncio.create_task(capture.watch_segments(stream, record_path))
                    else:
                        capture.close()
                        capture = None
                        _LOGGER.info("Comelit ring audio outcome=rx_unavailable")
            except Exception:
                if capture is not None:
                    capture.close()
                    capture = None
                _LOGGER.warning("Comelit ring audio outcome=setup_failed")
            try:
                if extended_recording:
                    assert owner is not None
                    extended_reason = await self._async_record_extended(
                        stream, record_path, target_seconds=target_seconds,
                        stop_event=stop_event, owner=owner, allowed=extended_allowed,
                        capture=capture, defer_cleanup=defer_staging_cleanup,
                        register_writer=register_writer,
                    )
                    self.last_recording_finished_at = monotonic()
                    if stop_event.is_set():
                        raise asyncio.CancelledError
                    if extended_reason == "consent_revoked" or not extended_allowed():
                        self.last_failure_reason = "extended_recording_consent_revoked"
                        return RECORDING_STATE_FAILED
                    if record_path.is_file() and record_path.stat().st_size > 0:
                        # HA writes whole segments. Prove a finite presentation
                        # span before publishing; the 10s tail margin is NOT
                        # permission to record additional visitor PCM.
                        within_bound = await self._hass.async_add_executor_job(
                            validate_extended_video_bound, record_path, RECORDING_EXTENDED_MAX_VIDEO_SECONDS)
                        if not within_bound:
                            self.last_failure_reason = "extended_video_bound_unverified"
                            return RECORDING_STATE_FAILED
                        if stop_event.is_set():
                            raise asyncio.CancelledError
                        if not extended_allowed():
                            self.last_failure_reason = "extended_recording_consent_revoked"
                            return RECORDING_STATE_FAILED
                    _LOGGER.info("Comelit ring extended recording ended reason=%s", extended_reason)
                else:
                    await record(str(path), duration=target_seconds, lookback=0)
                    if path.is_file() and path.stat().st_size > 0:
                        self.last_completed_video_path = path
            except Exception:
                self.last_failure_reason = "recorder_exception"
                if path.is_file() and path.stat().st_size > 0:
                    return RECORDING_STATE_TRUNCATED
                return RECORDING_STATE_FAILED
            finally:
                if self.last_recording_finished_at is None:
                    self.last_recording_finished_at = monotonic()
                if capture is not None:
                    capture.video_finished_at = self.last_recording_finished_at
                    try:
                        if not extended_recording:
                            capture.observe_segments(stream, record_path)
                    except Exception:
                        _LOGGER.warning("Comelit ring audio outcome=anchor_observation_failed")
                    finally:
                        capture.close()
                    try:
                        capture.report_observability()
                    except Exception:
                        # Optional statistics must never change recorder outcome.
                        pass
                if watcher is not None:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
            if record_path.is_file() and record_path.stat().st_size > 0:
                if capture is not None and capture.permitted():
                    # Worker only prepares an unpublished, private same-directory
                    # file. Cancellation cannot let an old worker rewrite a file
                    # once recording_complete has been fired.
                    job = None
                    try:
                        job = asyncio.ensure_future(self._hass.async_add_executor_job(
                            stage_ring_audio, record_path, capture))
                        if extended_recording:
                            extended_mux_job = job
                        result = await asyncio.shield(job)
                    except asyncio.CancelledError:
                        def discard_result(done: asyncio.Future) -> None:
                            if not done.cancelled() and done.exception() is None:
                                staged = done.result()
                                if isinstance(staged, StagedRingAudio):
                                    staged.discard()
                        if job is not None:
                            job.add_done_callback(discard_result)
                        raise
                    except Exception:
                        result = "mux_worker_failed"
                    if isinstance(result, StagedRingAudio):
                        # Validate the staged AAC container, including encoder
                        # priming/padding, before replacing the verified raw
                        # private video. Fall back to the raw video on failure.
                        within_mux_bound = True
                        if extended_recording:
                            try:
                                within_mux_bound = await self._hass.async_add_executor_job(
                                    validate_extended_video_bound, result.path,
                                    RECORDING_EXTENDED_MAX_VIDEO_SECONDS)
                            except asyncio.CancelledError:
                                result.discard()
                                raise
                            except Exception:
                                within_mux_bound = False
                        # No await between the current consent check and atomic
                        # rename. The coordinator publishes only after this returns.
                        if not within_mux_bound:
                            result.discard()
                            outcome = "aac_extended_bound_unverified"
                        elif capture.permitted():
                            outcome = result.publish(record_path)
                        else:
                            result.discard()
                            outcome = "disabled"
                    else:
                        outcome = result
                    _LOGGER.info("Comelit ring audio outcome=%s frames=%d", outcome, len(capture.frames))
                if extended_recording:
                    # The extended raw video and optional mux are still private.
                    # Revalidate the exact admission revision immediately before
                    # the single final atomic publication, with no await between.
                    if stop_event.is_set():
                        raise asyncio.CancelledError
                    if not extended_allowed():
                        self.last_failure_reason = "extended_recording_consent_revoked"
                        return RECORDING_STATE_FAILED
                    # Exact final file proof after the optional mux/fallback.
                    if not await self._hass.async_add_executor_job(
                            validate_extended_video_bound, record_path,
                            RECORDING_EXTENDED_MAX_VIDEO_SECONDS):
                        self.last_failure_reason = "extended_video_bound_unverified"
                        return RECORDING_STATE_FAILED
                    if stop_event.is_set():
                        raise asyncio.CancelledError
                    if not extended_allowed():
                        self.last_failure_reason = "extended_recording_consent_revoked"
                        return RECORDING_STATE_FAILED
                    # Media may become inactive slightly before the native
                    # reader sees the release for this exact owner/generation.
                    # RX and the exact recorder have already been closed.
                    # Wait only for classification (never extend capture),
                    # bounded from the actual recording finish; validation
                    # and mux time also consume this grace.
                    call_ended = getattr(owner, "call_ended", None)
                    if (extended_reason in ("owner_inactive", "natural")
                            and isinstance(call_ended, asyncio.Event)):
                        remaining = (self.last_recording_finished_at
                                     + RECORDING_RELEASE_CLASSIFICATION_GRACE_SECONDS
                                     - monotonic())
                        if (not call_ended.is_set() and owner.inactive.is_set()
                                and remaining > 0):
                            waiters = {asyncio.create_task(call_ended.wait()),
                                       asyncio.create_task(stop_event.wait())}
                            try:
                                await asyncio.wait(
                                    waiters, timeout=remaining,
                                    return_when=asyncio.FIRST_COMPLETED)
                            finally:
                                for waiter in waiters:
                                    waiter.cancel()
                                await asyncio.gather(*waiters, return_exceptions=True)
                        if call_ended.is_set():
                            extended_reason = "call_ended"
                    # Explicit stop and consent revision dominate even when
                    # the exact release arrived during classification.
                    if stop_event.is_set():
                        raise asyncio.CancelledError
                    if not extended_allowed():
                        self.last_failure_reason = "extended_recording_consent_revoked"
                        return RECORDING_STATE_FAILED
                    stat = record_path.stat()
                    identity = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
                    os.replace(record_path, path)
                    self.last_completed_video_path = path
                    self._extended_publication_guard = extended_allowed
                    self._extended_publication_identity = identity
                    self.last_recording_ended_normally = extended_reason == "call_ended"
                    _LOGGER.info("Comelit ring extended recording publication reason=%s",
                                 extended_reason)
                return RECORDING_STATE_COMPLETED
            self.last_failure_reason = "recording_file_missing"
            return RECORDING_STATE_FAILED
        finally:
            if not staged_cleanup_deferred:
                # Canceling a caller waiting on an executor future is not
                # proof the executor stopped writing. Its private directory
                # must remain isolated until the shielded work actually ends.
                pending = next((job for job in (extended_mux_job, extended_writer)
                                if job is not None and not job.done()), None)
                if pending is not None:
                    defer_staging_cleanup(pending)
                elif any(job is not None and job.cancelled()
                         for job in (extended_mux_job, extended_writer)):
                    _LOGGER.warning("Comelit ring canceled extended staging quarantined")
                else:
                    cleanup_staging()



class RingMediaCoordinator:
    """Own the bounded snapshot and recording lifecycle for one active ring."""

    def __init__(
        self,
        hass: HomeAssistant,
        manager: MediaSession,
        *,
        snapshot_provider: SnapshotProvider,
        recording_provider: RecordingProvider,
        media_root: Path = Path("/media"),
        camera_entity: str = ENTRANCE_CAMERA_ENTITY_ID,
        snapshot_refresh_seconds: int = SNAPSHOT_REFRESH_TARGET_SECONDS,
        recording_target_seconds: int = RECORDING_TARGET_SECONDS,
        extended_recording_enabled: Callable[[], bool] | None = None,
        remote_close_waiter: Callable[[float], Awaitable[bool]] | None = None,
        hard_limit_seconds: int = RING_MEDIA_HARD_LIMIT_SECONDS,
        task_factory: TaskFactory | None = None,
        monotonic_clock: Callable[[], float] = monotonic,
    ) -> None:
        if snapshot_refresh_seconds <= 0:
            raise ValueError("snapshot_refresh_seconds must be positive")
        if recording_target_seconds <= 0:
            raise ValueError("recording_target_seconds must be positive")
        if hard_limit_seconds <= 0:
            raise ValueError("hard_limit_seconds must be positive")

        self._hass = hass
        self._manager = manager
        self._snapshot_provider = snapshot_provider
        self._recording_provider = recording_provider
        self._media_root = media_root
        self._camera_entity = camera_entity
        self._snapshot_refresh_seconds = snapshot_refresh_seconds
        self._recording_target_seconds = recording_target_seconds
        self._standard_recording_target_seconds = recording_target_seconds
        self._extended_recording_enabled = extended_recording_enabled
        self._extended_for_ring = False
        self._remote_close_waiter = remote_close_waiter
        self._hard_limit_seconds = hard_limit_seconds
        self._task_factory = task_factory or _default_task_factory
        self._monotonic = monotonic_clock
        self._active_event_id: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._stop_reason: str | None = None
        self._stop_requested_monotonic: float | None = None
        self._snapshot_event_count = 0
        self._snapshot_sequence_last = 0
        self._snapshot_first_monotonic: float | None = None
        self._snapshot_last_monotonic: float | None = None
        self._last_snapshot_path: str | None = None
        self._recording_event_count = 0
        self._last_recording_result: dict[str, object] | None = None
        self._ring_end_reason: str | None = None
        self._attach_failure_recorder: Callable[[str | None], None] | None = None

    def set_attach_failure_recorder(
        self,
        recorder: Callable[[str | None], None] | None,
    ) -> None:
        """Bind the bounded media-diagnostics attach-failure recorder.

        The coordinator reports the transport-level failure reason (for
        example ``attached_media_open_not_confirmed``) to the caller-owned
        ``MediaCallDiagnostics``, so a later canary can tell "the native side
        never confirmed the attached media channel" apart from a shim, SDP or
        session failure without inferring it from elapsed time. The recorder
        owns all sanitizing: an unexpected string is dropped there, never
        stored verbatim. A coordinator without a bound recorder behaves
        exactly as before.
        """
        self._attach_failure_recorder = recorder

    @property
    def active_event_id(self) -> str | None:
        return self._active_event_id

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def status(self) -> dict[str, object]:
        average_interval: float | None = None
        if (
            self._snapshot_event_count > 1
            and self._snapshot_first_monotonic is not None
            and self._snapshot_last_monotonic is not None
        ):
            average_interval = round(
                (self._snapshot_last_monotonic - self._snapshot_first_monotonic)
                / (self._snapshot_event_count - 1),
                3,
            )
        return {
            "running": self.running,
            "active_event_id": self._active_event_id,
            "snapshot_event_count": self._snapshot_event_count,
            "snapshot_sequence_last": self._snapshot_sequence_last,
            "snapshot_average_interval_seconds": average_interval,
            "snapshot_path": self._last_snapshot_path,
            "recording_event_count": self._recording_event_count,
            "recording_result": (
                dict(self._last_recording_result)
                if self._last_recording_result is not None
                else None
            ),
            "recording_target_seconds": self._recording_target_seconds,
            "remote_call_lifetime_authoritative": self._remote_close_waiter is not None,
            "ring_media_hard_limit_seconds": self._hard_limit_seconds,
            "ring_end_reason": self._ring_end_reason,
        }

    async def async_start_for_ring(
        self, event: dict[str, object], *, owner: NativeMediaReservation | None = None
    ) -> bool:
        """Start background media work for one entrance ring without blocking listener."""
        if event.get(ATTR_DOOR) != DOOR_ENTRANCE:
            return False
        event_id = event.get(ATTR_EVENT_ID)
        if not isinstance(event_id, str):
            return False
        previous = self._task
        if previous is not None and not previous.done():
            if owner is None:
                return False
            # The native reservation already belongs to this Ring. Allow
            # the preceding local consumers to finish releasing their ports.
            await asyncio.shield(previous)
        if self.running or (owner is not None and owner.stopping):
            return False

        paths = safe_ring_media_paths(self._media_root, event_id)
        # Freeze the explicit duration selection at physical Ring admission.
        # Synthetic/test Rings and installations without the option keep the
        # old target. This changes neither Answer nor call lifetime.
        self._extended_for_ring = False
        if owner is not None and self._extended_recording_enabled is not None:
            try:
                self._extended_for_ring = self._extended_recording_enabled() is True
            except Exception:
                pass
        self._recording_target_seconds = (RECORDING_EXTENDED_TARGET_SECONDS
            if self._extended_for_ring else self._standard_recording_target_seconds)
        self._active_event_id = event_id
        self._snapshot_event_count = 0
        self._snapshot_sequence_last = 0
        self._snapshot_first_monotonic = None
        self._snapshot_last_monotonic = None
        self._last_snapshot_path = str(paths.snapshot_path)
        self._recording_event_count = 0
        self._last_recording_result = None
        self._ring_end_reason = None
        self._stop_event = asyncio.Event()
        self._stop_reason = None
        self._stop_requested_monotonic = None
        self._task = self._task_factory(
            self._async_run_lifecycle(
                event_id=event_id,
                door=DOOR_ENTRANCE,
                paths=paths,
                stop_event=self._stop_event,
                owner=owner,
            ),
            "comelit ring media lifecycle",
        )
        return True

    async def async_request_stop(self, reason: str, *, event_id: str | None = None) -> bool:
        """Request the active Ring media lifecycle to converge on teardown once."""
        if reason not in _REQUEST_STOP_REASONS:
            raise ValueError("invalid_ring_media_stop_reason")
        stop_event = self._stop_event
        if (
            stop_event is None or not self.running
            or (event_id is not None and event_id != self._active_event_id)
        ):
            return False
        if self._stop_reason is None:
            self._stop_reason = reason
            self._stop_requested_monotonic = self._monotonic()
            _LOGGER.info(
                "Comelit ring_media_stop_requested reason=%s viewer_count=- elapsed_ms=0 requested=True",
                reason,
            )
        stop_event.set()
        return True

    async def async_shutdown(self) -> None:
        await self.async_request_stop(RING_END_SHUTDOWN)
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._task = None
        self._stop_event = None
        self._active_event_id = None

    async def _async_wait_for_remote_call_end(
        self,
        *,
        stop_event: asyncio.Event,
        lifecycle_started: float,
        owner: NativeMediaReservation | None = None,
    ) -> str:
        """Wait for authoritative remote close, bounded by the safety ceiling."""
        waiter = self._remote_close_waiter
        if stop_event.is_set():
            return self._stop_reason or RING_END_SHUTDOWN
        if waiter is None and owner is None:
            return "recording_complete"

        remaining = self._hard_limit_seconds - max(
            0.0,
            self._monotonic() - lifecycle_started,
        )
        if remaining <= 0:
            return "hard_limit"

        if owner is not None:
            remote_wait = owner.inactive.wait()
        else:
            assert waiter is not None
            remote_wait = waiter(remaining)
        remote_task = asyncio.create_task(
            remote_wait, name="wait Comelit remote ring media close"
        )
        stop_task = asyncio.create_task(
            stop_event.wait(),
            name="wait Comelit ring media shutdown",
        )
        try:
            done, _ = await asyncio.wait(
                {remote_task, stop_task},
                timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop_task in done and stop_task.result():
                return self._stop_reason or RING_END_SHUTDOWN
            if remote_task in done:
                try:
                    if remote_task.result():
                        if owner is not None and not owner.released:
                            return "media_inactive"
                        self._stop_reason = self._stop_reason or RING_END_REMOTE_CLOSED
                        return "remote_closed"
                    return "remote_close_unconfirmed"
                except Exception:
                    _LOGGER.exception("Comelit remote ring close waiter failed")
                    return "remote_close_unconfirmed"
            return "hard_limit"
        finally:
            for task in (remote_task, stop_task):
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass

    async def _async_run_lifecycle(
        self,
        *,
        event_id: str,
        door: str,
        paths: RingMediaPaths,
        stop_event: asyncio.Event,
        owner: NativeMediaReservation | None,
    ) -> None:
        acquired = False
        stream_consumer_acquired = False
        recording_event_fired = False
        snapshot_task: asyncio.Task[None] | None = None
        recording_task: asyncio.Task[str] | None = None
        stop_task: asyncio.Task[bool] | None = None
        inactive_task: asyncio.Task[bool] | None = None
        lifecycle_started: float | None = None
        recording_state = RECORDING_STATE_FAILED
        recording_started: float | None = None
        recording_actual = 0.0
        recording_failure_reason: str | None = None
        stop_completed_elapsed_ms = 0
        try:
            if owner is None:
                await self._manager.async_acquire(panel=door, reason=_RING_MEDIA_REASON)
            else:
                await self._manager.async_acquire(
                    panel=door, reason=_RING_MEDIA_REASON, owner=owner
                )
            acquired = True
            lifecycle_started = self._monotonic()
            acquire_consumer = getattr(
                self._snapshot_provider, "async_acquire_consumer", None
            )
            if callable(acquire_consumer):
                await acquire_consumer(_RING_MEDIA_REASON)
                stream_consumer_acquired = True
            if not self._extended_for_ring:
                snapshot_task = asyncio.create_task(
                    self._async_snapshot_loop(event_id, door, paths, stop_event)
                )
            recording_started = self._monotonic()
            recording_task = asyncio.create_task(
                self._async_recording(
                    paths,
                    stop_event=stop_event,
                    owner=owner,
                ),
                name="Comelit ring media recording",
            )
            if self._extended_for_ring:
                # Arm the recorder first to capture the first genuine segment
                # where no viewer has already started the shared HA Stream.
                snapshot_task = asyncio.create_task(
                    self._async_snapshot_loop(event_id, door, paths, stop_event)
                )
            stop_task = asyncio.create_task(
                stop_event.wait(),
                name="wait Comelit ring media recording stop",
            )
            recording_waiters = {recording_task, stop_task}
            if owner is not None:
                inactive_task = asyncio.create_task(owner.inactive.wait())
                recording_waiters.add(inactive_task)
            done, _ = await asyncio.wait(
                recording_waiters,
                return_when=asyncio.FIRST_COMPLETED,
            )
            # HA's RecorderOutput finalizes its MP4 on ordinary stream-output
            # cleanup. Immediate task cancellation can discard the entire
            # recording after a late/short Answer. In the explicit extended
            # mode only, allow the *already inactive* owner's exact recording
            # a short bounded grace to finish naturally. No call is kept
            # open, no receiver is created and explicit stop still wins.
            if (self._extended_for_ring and owner is not None and owner.inactive.is_set()
                    and recording_task not in done and not stop_event.is_set()):
                done, _ = await asyncio.wait(
                    {recording_task, stop_task}, timeout=RECORDING_FINALIZE_GRACE_SECONDS,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                _LOGGER.info("Comelit ring extended finalize completed=%s", recording_task in done)
            if recording_task in done:
                try:
                    recording_state = recording_task.result()
                except asyncio.CancelledError:
                    recording_state = await self._async_recording_cancel_state(paths)
                    recording_failure_reason = (
                        None
                        if recording_state in (RECORDING_STATE_COMPLETED, RECORDING_STATE_TRUNCATED)
                        else "recording_cancelled"
                    )
            else:
                recording_task.cancel()
                try:
                    await recording_task
                except asyncio.CancelledError:
                    pass
                recording_state = await self._async_recording_cancel_state(paths)
                recording_failure_reason = (
                    None
                    if recording_state in (RECORDING_STATE_COMPLETED, RECORDING_STATE_TRUNCATED)
                    else "recording_cancelled"
                )
            if not stop_task.done():
                stop_task.cancel()
                try:
                    await stop_task
                except asyncio.CancelledError:
                    pass
            recording_finished = self._monotonic()
            video_finished = getattr(self._recording_provider, "last_recording_finished_at", None)
            if isinstance(video_finished, (float, int)) and recording_started <= video_finished <= recording_finished:
                recording_finished = video_finished
            recording_actual = max(0.0, recording_finished - recording_started)
            if (
                recording_state == RECORDING_STATE_COMPLETED
                and recording_actual < self._recording_target_seconds
                and not (self._extended_for_ring
                         and getattr(self._recording_provider, "last_recording_ended_normally", False))
            ):
                recording_state = RECORDING_STATE_TRUNCATED
            recording_failure_reason = (
                recording_failure_reason or self._recording_failure_reason()
            )

            self._fire_recording_complete(
                event_id,
                door,
                paths,
                recording_state,
                recording_actual,
                reason=recording_failure_reason,
            )
            recording_event_fired = True

            if (self._extended_for_ring and owner is not None
                    and isinstance(getattr(owner, "call_ended", None), asyncio.Event)
                    and owner.call_ended.is_set()):
                self._ring_end_reason = RING_END_REMOTE_CLOSED
            elif owner is not None and owner.inactive.is_set():
                self._ring_end_reason = RING_END_REMOTE_CLOSED if owner.released else "media_inactive"
            elif lifecycle_started is not None:
                self._ring_end_reason = await self._async_wait_for_remote_call_end(
                    stop_event=stop_event,
                    lifecycle_started=lifecycle_started,
                    owner=owner,
                )
            else:
                self._ring_end_reason = "media_start_failed"

            if self._ring_end_reason == RING_END_HARD_LIMIT:
                force_stop = getattr(self._manager, "async_force_stop", None)
                if callable(force_stop):
                    try:
                        if owner is None:
                            await force_stop(reason="ring_media_hard_limit")
                        else:
                            await force_stop(reason="ring_media_hard_limit", owner=owner)
                    except Exception:
                        self._ring_end_reason = "hard_limit_stop_failed"
                        _LOGGER.exception(
                            "Comelit attached Ring hard-limit teardown failed"
                        )
                else:
                    self._ring_end_reason = "hard_limit_stop_unavailable"
                    _LOGGER.error(
                        "Comelit attached Ring hard-limit stop is unavailable"
                    )
            stop_event.set()
        except (ComelitMediaSessionError, RuntimeError, ValueError) as exc:
            recording_state = RECORDING_STATE_FAILED
            recording_failure_reason = "media_start_failed"
            self._ring_end_reason = RING_END_MEDIA_ERROR
            recorder = getattr(self, "_attach_failure_recorder", None)
            if recorder is not None:
                # Sanitized by the recorder's own whitelist; the raw
                # exception text is never published.
                recorder(str(exc))
        except asyncio.CancelledError:
            stop_event.set()
            self._ring_end_reason = RING_END_SHUTDOWN
            recording_state = RECORDING_STATE_TRUNCATED
            if recording_started is not None:
                recording_actual = max(0.0, self._monotonic() - recording_started)
            raise
        except Exception:
            _LOGGER.exception("Comelit ring media lifecycle failed")
            self._ring_end_reason = RING_END_MEDIA_ERROR
            recording_state = RECORDING_STATE_FAILED
            recording_failure_reason = (
                self._recording_failure_reason() or "recorder_exception"
            )
            if recording_started is not None:
                recording_actual = max(0.0, self._monotonic() - recording_started)
        finally:
            stop_event.set()
            remaining = [
                task for task in (recording_task, stop_task, inactive_task)
                if task is not None and not task.done()
            ]
            for task in remaining:
                task.cancel()
            if remaining:
                await asyncio.gather(*remaining, return_exceptions=True)
            if snapshot_task is not None:
                try:
                    await snapshot_task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    _LOGGER.exception("Comelit snapshot loop failed")

            if not recording_event_fired:
                self._fire_recording_complete(
                    event_id,
                    door,
                    paths,
                    recording_state,
                    recording_actual,
                    reason=recording_failure_reason,
                )

            if acquired:
                try:
                    if owner is None:
                        await self._manager.async_release(reason=_RING_MEDIA_REASON)
                    elif owner.inactive.is_set():
                        # An inactive native owner cannot serve its remaining
                        # local leases. Retire only that owner's bridge.
                        await self._manager.async_force_stop(
                            reason="ring_media_owner_inactive", owner=owner
                        )
                    else:
                        await self._manager.async_release(reason=_RING_MEDIA_REASON, owner=owner)
                except Exception:
                    _LOGGER.exception("Comelit ring media release failed")
            if self._stop_requested_monotonic is not None:
                stop_completed_elapsed_ms = max(
                    0,
                    round((self._monotonic() - self._stop_requested_monotonic) * 1000),
                )
            if stream_consumer_acquired:
                release_consumer = getattr(
                    self._snapshot_provider, "async_release_consumer", None
                )
                if callable(release_consumer):
                    try:
                        await release_consumer(_RING_MEDIA_REASON)
                    except Exception:
                        _LOGGER.exception(
                            "Comelit ring media stream-consumer release failed"
                        )
            else:
                close = getattr(self._snapshot_provider, "async_close", None)
                if close is not None:
                    try:
                        await close()
                    except Exception:
                        _LOGGER.exception("Comelit ring media stream cleanup failed")
            if self._active_event_id == event_id:
                self._active_event_id = None
                self._stop_event = None
                self._stop_reason = None
                self._stop_requested_monotonic = None
            if self._ring_end_reason is not None:
                _LOGGER.info(
                    # This coordinator does not own the Mini App viewer
                    # registry, so viewer_count is intentionally unprovable.
                    # elapsed_ms measures only request-to-completion; a hard
                    # limit has no explicit request and therefore reports 0.
                    "Comelit ring_media_stop_completed reason=%s viewer_count=UNPROVABLE elapsed_ms=%s",
                    self._ring_end_reason,
                    stop_completed_elapsed_ms,
                )

    async def _async_snapshot_loop(
        self,
        event_id: str,
        door: str,
        paths: RingMediaPaths,
        stop_event: asyncio.Event,
    ) -> None:
        sequence = 0
        while not stop_event.is_set() and self._manager.active:
            jpeg = await self._snapshot_provider.async_capture_jpeg()
            if _is_decodable_jpeg(jpeg):
                sequence += 1
                await self._hass.async_add_executor_job(
                    _atomic_write,
                    paths.snapshot_path,
                    jpeg,
                )
                now = self._monotonic()
                self._snapshot_event_count += 1
                self._snapshot_sequence_last = sequence
                if self._snapshot_first_monotonic is None:
                    self._snapshot_first_monotonic = now
                self._snapshot_last_monotonic = now
                self._last_snapshot_path = str(paths.snapshot_path)
                self._hass.bus.async_fire(
                    EVENT_SNAPSHOT_UPDATED,
                    {
                        ATTR_EVENT_ID: event_id,
                        ATTR_DOOR: door,
                        ATTR_CAMERA_ENTITY: self._camera_entity,
                        ATTR_SNAPSHOT_PATH: str(paths.snapshot_path),
                        ATTR_TIMESTAMP: _timestamp(),
                        ATTR_SEQUENCE: sequence,
                    },
                )
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self._snapshot_refresh_seconds,
                )
            except TimeoutError:
                pass

    async def _async_recording(
        self,
        paths: RingMediaPaths,
        *,
        stop_event: asyncio.Event,
        owner: NativeMediaReservation | None = None,
    ) -> str:
        # Keep the existing provider interface for synthetic/test Ring; the
        # physical attached provider receives the exact owner only.
        owner_kwargs = {"owner": owner} if owner is not None else {}
        state = await self._recording_provider.async_record_mp4(
            paths.recording_path,
            target_seconds=self._recording_target_seconds,
            stop_event=stop_event,
            **owner_kwargs,
        )
        if state in {
            RECORDING_STATE_COMPLETED,
            RECORDING_STATE_TRUNCATED,
            RECORDING_STATE_FAILED,
        }:
            return state
        return RECORDING_STATE_FAILED

    async def _async_recording_cancel_state(self, paths: RingMediaPaths) -> str:
        def has_file() -> bool:
            return paths.recording_path.is_file() and paths.recording_path.stat().st_size > 0

        try:
            if await self._hass.async_add_executor_job(has_file):
                # Cancellation of the optional audio stage after HA completed
                # the exact video must not downgrade its delivery state.
                if getattr(self._recording_provider, "last_completed_video_path", None) == paths.recording_path:
                    return RECORDING_STATE_COMPLETED
                return RECORDING_STATE_TRUNCATED
        except Exception:
            return RECORDING_STATE_FAILED
        return RECORDING_STATE_FAILED

    def _recording_failure_reason(self) -> str | None:
        reason = getattr(self._recording_provider, "last_failure_reason", None)
        if isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,64}", reason):
            return reason
        return None

    def _fire_recording_complete(
        self,
        event_id: str,
        door: str,
        paths: RingMediaPaths,
        state: str,
        actual_seconds: float,
        *,
        reason: str | None = None,
    ) -> None:
        if self._extended_for_ring and state in (RECORDING_STATE_COMPLETED, RECORDING_STATE_TRUNCATED):
            permitted = getattr(self._recording_provider, "extended_delivery_permitted", None)
            if callable(permitted) and not permitted(paths.recording_path):
                state = RECORDING_STATE_FAILED
                reason = "extended_recording_consent_revoked"
        payload: dict[str, object] = {
            ATTR_EVENT_ID: event_id,
            ATTR_DOOR: door,
            ATTR_RECORDING_PATH: str(paths.recording_path),
            ATTR_DURATION_TARGET_SECONDS: self._recording_target_seconds,
            ATTR_DURATION_ACTUAL_SECONDS: round(actual_seconds, 3),
            ATTR_STATE: state,
            ATTR_TIMESTAMP: _timestamp(),
        }
        if state == RECORDING_STATE_FAILED and reason:
            payload["reason"] = reason
        self._recording_event_count += 1
        self._last_recording_result = dict(payload)
        self._hass.bus.async_fire(EVENT_RECORDING_COMPLETE, payload)
