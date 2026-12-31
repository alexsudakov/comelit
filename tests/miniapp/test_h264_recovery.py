from __future__ import annotations

import asyncio
import logging
import struct

import pytest

from custom_components.comelit import h264_recovery as h264


def _rtp_packet(
    sequence: int,
    timestamp: int,
    payload: bytes,
    *,
    marker: bool = False,
    ssrc: int = 0x12345678,
    payload_type: int = 99,
) -> bytes:
    header = bytearray(12)
    header[0] = 0x80
    header[1] = payload_type & 0x7F
    if marker:
        header[1] |= 0x80
    struct.pack_into("!H", header, 2, sequence)
    struct.pack_into("!I", header, 4, timestamp)
    struct.pack_into("!I", header, 8, ssrc)
    return bytes(header) + payload


def _seq(packet: bytes) -> int:
    return struct.unpack_from("!H", packet, 2)[0]


def _nal(packet: bytes) -> int:
    return packet[12] & 0x1F


def _fu_a(reconstructed_type: int, payload: bytes, *, start=False, end=False) -> bytes:
    fu_indicator = bytes([0x60 | 28])
    fu_header = reconstructed_type
    if start:
        fu_header |= 0x80
    if end:
        fu_header |= 0x40
    return fu_indicator + bytes([fu_header]) + payload


def _stap_a(*nals: bytes) -> bytes:
    payload = bytearray([0x78])
    for nal in nals:
        payload.extend(struct.pack("!H", len(nal)))
        payload.extend(nal)
    return bytes(payload)


class _FakeDatagramTransport:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.packets: list[bytes] = []
        self.closed = False

    def sendto(self, packet):
        if self.fail:
            raise OSError("closed")
        self.packets.append(packet)

    def close(self):
        self.closed = True


def _protocol(*, late_fail: bool = False, **kwargs):
    rewriter = h264.H264RecoveryRewriter()
    ha = _FakeDatagramTransport()
    late = _FakeDatagramTransport(fail=late_fail)
    protocol = h264.RecoveryRtpShimProtocol(
        rewriter,
        (ha, late),
        output_ports=(17999, 18099),
        inactive_output_ports=(18099,),
        **kwargs,
    )
    return protocol, rewriter, ha, late


def test_single_packet_idr_bootstrap_replays_sps_pps_and_idr_once():
    protocol, _rewriter, ha, late = _protocol()
    packets = [
        _rtp_packet(1, 90_000, b"\x67\x64", marker=True),
        _rtp_packet(2, 180_000, b"\x68\xee", marker=True),
        _rtp_packet(3, 270_000, b"\x65\x88", marker=True),
    ]
    for packet in packets:
        protocol.datagram_received(packet, ("127.0.0.1", 1))

    assert late.packets == []
    assert ha.packets == packets
    assert protocol.activate_output_port(18099) is True
    assert late.packets == packets
    assert protocol.activate_output_port(18099) is True
    assert late.packets == packets


def test_fu_a_fragmented_idr_bootstrap_replays_complete_access_unit():
    protocol, _rewriter, _ha, late = _protocol()
    sps = _rtp_packet(10, 90_000, _stap_a(b"\x67\x64", b"\x68\xee"), marker=True)
    fragments = [
        _rtp_packet(11, 180_000, _fu_a(5, b"\x88start", start=True)),
        _rtp_packet(12, 180_000, _fu_a(5, b"middle")),
        _rtp_packet(13, 180_000, _fu_a(5, b"end", end=True), marker=True),
    ]
    for packet in (sps, *fragments):
        protocol.datagram_received(packet, ("127.0.0.1", 1))

    protocol.activate_output_port(18099)

    assert [_seq(packet) for packet in late.packets] == [10, 11, 12, 13]
    assert all(_nal(packet) == 28 for packet in late.packets[1:])
    assert late.packets[-1][1] & 0x80


def test_incomplete_fu_a_access_unit_is_not_cached():
    protocol, _rewriter, _ha, late = _protocol()
    packets = [
        _rtp_packet(20, 90_000, b"\x67\x64", marker=True),
        _rtp_packet(21, 180_000, b"\x68\xee", marker=True),
        _rtp_packet(22, 270_000, _fu_a(5, b"start", start=True)),
    ]
    for packet in packets:
        protocol.datagram_received(packet, ("127.0.0.1", 1))

    protocol.activate_output_port(18099)

    # The cache still knows the parameter sets, but they no longer reach
    # the live tail (an unfinished IDR is already in flight).
    assert [_seq(packet) for packet in protocol._bootstrap_cache.snapshot()] == [20, 21]
    assert late.packets == []

    protocol, _rewriter, _ha, late = _protocol()
    for packet in (
        _rtp_packet(23, 270_000, _fu_a(5, b"middle")),
        _rtp_packet(24, 270_000, _fu_a(5, b"end", end=True), marker=True),
    ):
        protocol.datagram_received(packet, ("127.0.0.1", 1))

    protocol.activate_output_port(18099)
    assert late.packets == []


def test_new_sink_receives_bootstrap_before_live_and_live_after_activation():
    protocol, _rewriter, _ha, late = _protocol()
    bootstrap = [
        _rtp_packet(30, 90_000, b"\x67\x64", marker=True),
        _rtp_packet(31, 180_000, b"\x68\xee", marker=True),
        _rtp_packet(32, 270_000, b"\x65\x88", marker=True),
    ]
    for packet in bootstrap:
        protocol.datagram_received(packet, ("127.0.0.1", 1))

    protocol.activate_output_port(18099)
    live = _rtp_packet(33, 360_000, b"\x41\xb8", marker=True)
    protocol.datagram_received(live, ("127.0.0.1", 1))

    assert late.packets == [*bootstrap, live]


