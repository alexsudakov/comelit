from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
import logging
import re
import queue
import struct
import threading
import time
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit


WEBCODECS_PROTOCOL_VERSION = 2
WEBCODECS_FLAG_KEY = 0x01
WEBCODECS_FLAG_DELTA = 0x02
WEBCODECS_FLAG_PTS_VALID = 0x04
WEBCODECS_HEADER_BYTES = 36
WEBCODECS_MAX_COMMAND_BYTES = 256
WEBCODECS_MAX_UNIT_BYTES = 1024 * 1024
WEBCODECS_MAX_QUEUE_UNITS = 48
WEBCODECS_MAX_QUEUE_BYTES = 3 * 1024 * 1024
WEBCODECS_MAX_SESSION_SECONDS = 600
WEBCODECS_ENTRANCE_MAX_SESSION_SECONDS = 600
# A foreground Mini App Entrance viewer renews its own WSS activity lease.
# Leave approximately 20 s for existing release/cleanup; remote proof can
# remain uncertain and must never be replaced with a timer.
WEBCODECS_VIEWER_ACTIVITY_SECONDS = 100.0
WEBCODECS_MAX_SESSIONS = 4
WEBCODECS_REOPEN_WAIT_SECONDS = 8.0
WEBCODECS_SOURCE_CLOSE_JOIN_TIMEOUT = 6.0
# A live viewer drains a bounded backlog; a send that makes no progress for
# this long means the embedded browser stopped reading while the socket still
# looks open.  Without a ceiling that await never returns and the media lease
# is never released.
WEBCODECS_SEND_TIMEOUT_SECONDS = 5.0
# Bounded joins for the teardown path.  The lease release must never sit
# behind a producer or a receive watcher that ignores cancellation, and the
# handler must not wait on the manager forever: the documented stop budget is
# 8 s for the native process + 3 s after terminate + 2 s task join, plus the
# listener resume.  A release that outlives this keeps running detached while
# the manager stays in its own non-idle phase, so a second owner is still
# refused.
WEBCODECS_CLOSE_JOIN_SECONDS = 2.0
WEBCODECS_RELEASE_JOIN_SECONDS = 20.0

_LOGGER = logging.getLogger(__name__)

_START4 = b"\x00\x00\x00\x01"
_START3 = b"\x00\x00\x01"
_ZERO2 = b"\x00\x00"


class WebCodecsProtocolError(ValueError):
    """A bounded WebCodecs protocol validation failure."""


class WebCodecsSourceError(Exception):
    """A bounded WebCodecs H.264 source failure."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class WebCodecsFrame:
    sequence: int
    media_pts_us: int
    pts_valid: bool
    keyframe: bool
    payload: bytes
    source_elapsed_us: int = 0
    send_elapsed_us: int = 0


@dataclass(frozen=True, slots=True)
class H264AccessUnit:
    payload: bytes
    keyframe: bool
    media_pts_us: int | None
    codec: str | None = None
    source_elapsed_us: int = 0


@dataclass(frozen=True, slots=True)
class _H264PacketSnapshot:
    raw: bytes
    keyframe: bool
    media_pts_us: int | None


@dataclass(slots=True)
class _SessionLease:
    registry: "WebCodecsSessionRegistry"
    entity_id: str
    generation: int
    attached_principal: tuple[str, int | str | None] | None = None
    attached_slot: int = 0
    preview: bool = False
    released: bool = False
    closing: bool = False
    deferred_release: bool = False
    released_event: asyncio.Event = field(default_factory=asyncio.Event)

    async def __aenter__(self) -> "_SessionLease":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if not self.deferred_release:
            await self.release()

    def defer_release(self) -> None:
        """Keep admission through the handler's out-of-scope teardown."""
        self.deferred_release = True

    async def mark_closing(self) -> None:
        await self.registry.mark_closing(self)

    async def release(self) -> None:
        if self.released:
            return
        await self.registry.release(self)


