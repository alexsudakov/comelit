"""Common receive-only RTP viewer slot layout and local receiver proof."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
import time


def viewer_slot(ports: tuple[int, ...], first_path: Path, slot: int) -> tuple[int, Path]:
    if type(slot) is not int or not 0 <= slot < len(ports):
        raise ValueError("invalid_miniapp_slot")
    path = first_path if slot == 0 else first_path.with_name(
        f"{first_path.stem}-{slot}{first_path.suffix}"
    )
    return ports[slot], path


def viewer_video_sdp(port: int) -> str:
    return "\r\n".join((
        "v=0", "o=- 0 0 IN IP4 127.0.0.1",
        "s=Comelit Mini App viewer", "c=IN IP4 127.0.0.1", "t=0 0",
        f"m=video {port} RTP/AVP 99", "a=rtpmap:99 H264/90000",
        "a=fmtp:99 packetization-mode=1", "a=recvonly", "",
    ))


def _udp_listener_bound(port: int) -> bool:
    """Prove the local SDP receiver is in this HA process, not another app.

    A preflight bind is not ownership: another process may claim the port
    before PyAV. Reject any matching UDP socket that is not one of our open
    descriptors (including shared/reused socket cases).
    """
    expected = f":{port:04X}"
    owned_inodes: set[str] = set()
    try:
        for fd in Path("/proc/self/fd").iterdir():
            try:
                link = str(fd.readlink())
            except OSError:
                continue
            if link.startswith("socket:[") and link.endswith("]"):
                owned_inodes.add(link[8:-1])
    except OSError:
        return False

    bound_inodes: set[str] = set()
    for path in ("/proc/net/udp", "/proc/net/udp6"):
        try:
            lines = Path(path).read_text(encoding="ascii").splitlines()
        except OSError:
            return False
        for line in lines[1:]:
            fields = line.split()
            if len(fields) > 1 and fields[1].upper().endswith(expected):
                if len(fields) <= 9 or not fields[9].isdecimal():
                    return False
                bound_inodes.add(fields[9])
    return bool(bound_inodes) and bound_inodes <= owned_inodes


async def async_wait_for_udp_listener(
    port: int,
    *,
    probe: Callable[[int], bool],
    timeout_seconds: float,
    interval_seconds: float,
    monotonic_clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> bool:
    deadline = monotonic_clock() + timeout_seconds
    while True:
        try:
            if probe(port):
                return True
        except OSError:
            return False
        if monotonic_clock() >= deadline:
            return False
        await sleep(min(interval_seconds, max(0.0, deadline - monotonic_clock())))