def test_attached_late_sink_ordering_uses_single_append_only_event_list():
    protocol, _rewriter, _ha, late = _protocol()
    events: list[str] = []
    bootstrap = [
        _rtp_packet(130, 90_000, b"\x67\x64", marker=True),
        _rtp_packet(131, 180_000, b"\x68\xee", marker=True),
        _rtp_packet(132, 270_000, b"\x65\x88", marker=True),
    ]
    for packet in bootstrap:
        protocol.datagram_received(packet, ("127.0.0.1", 1))
        events.append(f"input:{_seq(packet)}")

    protocol.activate_output_port(18099)
    events.extend(f"late:{_seq(packet)}" for packet in late.packets)
    live = _rtp_packet(133, 360_000, b"\x41\xb8", marker=True)
    protocol.datagram_received(live, ("127.0.0.1", 1))
    events.append(f"input:{_seq(live)}")
    events.extend(f"late:{_seq(packet)}" for packet in late.packets[3:])

    # Ordering edit that turns this RED: replay queued live packets before
    # _H264BootstrapCache.snapshot() in RecoveryRtpShimProtocol.activate_output_port.
    assert events == [
        "input:130",
        "input:131",
        "input:132",
        "late:130",
        "late:131",
        "late:132",
        "input:133",
        "late:133",
    ]


def test_early_sink_keeps_existing_rewritten_packet_sequence():
    protocol, rewriter, ha, _late = _protocol()
    protocol.datagram_received(_rtp_packet(40, 90_000, b"\x67\x64"), ("127.0.0.1", 1))
    protocol.datagram_received(_rtp_packet(41, 90_000, b"\x68\xee"), ("127.0.0.1", 1))
    protocol.datagram_received(_rtp_packet(42, 90_000, b"\x41\xb8"), ("127.0.0.1", 1))

    assert rewriter.input_packets == 3
    assert rewriter.injected_count == 1
    assert rewriter.output_packets == 4
    assert [_seq(packet) for packet in ha.packets] == [40, 41, 42, 43]


def test_failing_late_sink_does_not_break_ha_sink():
    protocol, _rewriter, ha, late = _protocol(late_fail=True)
    bootstrap = _rtp_packet(50, 90_000, b"\x65\x88", marker=True)
    protocol.datagram_received(bootstrap, ("127.0.0.1", 1))

    protocol.activate_output_port(18099)
    live = _rtp_packet(51, 180_000, b"\x41\xb8", marker=True)
    protocol.datagram_received(live, ("127.0.0.1", 1))

    assert late.packets == []
    assert ha.packets == [bootstrap, live]
    assert protocol.last_error == "fanout_send_exception"


def test_two_late_sinks_activate_independently():
    ha = _FakeDatagramTransport()
    late_a = _FakeDatagramTransport()
    late_b = _FakeDatagramTransport()
    protocol = h264.RecoveryRtpShimProtocol(
        h264.H264RecoveryRewriter(),
        (ha, late_a, late_b),
        output_ports=(17999, 18099, 18199),
        inactive_output_ports=(18099, 18199),
    )
    bootstrap = _rtp_packet(60, 90_000, b"\x65\x88", marker=True)
    protocol.datagram_received(bootstrap, ("127.0.0.1", 1))

    protocol.activate_output_port(18099)
    live_a = _rtp_packet(61, 180_000, b"\x41\xa1", marker=True)
    protocol.datagram_received(live_a, ("127.0.0.1", 1))
    protocol.activate_output_port(18199)
    live_b = _rtp_packet(62, 270_000, b"\x41\xa2", marker=True)
    protocol.datagram_received(live_b, ("127.0.0.1", 1))

    assert late_a.packets == [bootstrap, live_a, live_b]
    # A late join must not jump from an obsolete IDR over missing live_a.
    assert late_b.packets == [live_b]


def test_bootstrap_cache_packet_and_byte_bounds_are_enforced():
    protocol, _rewriter, _ha, late = _protocol(bootstrap_max_packets=2)
    for packet in (
        _rtp_packet(70, 90_000, b"\x67\x64", marker=True),
        _rtp_packet(71, 180_000, b"\x68\xee", marker=True),
        _rtp_packet(72, 270_000, _fu_a(5, b"a", start=True)),
        _rtp_packet(73, 270_000, _fu_a(5, b"b")),
        _rtp_packet(74, 270_000, _fu_a(5, b"c", end=True), marker=True),
    ):
        protocol.datagram_received(packet, ("127.0.0.1", 1))

    protocol.activate_output_port(18099)
    assert [_seq(packet) for packet in protocol._bootstrap_cache.snapshot()] == [70, 71]
    assert late.packets == []

    protocol, _rewriter, _ha, late = _protocol(bootstrap_max_bytes=30)
    oversized = _rtp_packet(80, 90_000, b"\x65" + (b"x" * 64), marker=True)
    protocol.datagram_received(oversized, ("127.0.0.1", 1))
    protocol.activate_output_port(18099)
    assert late.packets == []


def test_access_unit_grouping_does_not_mix_timestamps_or_ssrcs():
    protocol, _rewriter, _ha, late = _protocol()
    ssrc_a = 0xA
    ssrc_b = 0xB
    packets = [
        _rtp_packet(90, 90_000, _fu_a(5, b"a1", start=True), ssrc=ssrc_a),
        _rtp_packet(91, 90_000, _fu_a(5, b"b1", start=True), ssrc=ssrc_b),
        _rtp_packet(
            92,
            90_000,
            _fu_a(5, b"a2", end=True),
            marker=True,
            ssrc=ssrc_a,
        ),
    ]
    for packet in packets:
        protocol.datagram_received(packet, ("127.0.0.1", 1))

    protocol.activate_output_port(18099)

    # AU grouping remains scoped to SSRC, but replay cannot bridge
    # the missing sequence 91 in the cached SSRC's own sequence space.
    assert [_seq(packet) for packet in protocol._bootstrap_cache.snapshot()] == [90, 92]
    assert late.packets == []


def test_shim_activation_api_replays_inactive_port_once():
    async def run():
        transports: dict[int, _FakeDatagramTransport] = {}
        protocol_holder = {}

        async def endpoint_factory(factory, local_addr=None, remote_addr=None):
            if remote_addr is not None:
                port = remote_addr[1]
                transport = _FakeDatagramTransport()
                transports[port] = transport
                return transport, None
            protocol = factory()
            protocol_holder["protocol"] = protocol
            return _FakeDatagramTransport(), protocol

        shim = h264.H264RecoveryRtpShim(
            input_port=17000,
            output_port=17999,
            output_ports=(17999, 18099),
            inactive_output_ports=(18099,),
            endpoint_factory=endpoint_factory,
        )
        await shim.async_start()
        protocol_holder["protocol"].datagram_received(
            _rtp_packet(100, 90_000, b"\x65\x88", marker=True),
            ("127.0.0.1", 1),
        )
        assert transports[17999].packets
        assert transports[18099].packets == []
        await shim.async_activate_output_port(18099)
        await shim.async_activate_output_port(18099)
        await shim.async_stop()
        return transports

    transports = asyncio.run(run())
    assert [_seq(packet) for packet in transports[18099].packets] == [100]