class WebCodecsSessionRegistry:
    """Bound WebCodecs owners and serialize reopen after real teardown."""

    def __init__(self, max_sessions: int = WEBCODECS_MAX_SESSIONS) -> None:
        self._max_sessions = max_sessions
        self._lock = asyncio.Lock()
        self._entities: dict[tuple[str, tuple[str, int | str | None] | None], _SessionLease] = {}
        self._generation = 0

    async def acquire(
        self,
        entity_id: str,
        *,
        wait_timeout: float = WEBCODECS_REOPEN_WAIT_SECONDS,
        on_wait: Any | None = None,
        attached_principal: tuple[str, int | str | None] | None = None,
        attached_slots: tuple[int, ...] | None = None,
        preview: bool = False,
    ) -> _SessionLease:
        if attached_principal is not None and not (
            attached_principal == ("panel", None)
            or (attached_principal[0] == "telegram"
                and type(attached_principal[1]) is int and attached_principal[1] > 0)
            or (attached_principal[0] == "ha"
                and isinstance(attached_principal[1], str) and bool(attached_principal[1]))
        ):
            raise ValueError("invalid_attached_principal")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, wait_timeout)
        notified = False
        timeout_code = "session_cleanup_timeout"
        key = (entity_id, attached_principal)
        while True:
            async with self._lock:
                # Only authenticated intercom viewers share the fanout.
                # Preview and Ring are distinct native generations. An old
                # mode must retire before the new mode can reuse its slots.
                # Ordinary surveillance remains exclusive per entity.
                peers = [
                    value for (entity, _principal), value in self._entities.items()
                    if entity == entity_id
                ]
                conflicts = [
                    value for value in peers
                    if attached_principal is None or value.attached_principal is None
                    or value.preview != preview
                    or value.attached_principal == attached_principal
                ]
                if not conflicts:
                    slots = (
                        (3,) if attached_principal == ("panel", None)
                        else (0, 1, 2) if attached_principal is not None else (0,)
                    )
                    if attached_slots is not None:
                        slots = tuple(i for i in slots if i in attached_slots)
                    if not slots:
                        raise WebCodecsSourceError("attached_webcodecs_bootstrap_not_ready")
                    occupied = {value.attached_slot for value in peers}
                    slot = next((i for i in slots if i not in occupied), None)
                    if slot is None:
                        # Keep a retired sink reserved until its actual reader
                        # and deactivation finish; a new user must never rebind it.
                        conflicts = [value for value in peers if value.attached_slot in slots]
                    else:
                        if len(self._entities) >= self._max_sessions:
                            raise WebCodecsSourceError("session_limit")
                        self._generation += 1
                        lease = _SessionLease(
                            self, entity_id, self._generation, attached_principal, slot, preview,
                        )
                        self._entities[key] = lease
                        return lease
                closing = [value for value in conflicts if value.closing]
                # Exclusive/same-principal conflicts require all old owners to
                # retire. At capacity, one closing slot suffices for another user.
                same_or_exclusive = any(
                    attached_principal is None or value.attached_principal is None
                    or value.preview != preview
                    or value.attached_principal == attached_principal for value in conflicts
                )
                # A validated attached Ring already displaced the native
                # preview. Old reader handlers may not have marked closing
                # yet. Wait for actual retirement, never steal their slots.
                transition = (not preview and attached_principal is not None
                              and all(value.preview and value.attached_principal is not None
                                      for value in conflicts))
                if transition:
                    closing = conflicts
                    timeout_code = "attached_webcodecs_bootstrap_not_ready"
                elif not closing or (same_or_exclusive and len(closing) != len(conflicts)):
                    raise WebCodecsSourceError("session_limit")
                released_event = closing[0].released_event

            if not notified and callable(on_wait):
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise WebCodecsSourceError(timeout_code)
                try:
                    await asyncio.wait_for(on_wait(), timeout=remaining)
                except TimeoutError as exc:
                    raise WebCodecsSourceError(timeout_code) from exc
                notified = True
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise WebCodecsSourceError(timeout_code)
            try:
                await asyncio.wait_for(released_event.wait(), timeout=remaining)
            except TimeoutError as exc:
                raise WebCodecsSourceError(timeout_code) from exc

    async def mark_closing(self, lease: _SessionLease) -> None:
        async with self._lock:
            if self._entities.get((lease.entity_id, lease.attached_principal)) is lease:
                lease.closing = True

    async def release(self, lease: _SessionLease) -> None:
        async with self._lock:
            key = (lease.entity_id, lease.attached_principal)
            current = self._entities.get(key)
            if current is not lease or current.generation != lease.generation:
                return
            self._entities.pop(key, None)
            lease.released = True
            lease.released_event.set()

    async def wait_until_released(
        self,
        entity_id: str,
        *,
        timeout: float = WEBCODECS_REOPEN_WAIT_SECONDS,
    ) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        while True:
            async with self._lock:
                lease = next((value for (entity, _principal), value in self._entities.items()
                              if entity == entity_id), None)
                if lease is None:
                    return
                released_event = lease.released_event
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise WebCodecsSourceError("session_cleanup_timeout")
            try:
                await asyncio.wait_for(released_event.wait(), timeout=remaining)
            except TimeoutError as exc:
                raise WebCodecsSourceError("session_cleanup_timeout") from exc

    def active_count(self) -> int:
        return len(self._entities)