def test_unknown_activation_port_is_rejected():
    protocol, _rewriter, _ha, _late = _protocol()

    assert protocol.activate_output_port(19000) is False


def test_shim_activation_before_start_fails():
    shim = h264.H264RecoveryRtpShim(input_port=17000, output_port=17999)

    with pytest.raises(RuntimeError, match="not_running"):
        asyncio.run(shim.async_activate_output_port(17999))


def test_deactivate_then_reactivate_replays_only_new_bootstrap_once():
    protocol, _rewriter, _ha, late = _protocol()
    old = _rtp_packet(110, 90_000, b"\x65\x88", marker=True)
    protocol.datagram_received(old, ("127.0.0.1", 1))
    assert protocol.activate_output_port(18099) is True
    assert protocol.deactivate_output_port(18099) is True

    new = _rtp_packet(111, 180_000, b"\x65\x99", marker=True)
    protocol.datagram_received(new, ("127.0.0.1", 1))
    assert protocol.activate_output_port(18099) is True
    assert protocol.activate_output_port(18099) is True

    assert late.packets == [old, new]


def test_deactivate_inactive_sink_is_noop_and_unknown_port_is_rejected():
    protocol, _rewriter, _ha, late = _protocol()

    assert protocol.deactivate_output_port(18099) is True
    assert late.packets == []
    assert protocol.deactivate_output_port(19000) is False


def test_shim_deactivation_before_start_fails():
    shim = h264.H264RecoveryRtpShim(input_port=17000, output_port=17999)

    with pytest.raises(RuntimeError, match="not_running"):
        asyncio.run(shim.async_deactivate_output_port(17999))


def test_shim_restart_does_not_replay_stale_bootstrap():
    async def run():
        transports_by_start: list[dict[int, _FakeDatagramTransport]] = []
        protocol_holder = {}

        async def endpoint_factory(factory, local_addr=None, remote_addr=None):
            if remote_addr is not None:
                if len(transports_by_start) == 0 or remote_addr[1] in transports_by_start[-1]:
                    transports_by_start.append({})
                port = remote_addr[1]
                transport = _FakeDatagramTransport()
                transports_by_start[-1][port] = transport
                return transport, None
            protocol = factory()
            protocol_holder["protocol"] = protocol
            return _FakeDatagramTransport(), protocol

        shim = h264.H264RecoveryRtpShim(
            input_port=17000,
            output_port=17999,
            output_ports=(17999, 18099),
            inactive_output_ports=(18099,),
            endpoint_factory=endpoint_factory,
        )
        await shim.async_start()
        protocol_holder["protocol"].datagram_received(
            _rtp_packet(120, 90_000, b"\x65\x88", marker=True),
            ("127.0.0.1", 1),
        )
        await shim.async_stop()
        await shim.async_start()
        await shim.async_activate_output_port(18099)
        await shim.async_stop()
        return transports_by_start

    transports_by_start = asyncio.run(run())
    assert [_seq(packet) for packet in transports_by_start[0][17999].packets] == [120]
    assert transports_by_start[1][18099].packets == []


def test_activation_bootstrap_is_not_interleaved_by_reentrant_live_packet():
    live = _rtp_packet(133, 360_000, b"\x41\xb8", marker=True)
    protocol_holder = {}

    class _ReentrantTransport(_FakeDatagramTransport):
        def __init__(self):
            super().__init__()
            self._reentered = False

        def sendto(self, packet):
            super().sendto(packet)
            if not self._reentered:
                self._reentered = True
                protocol_holder["protocol"].datagram_received(
                    live, ("127.0.0.1", 1)
                )

    ha = _FakeDatagramTransport()
    late = _ReentrantTransport()
    protocol = h264.RecoveryRtpShimProtocol(
        h264.H264RecoveryRewriter(),
        (ha, late),
        output_ports=(17999, 18099),
        inactive_output_ports=(18099,),
    )
    protocol_holder["protocol"] = protocol
    bootstrap = [
        _rtp_packet(130, 90_000, b"\x67\x64", marker=True),
        _rtp_packet(131, 180_000, b"\x68\xee", marker=True),
        _rtp_packet(132, 270_000, b"\x65\x88", marker=True),
    ]
    for packet in bootstrap:
        protocol.datagram_received(packet, ("127.0.0.1", 1))

    assert protocol.activate_output_port(18099) is True

    assert late.packets == [*bootstrap, live]


def test_empty_cache_activation_reports_pending_boundary(caplog):
    protocol, _rewriter, _ha, late = _protocol()

    with caplog.at_level(
        logging.INFO,
        logger="custom_components.comelit.h264_recovery",
    ):
        assert protocol.activate_output_port(18099) is True

    assert late.packets == []
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "output_sink_activation port=18099" in text
    assert "bootstrap_packets=0" in text
    assert "bootstrap_has_sps=false" in text
    assert "bootstrap_has_pps=false" in text
    assert "bootstrap_has_complete_idr=false" in text
    assert "activation_result=pending_au_boundary" in text
    assert "output_sink_bootstrap_sent port=18099" not in text


def test_bootstrap_diagnostics_report_stap_sps_pps_and_complete_fua_idr():
    protocol, _rewriter, _ha, _late = _protocol()
    stap = _rtp_packet(140, 90_000, _stap_a(b"\x67\x64", b"\x68\xee"), marker=True)
    fragments = [
        _rtp_packet(141, 180_000, _fu_a(5, b"start", start=True)),
        _rtp_packet(142, 180_000, _fu_a(5, b"middle")),
        _rtp_packet(143, 180_000, _fu_a(5, b"end", end=True), marker=True),
    ]
    for packet in (stap, *fragments):
        protocol.datagram_received(packet, ("127.0.0.1", 1))

    diagnostics = protocol._bootstrap_cache.diagnostics()

    assert diagnostics.has_sps is True
    assert diagnostics.has_pps is True
    assert diagnostics.has_complete_idr_au is True
    assert diagnostics.snapshot_packet_count == len(protocol._bootstrap_cache.snapshot())
    assert diagnostics.idr_au_packet_count == 3
    assert diagnostics.idr_ssrc == 0x12345678
    assert diagnostics.idr_timestamp == 180_000
    assert diagnostics.first_sequence == 141
    assert diagnostics.last_sequence == 143
    assert diagnostics.completed_idr_age_ms is not None


def test_bootstrap_diagnostics_report_incomplete_fua_idr_as_incomplete():
    protocol, _rewriter, _ha, _late = _protocol()
    for packet in (
        _rtp_packet(150, 90_000, b"\x67\x64", marker=True),
        _rtp_packet(151, 180_000, b"\x68\xee", marker=True),
        _rtp_packet(152, 270_000, _fu_a(5, b"start", start=True)),
    ):
        protocol.datagram_received(packet, ("127.0.0.1", 1))

    diagnostics = protocol._bootstrap_cache.diagnostics()

    assert diagnostics.has_sps is True
    assert diagnostics.has_pps is True
    assert diagnostics.has_complete_idr_au is False
    assert diagnostics.idr_au_packet_count == 0


def test_activation_twice_does_not_emit_second_bootstrap_send(caplog):
    protocol, _rewriter, _ha, _late = _protocol()
    protocol.datagram_received(
        _rtp_packet(160, 90_000, b"\x65\x88", marker=True),
        ("127.0.0.1", 1),
    )

    with caplog.at_level(
        logging.INFO,
        logger="custom_components.comelit.h264_recovery",
    ):
        assert protocol.activate_output_port(18099) is True
        assert protocol.activate_output_port(18099) is True

    messages = [record.getMessage() for record in caplog.records]
    assert sum("output_sink_bootstrap_sent port=18099" in msg for msg in messages) == 1
    assert any("activation_result=already_active" in msg for msg in messages)


def test_activation_markers_distinguish_ha_and_miniapp_ports(caplog):
    protocol, _rewriter, _ha, _late = _protocol()

    with caplog.at_level(
        logging.INFO,
        logger="custom_components.comelit.h264_recovery",
    ):
        assert protocol.activate_output_port(17999) is True
        assert protocol.activate_output_port(18099) is True

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "output_sink_activation port=17999" in text
    assert "activation_result=already_active" in text
    assert "output_sink_activation port=18099" in text
    assert "activation_result=pending_au_boundary" in text
    assert "output_sink_bootstrap_sent port=18099" not in text


@pytest.mark.parametrize(
    ("nals", "expected"),
    [
        ([b"\x67\x64\x00\x29", b"\x68\xee", b"\x65\x88"], True),
        ([b"\x67\x64\x00\x29", b"\x68\xee", h264.build_recovery_point_sei_nal(), b"\x41\xb8"], True),
        ([b"\x67\x64\x00\x29", b"\x68\xee", b"\x41\xb8"], False),
        ([b"\x67\x64\x00\x29", b"\x68\xee", h264.build_recovery_point_sei_nal(), b"\x41\xc0"], False),
        ([b"\x67\x64\x00\x29", b"\x68\xee", b"\x06\x06\x01\x40\x80", b"\x41\xb8"], False),
        ([b"\x67\x64\x00\x29", b"\x68\xee", b"\x06\x06\x04\x80", b"\x41\xb8"], False),
        ([b"\x67\x64\x00\x29", h264.build_recovery_point_sei_nal(), b"\x41\xb8"], False),
        ([b"\x67\x64\x00\x29", b"\x68\xee", b"\x41\xb8", h264.build_recovery_point_sei_nal()], False),
        ([b"\x65\x88"], False),
        ([b"\x67\x64\x00\x29", b"\x68\xee", h264.build_recovery_point_sei_nal()], False),
        ([], False),
    ],
)
def test_attached_random_access_requires_bitstream_evidence(nals, expected):
    assert h264.is_h264_random_access_unit(nals) is expected

def test_stale_idr_is_not_replayed_after_current_delta_or_late_duplicate(caplog):
    protocol, _rewriter, ha, late = _protocol()
    addr = ("127.0.0.1", 1)
    original = _rtp_packet(200, 90_000, b"\x65\x88", marker=True)
    delta = _rtp_packet(201, 93_600, b"\x41\xc0", marker=True)
    later = _rtp_packet(202, 97_200, b"\x41\xc0", marker=True)
    for packet in (original, delta, original):
        protocol.datagram_received(packet, addr)
    with caplog.at_level(logging.INFO, logger="custom_components.comelit.h264_recovery"):
        assert protocol.activate_output_port(18099)
    assert late.packets == []
    protocol.datagram_received(later, addr)
    assert late.packets == []  # reacquire a fresh boundary after reordering
    next_au = _rtp_packet(203, 100_800, b"\x41\xc0", marker=True)
    protocol.datagram_received(next_au, addr)
    assert late.packets == [next_au]
    assert ha.packets == [original, delta, original, later, next_au]
    assert any("activation_result=pending_au_boundary" in msg for msg in caplog.messages)


def test_current_bootstrap_contiguous_across_sequence_wrap():
    protocol, _rewriter, ha, late = _protocol()
    packets = [
        _rtp_packet(65534, 90_000, b"\x67\x64", marker=True),
        _rtp_packet(65535, 90_000, b"\x68\xee", marker=True),
        _rtp_packet(0, 90_000, b"\x65\x88", marker=True),
    ]
    for packet in packets:
        protocol.datagram_received(packet, ("127.0.0.1", 1))
    assert protocol.activate_output_port(18099)
    assert late.packets == packets
    assert ha.packets == packets


def test_bootstrap_does_not_replay_incomplete_fragment_with_marker():
    protocol, _rewriter, ha, late = _protocol()
    fragment = _rtp_packet(
        300, 90_000, _fu_a(5, b"start", start=True), marker=True
    )
    protocol.datagram_received(fragment, ("127.0.0.1", 1))
    assert protocol.activate_output_port(18099)
    assert late.packets == []
    assert ha.packets == [fragment]