SESSION_REGISTRY = WebCodecsSessionRegistry()


def is_rtsp_source(source: object) -> bool:
    if not isinstance(source, str):
        return False
    scheme = urlsplit(source).scheme.lower()
    return scheme in {"rtsp", "rtsps"}


def parse_webcodecs_command(data: str) -> dict[str, str] | None:
    if len(data.encode("utf-8", "ignore")) > WEBCODECS_MAX_COMMAND_BYTES:
        return None
    try:
        import json

        payload = json.loads(data)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or set(payload) not in (
        {"type", "value"}, {"type", "value", "event_id"}
    ):
        return None
    if payload["type"] != "webcodecs" or payload["value"] != "h264":
        return None
    if "event_id" in payload:
        event_id = payload["event_id"]
        if not isinstance(event_id, str) or re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", event_id) is None:
            return None
    return payload


def encode_webcodecs_frame(frame: WebCodecsFrame) -> bytes:
    if frame.sequence < 1 or frame.sequence > 0xFFFFFFFF:
        raise WebCodecsProtocolError("invalid_sequence")
    for value in (frame.source_elapsed_us, frame.send_elapsed_us):
        if value < 0 or value > 0xFFFFFFFFFFFFFFFF:
            raise WebCodecsProtocolError("invalid_elapsed")
    if len(frame.payload) > WEBCODECS_MAX_UNIT_BYTES:
        raise WebCodecsProtocolError("unit_too_large")
    flags = WEBCODECS_FLAG_KEY if frame.keyframe else WEBCODECS_FLAG_DELTA
    if frame.pts_valid:
        flags |= WEBCODECS_FLAG_PTS_VALID
    return (
        struct.pack(
            ">BBHIQQQI",
            WEBCODECS_PROTOCOL_VERSION,
            flags,
            0,
            frame.sequence,
            frame.media_pts_us if frame.pts_valid else 0,
            frame.source_elapsed_us,
            frame.send_elapsed_us,
            len(frame.payload),
        )
        + frame.payload
    )


def decode_webcodecs_frame(data: bytes) -> WebCodecsFrame:
    if len(data) < WEBCODECS_HEADER_BYTES:
        raise WebCodecsProtocolError("truncated_header")
    (
        version,
        flags,
        reserved,
        sequence,
        pts_us,
        source_elapsed_us,
        send_elapsed_us,
        payload_length,
    ) = struct.unpack(
        ">BBHIQQQI",
        data[:WEBCODECS_HEADER_BYTES],
    )
    if version != WEBCODECS_PROTOCOL_VERSION:
        raise WebCodecsProtocolError("wrong_version")
    if reserved != 0:
        raise WebCodecsProtocolError("reserved_not_zero")
    if bool(flags & WEBCODECS_FLAG_KEY) == bool(flags & WEBCODECS_FLAG_DELTA):
        raise WebCodecsProtocolError("invalid_frame_type")
    if flags & ~(WEBCODECS_FLAG_KEY | WEBCODECS_FLAG_DELTA | WEBCODECS_FLAG_PTS_VALID):
        raise WebCodecsProtocolError("invalid_flags")
    if payload_length > WEBCODECS_MAX_UNIT_BYTES:
        raise WebCodecsProtocolError("unit_too_large")
    payload = data[WEBCODECS_HEADER_BYTES:]
    if len(payload) != payload_length:
        raise WebCodecsProtocolError("payload_length_mismatch")
    return WebCodecsFrame(
        sequence=sequence,
        media_pts_us=pts_us,
        pts_valid=bool(flags & WEBCODECS_FLAG_PTS_VALID),
        keyframe=bool(flags & WEBCODECS_FLAG_KEY),
        payload=payload,
        source_elapsed_us=source_elapsed_us,
        send_elapsed_us=send_elapsed_us,
    )


def _annexb_nals(data: bytes) -> list[bytes]:
    indexes: list[tuple[int, int]] = []
    pos = 0
    limit = len(data)
    while pos < limit - 3:
        if data.startswith(_START4, pos):
            indexes.append((pos, 4))
            pos += 4
            continue
        if data.startswith(_START3, pos):
            indexes.append((pos, 3))
            pos += 3
            continue
        pos += 1
    result: list[bytes] = []
    for index, (start, prefix_len) in enumerate(indexes):
        nal_start = start + prefix_len
        nal_end = indexes[index + 1][0] if index + 1 < len(indexes) else len(data)
        nal = data[nal_start:nal_end]
        while nal.startswith(b"\x00"):
            nal = nal[1:]
        if nal:
            result.append(nal)
    return result