@pytest.mark.parametrize("mode", ["single", "prefix_wrap", "stap", "fu"])
def test_decoder_seed_uses_original_complete_idr_without_replaying_history(mode):
    protocol, _, ha, late = _protocol(retain_decoder_seed=True)
    sps, pps, idr = b"\x67\x42\x80\x1e\x80", b"\x68\xee", b"\x65\xb8\x99\x55"
    if mode == "single":
        packets = [_rtp_packet(1, 100, sps), _rtp_packet(2, 100, pps),
                   _rtp_packet(3, 100, idr, marker=True)]
    elif mode == "prefix_wrap":
        packets = [_rtp_packet(65534, 90, sps, marker=True),
                   _rtp_packet(65535, 91, pps, marker=True),
                   _rtp_packet(0, 100, idr, marker=True)]
    elif mode == "stap":
        packets = [_rtp_packet(1, 100, _stap_a(sps, pps, idr), marker=True)]
    else:
        packets = [_rtp_packet(1, 100, _stap_a(sps, pps)),
                   _rtp_packet(2, 100, _fu_a(5, idr[1:2], start=True)),
                   _rtp_packet(3, 100, _fu_a(5, idr[2:3])),
                   _rtp_packet(4, 100, _fu_a(5, idr[3:], end=True), marker=True)]
    for packet in packets:
        protocol.datagram_received(packet, ("127.0.0.1", 1))
    assert protocol.decoder_seed() == b"".join(b"\0\0\0\1"+nal for nal in (sps, pps, idr))
    # The independent seed accessor must not send anything to either RTP sink.
    assert ha.packets == packets and late.packets == []
    tail = _rtp_packet((int.from_bytes(packets[-1][2:4], "big")+1)&65535,
                       200, b"\x41\xc0", marker=True)
    protocol.datagram_received(tail, ("127.0.0.1", 1))
    protocol.activate_output_port(18099)
    assert late.packets == []  # the old gap protection remains active
    assert protocol.decoder_seed() is not None


@pytest.mark.parametrize("bad", ["gap", "unfinished", "not_first_slice", "foreign_ssrc", "bad_stap", "mixed_vcl"])
def test_decoder_seed_rejects_malformed_or_wrong_access_unit(bad):
    cache = h264._H264BootstrapCache(retain_decoder_seed=True)
    sps, pps = b"\x67\x42\x80\x1e\x80", b"\x68\xee"
    prefix = [_rtp_packet(1, 100, sps), _rtp_packet(2, 100, pps)]
    if bad == "gap":
        tail = [_rtp_packet(3, 100, _fu_a(5, b"\x88", start=True)),
                _rtp_packet(5, 100, _fu_a(5, b"x", end=True), marker=True)]
    elif bad == "unfinished":
        tail = [_rtp_packet(3, 100, _fu_a(5, b"\x88", start=True), marker=True)]
    elif bad == "not_first_slice":
        tail = [_rtp_packet(3, 100, b"\x65\x40", marker=True)]
    elif bad == "foreign_ssrc":
        tail = [_rtp_packet(3, 100, b"\x65\xb8", marker=True, ssrc=1)]
    elif bad == "bad_stap":
        tail = [_rtp_packet(3, 100, b"\x78\x00\x02\x65", marker=True)]
    else:
        tail = [_rtp_packet(3, 100, b"\x65\xb8"),
                _rtp_packet(4, 100, b"\x41\xc0", marker=True)]
    for packet in prefix + tail:
        cache.observe_packet(packet)
    assert cache.decoder_seed() is None


@pytest.mark.parametrize("change", ["ssrc", "sps", "pps"])
def test_decoder_seed_invalidates_for_owner_stream_identity_change_even_after_revert(change):
    cache = h264._H264BootstrapCache(retain_decoder_seed=True)
    sps, pps, idr = b"\x67\x42\x80\x1e\x80", b"\x68\xee", b"\x65\xb8"
    au = _stap_a(sps, pps, idr)
    cache.observe_packet(_rtp_packet(1, 100, au, marker=True))
    assert cache.decoder_seed() is not None
    if change == "ssrc":
        changed = _rtp_packet(2, 200, b"\x41\xc0", marker=True, ssrc=1)
    elif change == "sps":
        changed = _rtp_packet(2, 200, b"\x67\x42\x80\x1f\x80", marker=True)
    else:
        changed = _rtp_packet(2, 200, b"\x68\xef", marker=True)
    cache.observe_packet(changed)
    assert cache.decoder_seed() is None
    cache.observe_packet(_rtp_packet(3, 300, au, marker=True))
    assert cache.decoder_seed() is None


def test_decoder_seed_is_frozen_before_current_recovery_not_replaced_by_later_idr():
    cache = h264._H264BootstrapCache(retain_decoder_seed=True)
    sps, pps = b"\x67\x42\x80\x1e\x80", b"\x68\xee"
    cache.observe_packet(_rtp_packet(1, 100, _stap_a(sps, pps, b"\x65\xb8\x01"), marker=True))
    first = cache.decoder_seed()
    assert first is not None
    cache.observe_packet(_rtp_packet(2, 200, _stap_a(sps, pps, b"\x65\xb8\x02"), marker=True))
    assert cache.decoder_seed() == first


def test_decoder_seed_cannot_be_created_after_first_recovery_seen():
    cache = h264._H264BootstrapCache(retain_decoder_seed=True)
    sps, pps = b"\x67\x42\x80\x1e\x80", b"\x68\xee"
    cache.observe_packet(_rtp_packet(1, 100, _stap_a(sps, pps, h264.build_recovery_point_sei_nal(), b"\x41\xb8"), marker=True))
    cache.observe_packet(_rtp_packet(2, 200, _stap_a(sps, pps, b"\x65\xb8"), marker=True))
    assert cache.decoder_seed() is None


@pytest.mark.parametrize("bad", [b"\x67\x42\x80\x1f\x80", b"\x78\x00\x04\x67\x42"])
def test_decoder_seed_rejects_reordered_changed_or_malformed_parameter_packet(bad):
    cache = h264._H264BootstrapCache(retain_decoder_seed=True)
    au = _stap_a(b"\x67\x42\x80\x1e\x80", b"\x68\xee", b"\x65\xb8")
    cache.observe_packet(_rtp_packet(10, 100, au, marker=True))
    assert cache.decoder_seed() is not None
    cache.observe_packet(_rtp_packet(9, 90, bad, marker=True))
    cache.observe_packet(_rtp_packet(11, 200, au, marker=True))
    assert cache.decoder_seed() is None