def _avcc_nals(data: bytes) -> list[bytes]:
    result: list[bytes] = []
    offset = 0
    while offset + 4 <= len(data):
        size = int.from_bytes(data[offset : offset + 4], "big")
        offset += 4
        if size <= 0 or offset + size > len(data):
            raise WebCodecsProtocolError("invalid_avcc")
        result.append(data[offset : offset + size])
        offset += size
    if offset != len(data) or not result:
        raise WebCodecsProtocolError("invalid_avcc")
    return result


def avcc_extradata_to_annexb_nals(extradata: bytes | None) -> tuple[list[bytes], list[bytes]]:
    if not extradata:
        return [], []
    if extradata.startswith(_START4) or extradata.startswith(_START3):
        return split_sps_pps(annexb_normalize(extradata))
    if len(extradata) < 7 or extradata[0] != 1:
        return [], []
    offset = 5
    sps_count = extradata[offset] & 0x1F
    offset += 1
    sps: list[bytes] = []
    for _ in range(sps_count):
        if offset + 2 > len(extradata):
            return [], []
        size = int.from_bytes(extradata[offset : offset + 2], "big")
        offset += 2
        if size <= 0 or offset + size > len(extradata):
            return [], []
        sps.append(extradata[offset : offset + size])
        offset += size
    if offset >= len(extradata):
        return sps, []
    pps_count = extradata[offset]
    offset += 1
    pps: list[bytes] = []
    for _ in range(pps_count):
        if offset + 2 > len(extradata):
            return sps, []
        size = int.from_bytes(extradata[offset : offset + 2], "big")
        offset += 2
        if size <= 0 or offset + size > len(extradata):
            return sps, []
        pps.append(extradata[offset : offset + size])
        offset += size
    return sps, pps


def annexb_normalize(data: bytes) -> bytes:
    if data.startswith(_START4) or data.startswith(_START3):
        nals = _annexb_nals(data)
    else:
        nals = _avcc_nals(data)
    return b"".join(_START4 + nal for nal in nals)


def split_sps_pps(annexb: bytes) -> tuple[list[bytes], list[bytes]]:
    sps: list[bytes] = []
    pps: list[bytes] = []
    for nal in _annexb_nals(annexb):
        nal_type = nal[0] & 0x1F
        if nal_type == 7:
            sps.append(nal)
        elif nal_type == 8:
            pps.append(nal)
    return sps, pps


def has_idr(annexb: bytes) -> bool:
    return any((nal[0] & 0x1F) == 5 for nal in _annexb_nals(annexb))


def is_attached_random_access_unit(annexb: bytes) -> bool:
    """Attached WebCodecs start uses bitstream evidence, not a demux hint."""
    from ..h264_recovery import is_h264_random_access_unit

    return is_h264_random_access_unit(_annexb_nals(annexb))


def compatible_decoder_seed(seed: bytes | None, recovery: bytes) -> bytes | None:
    """A historical IDR is safe only for a matching, all-intra live recovery AU."""
    from ..h264_recovery import (
        MAX_DECODER_SEED_BYTES, compatible_h264_seed_parameters,
        is_h264_intra_recovery_access_unit, is_h264_random_access_unit,
    )

    if not seed or len(seed) > MAX_DECODER_SEED_BYTES:
        return None
    if not is_h264_intra_recovery_access_unit(_annexb_nals(recovery)):
        return None
    if not has_idr(seed) or not is_h264_random_access_unit(_annexb_nals(seed)):
        return None
    if not compatible_h264_seed_parameters(_annexb_nals(seed), _annexb_nals(recovery)):
        return None
    return seed


def prepend_parameter_sets(annexb: bytes, sps: list[bytes], pps: list[bytes]) -> bytes:
    if not has_idr(annexb):
        return annexb
    present_sps, present_pps = split_sps_pps(annexb)
    prefix: list[bytes] = []
    if not present_sps:
        prefix.extend(sps)
    if not present_pps:
        prefix.extend(pps)
    if not prefix:
        return annexb
    return b"".join(_START4 + nal for nal in prefix) + annexb


def derive_avc1_codec_from_sps(sps: bytes | None) -> str | None:
    if not sps:
        return None
    nals = _annexb_nals(sps) if sps.startswith((_START4, _START3)) else [sps]
    for nal in nals:
        if len(nal) >= 4 and (nal[0] & 0x1F) == 7:
            return f"avc1.{nal[1]:02X}{nal[2]:02X}{nal[3]:02X}"
    return None


def packet_pts_us(packet: Any) -> int | None:
    pts = getattr(packet, "pts", None)
    time_base = getattr(packet, "time_base", None)
    if pts is None or time_base is None:
        return None
    try:
        return max(0, round(float(pts * time_base) * 1_000_000))
    except (TypeError, ValueError, OverflowError):
        return None


class _LoopFutureBridge:
    """Resolve one event-loop Future from the PyAV owner thread."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.future = loop.create_future()

    def set_result(self, result: Any) -> None:
        self._resolve(lambda: self.future.set_result(result))

    def set_exception(self, exc: BaseException) -> None:
        def apply_exception() -> None:
            self.future.add_done_callback(_retrieve_late_exception)
            self.future.set_exception(exc)

        self._resolve(apply_exception)

    def _resolve(self, apply: Any) -> None:
        def resolve() -> None:
            if not self.future.done():
                apply()

        try:
            self._loop.call_soon_threadsafe(resolve)
        except RuntimeError:
            return


def _retrieve_late_exception(future: asyncio.Future[Any]) -> None:
    """Mark late exceptions as retrieved without changing await delivery."""
    if not future.cancelled():
        future.exception()


async def _await_owner_future(future: asyncio.Future[Any]) -> Any:
    return await asyncio.shield(future)


def is_expected_pyav_handoff_exit(
    exc: BaseException, *, handoff: bool
) -> bool:
    """Recognize PyAV's interrupted read only for a proven call handoff.

    This changes diagnostic severity, not media ownership, exception
    propagation or any physical effect.
    """
    if isinstance(exc, WebCodecsSourceError) and exc.code == "source_open_failed":
        exc = exc.__cause__ or exc
    cls = type(exc)
    return (
        handoff is True
        and cls.__name__ == "ExitError"
        and cls.__module__.startswith("av.")
        and "Immediate exit requested" in str(exc)
    )


def _source_open_failed(exc: BaseException) -> WebCodecsSourceError:
    error = WebCodecsSourceError("source_open_failed")
    error.__cause__ = exc
    return error


class _H264PyAVOwner:
    """Single-thread owner for one PyAV InputContainer lifecycle."""

    def __init__(
        self,
        source: str,
        *,
        input_format: str,
        options: dict[str, str],
        missing_h264_code: str,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self._source = source
        self._input_format = input_format
        self._options = options
        self._missing_h264_code = missing_h264_code
        self._loop = loop
        self._commands: queue.Queue[tuple[str, _LoopFutureBridge]] = queue.Queue()
        self._ready = _LoopFutureBridge(loop)
        self._finished = _LoopFutureBridge(loop)
        self._close_future: _LoopFutureBridge | None = None
        self._state_lock = threading.Lock()
        self._terminated = False
        self._closing = False
        self._terminal_exception: BaseException | None = None
        self._thread = threading.Thread(
            target=self._run,
            name="comelit-webcodecs-pyav",
            daemon=True,
        )
        self._thread.start()

    @property
    def ready(self) -> asyncio.Future[tuple[list[bytes], list[bytes], str | None]]:
        return self._ready.future

    @property
    def finished(self) -> asyncio.Future[None]:
        """Resolve only after the owner has finished container operations."""
        return self._finished.future

    def next_packet(self) -> asyncio.Future[_H264PacketSnapshot | None]:
        future = _LoopFutureBridge(self._loop)
        with self._state_lock:
            if self._terminated or self._closing or not self._thread.is_alive():
                if self._terminal_exception is None:
                    future.set_result(None)
                else:
                    future.set_exception(_source_open_failed(self._terminal_exception))
                return future.future
            self._commands.put(("next", future))
        return future.future

    def close(self) -> asyncio.Future[None]:
        with self._state_lock:
            self._closing = True
            if self._close_future is None:
                self._close_future = _LoopFutureBridge(self._loop)
                if self._terminated or not self._thread.is_alive():
                    self._close_future.set_result(None)
                    return self._close_future.future
                self._commands.put(("close", self._close_future))
            return self._close_future.future

    def join(self, timeout: float) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _run(self) -> None:
        container: Any | None = None
        iterator: Any | None = None
        closed = False
        current_future: _LoopFutureBridge | None = None
        terminal_exception: BaseException | None = None

        def close_container() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            if container is not None:
                container.close()

        try:
            try:
                import av
            except ImportError as exc:
                raise WebCodecsSourceError("source_dependency_missing") from exc

            try:
                container = av.open(
                    self._source,
                    mode="r",
                    format=self._input_format,
                    options=self._options,
                    timeout=5.0,
                )
            except Exception as exc:
                raise WebCodecsSourceError("source_open_failed") from exc

            try:
                video_stream = next(
                    (
                        stream
                        for stream in container.streams
                        if getattr(stream, "type", None) == "video"
                        and getattr(stream.codec_context, "name", "").lower()
                        == "h264"
                    ),
                    None,
                )
                if video_stream is None:
                    raise WebCodecsSourceError(self._missing_h264_code)

                extradata = getattr(video_stream.codec_context, "extradata", None)
                sps, pps = avcc_extradata_to_annexb_nals(extradata)
                codec = derive_avc1_codec_from_sps(sps[0] if sps else None)
                iterator = container.demux(video_stream)
                self._ready.set_result((sps, pps, codec))
            except Exception:
                close_container()
                raise

            while True:
                command = self._commands.get()
                kind, future = command
                current_future = future
                if kind == "close":
                    try:
                        close_container()
                    except Exception as exc:
                        future.set_exception(exc)
                    current_future = None
                    return
                if kind != "next":
                    current_future = None
                    continue
                try:
                    packet = next(iterator, None)
                    if packet is None:
                        _LOGGER.info(
                            "COMELIT_MINIAPP_WEBCODECS_SOURCE_TERMINAL "
                            "terminal_cause=source_eof"
                        )
                        future.set_result(None)
                        current_future = None
                        continue
                    future.set_result(
                        _H264PacketSnapshot(
                            raw=bytes(packet),
                            keyframe=bool(getattr(packet, "is_keyframe", False)),
                            media_pts_us=packet_pts_us(packet),
                        ),
                    )
                    current_future = None
                except Exception as exc:
                    _LOGGER.info(
                        "COMELIT_MINIAPP_WEBCODECS_SOURCE_TERMINAL "
                        "terminal_cause=source_transport_closed:%s",
                        type(exc).__name__,
                    )
                    future.set_exception(exc)
                    current_future = None
        except BaseException as exc:
            terminal_exception = exc
            self._ready.set_exception(exc)
        finally:
            if not closed and container is not None:
                try:
                    close_container()
                except BaseException as exc:
                    if terminal_exception is None:
                        terminal_exception = exc
                    _LOGGER.exception("Comelit Mini App WebCodecs PyAV close failed")
            pending_error = (
                _source_open_failed(terminal_exception)
                if terminal_exception is not None
                else WebCodecsSourceError("source_open_failed")
            )
            try:
                if current_future is not None:
                    current_future.set_exception(pending_error)
            except BaseException:
                _LOGGER.exception(
                    "Comelit Mini App WebCodecs PyAV pending command resolution failed"
                )
            with self._state_lock:
                self._terminated = True
                self._terminal_exception = terminal_exception
                close_future = self._close_future
            while True:
                try:
                    pending_kind, pending_future = self._commands.get_nowait()
                except queue.Empty:
                    break
                except BaseException:
                    _LOGGER.exception(
                        "Comelit Mini App WebCodecs PyAV command drain failed"
                    )
                    break
                try:
                    if pending_kind == "close":
                        pending_future.set_result(None)
                    else:
                        pending_future.set_exception(
                            WebCodecsSourceError("source_open_failed")
                        )
                except BaseException:
                    _LOGGER.exception(
                        "Comelit Mini App WebCodecs PyAV drained command resolution failed"
                    )
            if close_future is not None:
                try:
                    close_future.set_result(None)
                except BaseException:
                    _LOGGER.exception(
                        "Comelit Mini App WebCodecs PyAV close future resolution failed"
                    )
            self._finished.set_result(None)


class H264AccessUnitSource:
    """Closeable copy-only H.264 packet source."""

    def __init__(
        self,
        owner: _H264PyAVOwner,
        *,
        sps: list[bytes],
        pps: list[bytes],
        codec: str | None,
    ) -> None:
        self._owner = owner
        self._sps = sps
        self._pps = pps
        self._codec = codec
        self._closed = False
        self._close_started = False
        self._first_unit_ns: int | None = None

    @property
    def owner_finished(self) -> asyncio.Future[None]:
        """Resolve after the PyAV owner has completed all container operations."""
        return self._owner.finished

    @classmethod
    async def _open(
        cls,
        source: str,
        *,
        input_format: str,
        options: dict[str, str],
        missing_h264_code: str,
    ) -> "H264AccessUnitSource":
        owner = _H264PyAVOwner(
            source,
            input_format=input_format,
            options=options,
            missing_h264_code=missing_h264_code,
            loop=asyncio.get_running_loop(),
        )
        try:
            sps, pps, codec = await _await_owner_future(owner.ready)
            return cls(
                owner,
                sps=sps,
                pps=pps,
                codec=codec,
            )
        except (Exception, asyncio.CancelledError) as exc:
            try:
                await cls._close_owner(owner)
            finally:
                # The caller has no source handle yet. Keep its opening task
                # as the registry barrier even if cancellation interrupts
                # close while the worker is still opening the container.
                cancelled = None
                while not owner.finished.done():
                    try:
                        await _await_owner_future(owner.finished)
                    except asyncio.CancelledError as interruption:
                        cancelled = interruption
                if cancelled is not None:
                    raise cancelled
            if isinstance(exc, (WebCodecsSourceError, asyncio.CancelledError)):
                raise
            raise WebCodecsSourceError("source_open_failed") from exc

    @classmethod
    async def open(cls, source: str) -> "H264AccessUnitSource":
        return await cls._open(
            source,
            input_format="rtsp",
            options={"rtsp_transport": "tcp"},
            missing_h264_code="source_not_h264_rtsp",
        )

    @classmethod
    async def open_sdp(cls, source: str) -> "H264AccessUnitSource":
        # The attached MiniApp SDP source is a paced live RTP stream whose
        # bootstrap replay (SPS/PPS/IDR) arrives immediately after activation.
        # ffmpeg's defaults want ~5 s of stream for stream detection, and
        # measured open latency tracks analyzeduration one-for-one on this
        # source (PR281, 10/10 runs each): default -> ~2135 ms, 0.1 s -> ~598 ms,
        # 0.25 s -> ~733 ms, 0.5 s -> ~999 ms, 0.1 s + probesize 32768 -> ~467 ms.
        # Only the SDP path is bounded here; the RTSP cold path is untouched.
        return await cls._open(
            source,
            input_format="sdp",
            options={
                "protocol_whitelist": "file,udp,rtp",
                "analyzeduration": "100000",
                "probesize": "32768",
            },
            missing_h264_code="source_not_h264_sdp",
        )

    async def __aenter__(self) -> "H264AccessUnitSource":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    def __aiter__(self) -> "H264AccessUnitSource":
        return self

    async def __anext__(self) -> H264AccessUnit:
        if self._closed:
            raise StopAsyncIteration
        packet = await _await_owner_future(self._owner.next_packet())
        if packet is None:
            raise StopAsyncIteration
        raw = packet.raw
        if not raw:
            return await self.__anext__()
        received_ns = time.monotonic_ns()
        if self._first_unit_ns is None:
            self._first_unit_ns = received_ns
        source_elapsed_us = max(0, (received_ns - self._first_unit_ns) // 1000)
        try:
            annexb = annexb_normalize(raw)
        except WebCodecsProtocolError as exc:
            raise WebCodecsSourceError("source_open_failed") from exc
        current_sps, current_pps = split_sps_pps(annexb)
        if current_sps:
            self._sps = current_sps
            self._codec = derive_avc1_codec_from_sps(self._sps[0])
        if current_pps:
            self._pps = current_pps
        keyframe = packet.keyframe or has_idr(annexb)
        if keyframe:
            annexb = prepend_parameter_sets(annexb, self._sps, self._pps)
        return H264AccessUnit(
            payload=annexb,
            keyframe=keyframe,
            media_pts_us=packet.media_pts_us,
            codec=self._codec,
            source_elapsed_us=source_elapsed_us,
        )

    @staticmethod
    async def _close_owner(owner: _H264PyAVOwner) -> None:
        close_future = owner.close()
        done, _pending = await asyncio.wait(
            {close_future}, timeout=WEBCODECS_SOURCE_CLOSE_JOIN_TIMEOUT
        )
        if close_future in done:
            # Surface a real close failure, but always wait below until the
            # owner has finished all container operations before releasing it.
            await _await_owner_future(close_future)
        else:
            _LOGGER.warning(
                "Comelit Mini App WebCodecs PyAV owner is still reading after %.1fs; "
                "admission remains held until its owner thread closes",
                WEBCODECS_SOURCE_CLOSE_JOIN_TIMEOUT,
            )
        await _await_owner_future(owner.finished)
        owner.join(0)

    async def aclose(self) -> None:
        if not self._close_started:
            self._close_started = True
            self._closed = True
        await self._close_owner(self._owner)


async def open_h264_access_unit_source(source: str) -> H264AccessUnitSource:
    return await H264AccessUnitSource.open(source)


async def open_h264_sdp_access_unit_source(source: str) -> H264AccessUnitSource:
    return await H264AccessUnitSource.open_sdp(source)


async def open_h264_access_units(source: str) -> AsyncIterator[H264AccessUnit]:
    unit_source = await open_h264_access_unit_source(source)
    try:
        async for unit in unit_source:
            yield unit
    finally:
        await unit_source.aclose()


def webcodecs_log_line(
    entity_id: str,
    event: str,
    *,
    elapsed_ms: int = 0,
    units: int = 0,
    bytes_sent: int = 0,
) -> str:
    allowed = {
        "session_open",
        "source_resolved",
        "source_cancel_requested",
        "media_release_started",
        "media_release_returned",
        "media_remote_terminal_confirmed",
        "source_task_joined",
        "pyav_owner_closed",
        "session_wait_started",
        "session_ready",
        "registry_ready",
        "media_open_started",
        "intercom_media_ready",
        "source_open",
        "first_source_packet",
        "first_binary",
        "client_close",
        "unit_too_large",
        "backlog_exceeded",
        "session_limit",
        "session_cleanup_timeout",
        "source_eof",
        "session_close",
        "source_open_failed",
    }
    if event not in allowed:
        raise WebCodecsProtocolError("invalid_log_event")
    return (
        f"COMELIT_MINIAPP_WEBCODECS entity={entity_id} event={event} "
        f"elapsed_ms={int(elapsed_ms)} units={int(units)} bytes={int(bytes_sent)}"
    )


_WEBSOCKET_SESSION_REASONS = frozenset(
    {
        "client_close",
        "viewer_inactive",
        "duration_limit",
        "source_eof",
        "call_handoff",
        "source_open_failed",
        "backlog_exceeded",
        "session_limit",
        "session_cleanup_timeout",
        "attached_webcodecs_bootstrap_not_ready",
        "attached_webcodecs_source_failed",
        "attached_webcodecs_decoder_init_failed",
        "attached_webcodecs_transport_closed",
        "attached_webcodecs_backlog_exceeded",
        "attached_webcodecs_session_limit",
        "attached_webcodecs_browser_unsupported",
        "intercom_media_busy",
        "intercom_transport_not_ready",
        "intercom_media_uncertain",
        "intercom_media_ended",
        "intercom_media_start_failed",
        "intercom_media_unavailable",
        "invalid_webcodecs_command",
        "source_not_h264_rtsp",
        "unit_too_large",
        "cancelled",
    }
)

# Teardown outcomes that are not a session reason.  They mark where the close
# path had to stop waiting, so a future live run can name the branch instead of
# inferring it from the absence of a log line.
_TEARDOWN_ONLY_PHASES = frozenset(
    {
        "send_stalled",
        "source_join_timeout",
        "watcher_join_timeout",
        "release_join_timeout",
        "handler_cancelled",
    }
)


def webcodecs_summary_line(
    entity_id: str,
    *,
    units: int,
    keyframes: int,
    bytes_sent: int,
    errors: int,
    reason: str,
) -> str:
    allowed_reasons = _WEBSOCKET_SESSION_REASONS
    if reason not in allowed_reasons:
        raise WebCodecsProtocolError("invalid_summary_reason")
    return (
        f"COMELIT_MINIAPP_WEBCODECS_SUMMARY entity={entity_id} units={int(units)} "
        f"keyframes={int(keyframes)} bytes={int(bytes_sent)} errors={int(errors)} "
        f"reason={reason}"
    )


def webcodecs_teardown_line(entity_id: str, *, phase: str) -> str:
    """Name the close branch that started the teardown of one session.

    One bounded INFO line per session.  It exists because a session that never
    reaches its own teardown leaves no marker at all otherwise.  A diagnostic
    line must never be able to abort the teardown, so an unexpected phase
    degrades to ``unknown`` instead of raising.
    """
    if phase not in _WEBSOCKET_SESSION_REASONS | _TEARDOWN_ONLY_PHASES:
        phase = "unknown"
    return (
        f"COMELIT_MINIAPP_WEBCODECS_CLOSE_TEARDOWN entity={entity_id} "
        f"phase={phase}"
    )


def monotonic_ms(started: float) -> int:
    return max(0, round((time.monotonic() - started) * 1000))


def entrance_eos_reason(reason: str, *, kind: str, ring_handoff: bool) -> str:
    """Explain the end of an entrance session that saw a confirmed Ring.

    Only the session's own terminal reason is rewritten; any other failure
    keeps its diagnostic code, and this never starts another session.
    """
    if kind not in {"entrance", "attached"} or not ring_handoff:
        return reason
    handoff_reasons = {"source_eof"}
    if kind == "attached":
        handoff_reasons.add("attached_webcodecs_transport_closed")
    if reason in handoff_reasons:
        return "call_handoff"
    return reason