def test_decoder_seed_invalidates_for_reordered_earlier_recovery():
    cache = h264._H264BootstrapCache(retain_decoder_seed=True)
    sps, pps = b"\x67\x42\x80\x1e\x80", b"\x68\xee"
    cache.observe_packet(_rtp_packet(10, 200, _stap_a(sps, pps, b"\x65\xb8"), marker=True))
    assert cache.decoder_seed() is not None
    cache.observe_packet(_rtp_packet(8, 100, _stap_a(sps, pps, h264.build_recovery_point_sei_nal(), b"\x41\xb8"), marker=True))
    assert cache.decoder_seed() is None


@pytest.mark.parametrize("kind", [19, 20, 21])
def test_seed_and_recovery_reject_extension_vcl_nal(kind):
    sps, pps = b"\x67\x42\x80\x1e\x80", b"\x68\xee"
    extended = bytes([kind, 0x88])
    cache = h264._H264BootstrapCache(retain_decoder_seed=True)
    cache.observe_packet(_rtp_packet(1, 100, _stap_a(sps, pps, b"\x65\xb8", extended), marker=True))
    assert cache.decoder_seed() is None
    assert not h264.is_h264_intra_recovery_access_unit([sps, pps, h264.build_recovery_point_sei_nal(), b"\x41\xb8", extended])


def _test_seed_pps(pid, sid=0):
    bits = h264._BitWriter()
    bits.write_ue(pid); bits.write_ue(sid)
    bits.write_bit(0); bits.write_bit(0); bits.write_ue(0)
    return b"\x68" + bits.rbsp_bytes()


def test_decoder_seed_actual_distinct_pps_ids_same_sps_permitted():
    # Parameter-set metadata from the observed 320x240 Baseline stream; no
    # camera pixels, recorded slice, or private capture is in this fixture.
    sps = bytes.fromhex("6742801e89954283f401")
    pps1, pps2 = bytes.fromhex("6853839dc8"), bytes.fromhex("687386dc80")
    idr, recovery = b"\x65\xb4", b"\x41\xb6"  # intra slices referencing PPS 1 / 2
    seed_nals = [sps, pps1, idr]
    live_nals = [sps, pps2, h264.build_recovery_point_sei_nal(), recovery]
    cache = h264._H264BootstrapCache(retain_decoder_seed=True)
    cache.observe_packet(_rtp_packet(1, 100, _stap_a(*seed_nals), marker=True))
    seed = cache.decoder_seed()
    assert seed is not None
    cache.observe_packet(_rtp_packet(2, 200, _stap_a(*live_nals), marker=True))
    assert cache.decoder_seed() == seed
    assert h264.compatible_h264_seed_parameters(seed_nals, live_nals)
    assert not h264.compatible_h264_seed_parameters(seed_nals, live_nals[:-1]+[b"\x41\xb4"])
    assert not h264.compatible_h264_seed_parameters(seed_nals, [sps, pps1, pps2, recovery])
    assert not h264.compatible_h264_seed_parameters(seed_nals, [sps, pps1+b"\x01", idr])
    cache.observe_packet(_rtp_packet(3, 300, pps2+b"\x01", marker=True))
    assert cache.decoder_seed() is None


@pytest.mark.parametrize("reason", ["unknown_sps", "fifth_id", "redefine_before_seed", "wrong_slice_pps"])
def test_decoder_seed_pps_binding_and_bounded_identity(reason):
    sps = b"\x67\x42\x80\x1e\x80"
    pps0 = _test_seed_pps(0)
    cache = h264._H264BootstrapCache(retain_decoder_seed=True)
    if reason == "redefine_before_seed":
        cache.observe_packet(_rtp_packet(1, 100, _stap_a(sps, pps0), marker=True))
        cache.observe_packet(_rtp_packet(2, 200, _stap_a(sps, pps0+b"a", b"\x65\xb8"), marker=True))
    elif reason == "wrong_slice_pps":
        cache.observe_packet(_rtp_packet(1, 100, _stap_a(sps, pps0, b"\x65\xb4"), marker=True))
    else:
        cache.observe_packet(_rtp_packet(1, 100, _stap_a(sps, pps0, b"\x65\xb8"), marker=True))
        assert cache.decoder_seed() is not None
        if reason == "unknown_sps":
            cache.observe_packet(_rtp_packet(2, 200, _test_seed_pps(1, 1), marker=True))
        else:
            for i in range(1, 5):
                cache.observe_packet(_rtp_packet(i+1, 100+i*100, _test_seed_pps(i), marker=True))
    assert cache.decoder_seed() is None


def test_input_summary_reports_forward_holes_and_late_packets_without_filtering(caplog):
    protocol, _, ha, late = _protocol()
    frames = [_rtp_packet(seq, 90000+i*3600, b"\x61\x88", marker=True)
              for i, seq in enumerate([65534, 65535, 0, 3, 2, 3, 4])]
    with caplog.at_level(logging.INFO, logger="custom_components.comelit.h264_recovery"):
        for packet in frames:
            protocol.datagram_received(packet, ("127.0.0.1", 1))
        protocol.datagram_received(_rtp_packet(100, 120000, b"\x61\x88", marker=True, ssrc=8), ("127.0.0.1", 1))
        protocol.emit_input_summary()
    assert len(ha.packets) == 8 and late.packets == []
    line = next(r.message for r in caplog.records if "input_rtp_summary" in r.message)
    assert "gap_events=1 gap_slots=2 late_or_duplicate=2 ssrc_changes=1 fanout_send_errors=0" in line


def test_four_attached_sinks_and_ha_receive_one_upstream_without_cross_teardown():
    ports = (17999, 18099, 18399, 18499, 18599)
    optional_ports = ports[1:]
    sinks = [_FakeDatagramTransport() for _ in ports]
    protocol = h264.RecoveryRtpShimProtocol(
        h264.H264RecoveryRewriter(), sinks, output_ports=ports,
        inactive_output_ports=optional_ports,
    )
    first = _rtp_packet(100, 90_000, b"\x65\x88", marker=True)
    protocol.datagram_received(first, ("127.0.0.1", 1))
    for port in optional_ports:
        assert protocol.activate_output_port(port)
    live = _rtp_packet(101, 180_000, b"\x41\xa1", marker=True)
    protocol.datagram_received(live, ("127.0.0.1", 1))
    assert all(sink.packets == [first, live] for sink in sinks)
    assert protocol.deactivate_output_port(ports[2])
    next_live = _rtp_packet(102, 270_000, b"\x41\xa2", marker=True)
    protocol.datagram_received(next_live, ("127.0.0.1", 1))
    assert sinks[2].packets == [first, live]
    assert all(sink.packets == [first, live, next_live]
               for index, sink in enumerate(sinks) if index != 2)


def test_optional_port_collision_does_not_prevent_required_ha_or_other_viewers():
    async def run():
        outputs = {}
        probes = []
        async def endpoint_factory(factory, *, local_addr=None, remote_addr=None):
            protocol = factory()
            if local_addr is not None:
                probes.append(local_addr[1])
                # Simulate another process occupying one viewer's RTCP neighbor.
                if local_addr[1] == 18400:
                    raise OSError("address in use")
            transport = _FakeDatagramTransport()
            if remote_addr is not None:
                outputs[remote_addr[1]] = transport
            return transport, protocol
        shim = h264.H264RecoveryRtpShim(
            input_port=17899, output_port=17999,
            output_ports=(17999, 18099, 18399, 18499, 18599),
            inactive_output_ports=(18099, 18399, 18499, 18599),
            optional_output_ports=(18099, 18399, 18499, 18599),
            endpoint_factory=endpoint_factory,
        )
        await shim.async_start()
        try:
            assert shim.running
            assert 18400 in probes
            assert shim.available_output_ports == (17999, 18099, 18499, 18599)
            assert 18399 not in outputs
            with pytest.raises(ValueError, match="unknown_output_port"):
                await shim.async_activate_output_port(18399)
            await shim.async_activate_output_port(18499)
            packet = _rtp_packet(100, 90_000, b"\x65\x88", marker=True)
            shim._protocol.datagram_received(packet, ("127.0.0.1", 1))
            assert outputs[17999].packets == [packet]
            assert outputs[18499].packets == [packet]
        finally:
            await shim.async_stop()
        assert shim.available_output_ports == ()
    asyncio.run(run())


def test_pending_join_skips_untouched_fu_tail_and_prejoin_late_packet():
    protocol, _, ha, late = _protocol()
    addr = ("127.0.0.1", 1)
    # A delta AU already in progress, with two fragmented slices.
    packets = [
        _rtp_packet(65533, 100, b"\x41\xc0", marker=True),
        _rtp_packet(65534, 200, _fu_a(1, b"\xc0", start=True)),
        _rtp_packet(65535, 200, _fu_a(1, b"x", end=True)),
        _rtp_packet(0, 200, _fu_a(1, b"\x40", start=True)),
        _rtp_packet(1, 200, _fu_a(1, b"x", end=True), marker=True),
        _rtp_packet(2, 300, _fu_a(1, b"\xc0", start=True)),
        _rtp_packet(3, 300, _fu_a(1, b"x", end=True), marker=True),
    ]
    for pkt in packets[:2]:
        protocol.datagram_received(pkt, addr)
    assert protocol.activate_output_port(18099)
    assert protocol.activate_output_port(18099)
    for pkt in packets[2:5]:
        protocol.datagram_received(pkt, addr)
    assert not late.packets
    protocol.datagram_received(packets[5], addr)
    # An old tail arrives after the new AU began. Only newly joined sink
    # excludes it; HA remains byte-for-byte unchanged.
    protocol.datagram_received(packets[4], addr)
    protocol.datagram_received(packets[6], addr)
    assert late.packets == packets[5:]
    assert ha.packets == [*packets[:6], packets[4], packets[6]]


def test_cold_pending_join_replays_first_complete_fragmented_idr():
    protocol, _, ha, late = _protocol()
    addr = ("127.0.0.1", 1)
    packets = [
        _rtp_packet(10, 100, _stap_a(b"\x67\x64", b"\x68\xee")),
        _rtp_packet(11, 100, _fu_a(5, b"\x88", start=True)),
        _rtp_packet(12, 100, _fu_a(5, b"x", end=True), marker=True),
    ]
    protocol.activate_output_port(18099)
    for pkt in packets[:-1]:
        protocol.datagram_received(pkt, addr)
        assert not late.packets
    protocol.datagram_received(packets[-1], addr)
    assert late.packets == ha.packets == packets
    live = _rtp_packet(13, 200, b"\x41\xc0", marker=True)
    protocol.datagram_received(live, addr)
    assert late.packets == [*packets, live]


@pytest.mark.parametrize("defect", ["gap", "marker_on_start", "bad_stap", "ssrc", "orphan"])
def test_pending_join_requires_proven_contiguous_boundary(defect):
    protocol, _, ha, late = _protocol()
    addr = ("127.0.0.1", 1)
    prior = _rtp_packet(10, 100, b"\x41\xc0", marker=True)
    protocol.datagram_received(prior, addr)
    protocol.activate_output_port(18099)
    if defect == "gap":
        bad = _rtp_packet(12, 200, _fu_a(1, b"\xc0", start=True))
        boundary = _rtp_packet(13, 200, _fu_a(1, b"x", end=True), marker=True)
    elif defect == "marker_on_start":
        bad = _rtp_packet(11, 200, _fu_a(1, b"\xc0", start=True), marker=True)
        boundary = _rtp_packet(12, 300, b"\x41\xc0", marker=True)
    elif defect == "bad_stap":
        bad = _rtp_packet(11, 200, b"\x78\x00\x10\x41", marker=True)
        boundary = _rtp_packet(12, 300, b"\x41\xc0", marker=True)
    elif defect == "ssrc":
        bad = _rtp_packet(11, 200, _fu_a(1, b"\xc0", start=True), ssrc=3)
        boundary = _rtp_packet(12, 200, _fu_a(1, b"x", end=True), marker=True, ssrc=3)
    else:
        bad = _rtp_packet(11, 200, _fu_a(1, b"x"))
        boundary = _rtp_packet(12, 200, _fu_a(1, b"y", end=True), marker=True)
    protocol.datagram_received(bad, addr)
    protocol.datagram_received(boundary, addr)
    assert not late.packets
    parsed = h264._parse_rtp(boundary)
    future = _rtp_packet((parsed.sequence+1)&65535, 400, b"\x41\xc0", marker=True,
                         ssrc=parsed.ssrc)
    protocol.datagram_received(future, addr)
    assert late.packets == [future]
    assert ha.packets == [prior, bad, boundary, future]


@pytest.mark.parametrize("action", ["revoke", "deactivate", "exception"])
def test_pending_guard_revocation_or_retirement_cannot_send_then_rearm(action):
    protocol, _, ha, late = _protocol()
    addr = ("127.0.0.1", 1)
    current = True
    def guard():
        if not current and action == "exception":
            raise RuntimeError("stale principal")
        return current
    first = _rtp_packet(10, 100, _fu_a(1, b"\xc0", start=True))
    end = _rtp_packet(11, 100, _fu_a(1, b"x", end=True), marker=True)
    live = _rtp_packet(12, 200, b"\x41\xc0", marker=True)
    next_live = _rtp_packet(13, 300, b"\x41\xc0", marker=True)
    protocol.datagram_received(first, addr)
    assert protocol.activate_output_port(18099, still_current=guard)
    current = False
    if action == "deactivate":
        assert protocol.deactivate_output_port(18099)
    for pkt in (end, live):
        protocol.datagram_received(pkt, addr)
    assert not late.packets
    assert protocol.activate_output_port(18099, still_current=lambda: True)
    protocol.datagram_received(next_live, addr)
    assert late.packets == [next_live]
    assert ha.packets == [first, end, live, next_live]


@pytest.mark.parametrize("recovery", [False, True])
def test_cold_pending_preserves_aud_and_parameter_order_at_sole_random_access(recovery):
    protocol, _, ha, late = _protocol()
    addr = ("127.0.0.1", 1)
    packets = [
        _rtp_packet(65533, 100, b"\x09\xf0"),
        _rtp_packet(65534, 100, b"\x67\x64\x00\x29"),
        _rtp_packet(65535, 100, b"\x68\xee"),
    ]
    if recovery:
        packets += [
            _rtp_packet(0, 100, h264.build_recovery_point_sei_nal()),
            _rtp_packet(1, 100, _fu_a(1, b"\xb8", start=True)),
            _rtp_packet(2, 100, _fu_a(1, b"x", end=True), marker=True),
        ]
    else:
        packets += [
            _rtp_packet(0, 100, _fu_a(5, b"\xb8", start=True)),
            _rtp_packet(1, 100, _fu_a(5, b"x", end=True), marker=True),
        ]
    protocol.activate_output_port(18099)
    for pkt in packets[:-1]:
        protocol.datagram_received(pkt, addr)
        assert not late.packets
    protocol.datagram_received(packets[-1], addr)
    assert late.packets == ha.packets == packets


def test_explicit_activation_preserves_aud_before_inband_parameters():
    protocol, _, ha, late = _protocol()
    packets = [
        _rtp_packet(1, 100, b"\x09\xf0"),
        _rtp_packet(2, 100, b"\x67\x64"),
        _rtp_packet(3, 100, b"\x68\xee"),
        _rtp_packet(4, 100, b"\x65\x88", marker=True),
    ]
    for pkt in packets:
        protocol.datagram_received(pkt, ("127.0.0.1", 1))
    protocol.activate_output_port(18099)
    assert late.packets == ha.packets == packets


def test_pending_at_marked_parameter_prefix_does_not_lose_sps_pps():
    protocol, _, ha, late = _protocol()
    addr = ("127.0.0.1", 1)
    # Both parameter packets are already present but the IDR is not.
    packets = [
        _rtp_packet(1, 100, b"\x67\x64", marker=True),
        _rtp_packet(2, 100, b"\x68\xee", marker=True),
        _rtp_packet(3, 200, _fu_a(5, b"\x88", start=True)),
        _rtp_packet(4, 200, _fu_a(5, b"x", end=True), marker=True),
    ]
    for pkt in packets[:2]:
        protocol.datagram_received(pkt, addr)
    protocol.activate_output_port(18099)
    assert not late.packets
    protocol.datagram_received(packets[2], addr)
    assert late.packets == packets[:3]
    protocol.datagram_received(packets[3], addr)
    assert late.packets == ha.packets == packets


def test_parameter_prefix_never_splices_prior_rtp_sequence_epoch():
    cache = h264._H264BootstrapCache()
    # Sparse observations can traverse a full wrap without retaining media.
    old_sps = _rtp_packet(65000, 100, b"\x67\x64", marker=True)
    cache.observe_packet(old_sps)
    for seq, ts in ((1000, 200), (20000, 300), (40000, 400), (65000, 500)):
        cache.observe_packet(_rtp_packet(seq, ts, b"\x41\xc0", marker=True))
    next_live = h264._parse_rtp(_rtp_packet(65001, 600, b"\x41\xc0", marker=True))
    assert cache.can_start_live(next_live)
    assert cache.adjacent_parameter_prefix(next_live) == ()
    complete = cache.observe_packet(_rtp_packet(65001, 600, b"\x65\x88", marker=True),
                                    collect_complete=True)
    assert cache.activation_snapshot(complete) == ()


def test_cached_idr_identity_cannot_alias_after_sequence_and_timestamp_reuse():
    cache = h264._H264BootstrapCache()
    cache.observe_packet(_rtp_packet(65000, 100, b"\x65\x88", marker=True))
    assert cache.activation_snapshot()
    for seq, ts in ((1000, 200), (20000, 300), (40000, 400), (65000, 100)):
        cache.observe_packet(_rtp_packet(seq, ts, b"\x41\xc0", marker=True))
    assert cache.activation_snapshot() == ()


def test_pending_admission_guard_not_polled_for_every_dropped_fragment():
    protocol, _, ha, late = _protocol()
    addr = ("127.0.0.1", 1)
    calls = 0

    def guard():
        nonlocal calls
        calls += 1
        return True

    protocol.datagram_received(_rtp_packet(1, 100, _fu_a(1, b"\xc0", start=True)), addr)
    protocol.activate_output_port(18099, still_current=guard)
    assert calls == 1
    for sequence in range(2, 102):
        protocol.datagram_received(_rtp_packet(sequence, 100, _fu_a(1, b"x")), addr)
    protocol.datagram_received(_rtp_packet(102, 100, _fu_a(1, b"x", end=True), marker=True), addr)
    assert not late.packets and calls == 1
    live = _rtp_packet(103, 200, b"\x41\xc0", marker=True)
    protocol.datagram_received(live, addr)
    assert late.packets == [live] and calls == 2 and len(ha.packets) == 103
