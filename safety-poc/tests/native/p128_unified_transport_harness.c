/* Compile with generated comelit-v4.c and the listener's normal dependencies.
 * Only the wire and clock are substituted. No listener bootstrap is called. */
#include <assert.h>
#include <sys/wait.h>
#include <sys/prctl.h>
#include <sys/socket.h>

int harness_socket(int, int, int);
ssize_t harness_sendto(int, const void *, size_t, int,
    const struct sockaddr *, socklen_t);

#define RUN_DIR "."
#define main listener_main
#define pseudo_tcp_socket_send harness_tcp_send
#define pseudo_tcp_socket_get_error harness_tcp_error
#define pseudo_tcp_socket_notify_packet harness_tcp_notify
#define pseudo_tcp_socket_recv harness_tcp_recv
#define pseudo_tcp_socket_close harness_tcp_close
#define pseudo_tcp_socket_is_closed harness_tcp_is_closed
#define pseudo_tcp_socket_get_next_clock harness_tcp_next_clock
#define pseudo_tcp_socket_notify_clock harness_tcp_notify_clock
#define g_get_monotonic_time harness_time
#define nice_agent_send harness_ice_send
#define socket harness_socket
#define sendto harness_sendto
#include "comelit-v4.c"
#undef sendto
#undef socket
#undef g_get_monotonic_time
#undef nice_agent_send
#undef pseudo_tcp_socket_notify_clock
#undef pseudo_tcp_socket_get_error
#undef pseudo_tcp_socket_get_next_clock
#undef pseudo_tcp_socket_is_closed
#undef pseudo_tcp_socket_close
#undef pseudo_tcp_socket_recv
#undef pseudo_tcp_socket_notify_packet
#undef pseudo_tcp_socket_send
#undef main

static guint8 sent_frame[512];
static guint sent_length, sends, forwarded, stops;
static gboolean block_write;
static unsigned notified;
static gint64 time_us = G_USEC_PER_SEC;
static int commands;
static PseudoTcpSocket *const stream = (PseudoTcpSocket *)&sent_frame;

static guint8 audio_datagram[180];
static guint audio_sends;

gint
harness_ice_send(NiceAgent *target, guint sid, guint component, guint len, const gchar *data)
{
    assert(target == agent && sid == stream_id && component == 1);
    assert(len == sizeof(audio_datagram));
    memcpy(audio_datagram, data, len);
    ++audio_sends;
    return len;
}

static guint graceful_closes;
static gboolean tcp_closed;
static guint drain_reads;

gint
harness_tcp_recv(PseudoTcpSocket *socket, gchar *bytes, size_t len)
{
    assert(socket == stream && bytes && len);
    ++drain_reads;
    return 0;
}

void
harness_tcp_close(PseudoTcpSocket *socket, gboolean force)
{
    assert(socket == stream && !force && pseudotcp_graceful_stop_started);
    ++graceful_closes;
}

gboolean
harness_tcp_is_closed(PseudoTcpSocket *socket)
{
    assert(socket == stream);
    return tcp_closed;
}

gboolean
harness_tcp_next_clock(PseudoTcpSocket *socket, guint64 *next)
{
    assert(socket == stream && next);
    return !tcp_closed;
}

void
harness_tcp_notify_clock(PseudoTcpSocket *socket)
{
    assert(socket == stream && pseudotcp_graceful_stop_started && !tcp_closed);
    tcp_closed = TRUE;
    pseudotcp_closed_cb(socket, 0, NULL);
}

gboolean
harness_tcp_notify(PseudoTcpSocket *socket, const gchar *bytes, guint32 len)
{
    assert(socket == stream && bytes && len);
    ++notified;
    return FALSE; /* A media datagram is invalid PseudoTCP input. */
}

static void
late_rtp(void)
{
    guint8 packet[38] = {0};
    write_le16(packet + 2, sizeof(packet) - 8);
    packet[8] = 0x80;
    packet[9] = 99;
    unsigned before = forwarded, notify_before = notified;
    gboolean video_seen = p80_video_profile_seen, audio_seen = p80_audio_profile_seen;
    recv_cb(NULL, stream_id, 1, sizeof(packet), (gchar *)packet, NULL);
    assert(!failed && forwarded == before && notified == notify_before);
    packet[9] = 8;
    recv_cb(NULL, stream_id, 1, sizeof(packet), (gchar *)packet, NULL);
    assert(!failed && forwarded == before && notified == notify_before);
    assert(!p80_media_forwarding_enabled);
    assert(video_seen == p80_video_profile_seen && audio_seen == p80_audio_profile_seen);
    /* Unsupported payloads, malformed packets and control traffic pass through. */
    packet[9] = 96;
    assert(!p128_drop_stopped_rtp(packet, sizeof(packet)));
    packet[9] = 99;
    write_le16(packet + 2, sizeof(packet) - 9);
    assert(!p128_drop_stopped_rtp(packet, sizeof(packet)));
    write_le16(packet + 2, sizeof(packet) - 8);
    packet[8] = 0;
    assert(!p128_drop_stopped_rtp(packet, sizeof(packet)));
    memset(packet, 0, sizeof(packet));
    assert(!p128_drop_stopped_rtp(packet, sizeof(packet)));
}

static guint partial_next_write;
static guint partial_written;

gint
harness_tcp_send(PseudoTcpSocket *socket, const gchar *bytes, guint32 len)
{
    assert(socket == stream && len <= sizeof(sent_frame));
    if (block_write)
        return -1;
    if (partial_next_write) {
        assert(!partial_written && partial_next_write < len);
        partial_written = partial_next_write;
        partial_next_write = 0;
        memcpy(sent_frame, bytes, partial_written);
        block_write = TRUE;
        return (gint)partial_written;
    }
    assert(partial_written + len <= sizeof(sent_frame));
    memcpy(sent_frame + partial_written, bytes, len);
    sent_length = partial_written + len;
    partial_written = 0;
    ++sends;
    if (len == 23 && read_le32(sent_frame + 4) == 0 &&
        memcmp(sent_frame + 16, "RTPC", 4) == 0)
        assert(access(p128_marker, F_OK) == 0);
    if (sent_length == 68 && read_le32(sent_frame + 4) == v4_ctpp_channel_id &&
        r35_read_be16(sent_frame + 16) == 0x0011 && sent_frame[18] == 0x94) {
        assert(read_le16(sent_frame + 24) ==
            (p128_attached_generation ? p128_attached_channel : preview.channel));
        ++stops;
    }
    return len;
}

gint
harness_tcp_error(PseudoTcpSocket *socket)
{
    assert(socket == stream && block_write);
    return EWOULDBLOCK;
}

gint64
harness_time(void)
{
    return time_us;
}

int
harness_socket(int domain, int type, int protocol)
{
    assert(domain == AF_INET && type == SOCK_DGRAM && protocol == 0);
    return 17;
}

ssize_t
harness_sendto(int fd, const void *buf, size_t len, int flags,
    const struct sockaddr *address, socklen_t address_length)
{
    const struct sockaddr_in *target = (const struct sockaddr_in *)address;
    const guint8 *rtp = buf;
    assert(fd == 17 && !flags && len == 13 && address_length == sizeof(*target));
    assert((rtp[1] == 99 && ntohs(target->sin_port) == 18199) ||
           (rtp[1] == 8 && ntohs(target->sin_port) == 18108));
    assert(target->sin_addr.s_addr == htonl(INADDR_LOOPBACK));
    ++forwarded;
    return len;
}

static void
tick(void)
{
    assert(stop_check_cb(NULL) == G_SOURCE_CONTINUE);
    assert(pseudo_tcp == stream && v4_listener_ready && v4_registered && !failed);
}

static void
command(const char *text)
{
    size_t length = strlen(text);
    assert(write(commands, text, length) == (ssize_t)length);
    tick();
}

static void
receive(guint32 channel, const guint8 *body, guint len)
{
    assert(post_ack_capture_len == 0);
    post_ack_capture[0] = 0;
    post_ack_capture[1] = 6;
    write_le16(post_ack_capture + 2, len);
    write_le32(post_ack_capture + 4, channel);
    memcpy(post_ack_capture + 8, body, len);
    post_ack_capture_len = len + 8;
    assert(p12_process_post_uaut());
    assert(post_ack_capture_len == 0 && !failed);
}

static void
peer_message(guint16 connection, guint8 flags, guint8 sequence, guint8 ack,
    const guint8 *inner, guint len)
{
    guint8 packet[72] = {0};
    guint trailer = 8u + (len + 3u) / 4u * 4u;
    packet[0] = flags;
    packet[1] = 0x18;
    r35_write_be16(packet + 2, connection);
    packet[4] = sequence;
    packet[5] = ack;
    r35_write_be16(packet + 6, len);
    if (len)
        memcpy(packet + 8, inner, len);
    memset(packet + trailer, 0xff, 4);
    memcpy(packet + trailer + 4, V4_ENTRANCE, sizeof(V4_ENTRANCE));
    memcpy(packet + trailer + 14, V4_FULL_ADDRESS, sizeof(V4_FULL_ADDRESS));
    receive(v4_ctpp_channel_id, packet, trailer + 24);
}

static void
peer_ctp(guint8 flags, guint8 sequence, guint8 ack, const guint8 *inner, guint len)
{
    peer_message(preview.connection ^ 0x8000u, flags, sequence, ack, inner, len);
}

static void
incoming_ring(guint16 connection, guint8 opaque)
{
    const guint8 invite[40] = {0, 1, 0x49, 0x49, opaque};
    peer_message(connection, 0xc0, 7, 0, invite, sizeof(invite));
}

static void
incoming_capabilities(guint16 connection)
{
    const guint8 capabilities[8] = {0, 3, 0x50, 0x07, 0x1b};
    peer_message(connection, R35_CTP_FLAG_DATA, 8, 0, capabilities, sizeof(capabilities));
}

static void
rtpc_response(guint16 opcode, guint16 channel)
{
    guint8 packet[12] = {0};
    write_le16(packet, opcode == 2 ? 0xabcd : 0x01ef);
    write_le16(packet + 2, opcode);
    write_le32(packet + 4, 4);
    write_le16(packet + 8, channel);
    receive(0, packet, sizeof(packet));
}

static void
expect_mediareq(guint8 action, guint16 channel)
{
    assert(sent_length == 68 && read_le32(sent_frame + 4) == v4_ctpp_channel_id);
    assert(r35_read_be16(sent_frame + 14) == 26);
    assert(r35_read_be16(sent_frame + 16) == 0x0011 && sent_frame[18] == action);
    assert(read_le16(sent_frame + 24) == channel);
}

static guint16
finish_preview_open(void)
{
    assert(access(p128_marker, F_OK) == 0 && preview.stage == PREVIEW_INVITE);
    assert(sent_length == 80 && read_le32(sent_frame + 4) == v4_ctpp_channel_id);
    assert(sent_frame[8] == 0xc0 && sent_frame[17] == 1);

    peer_ctp(0, 0, 1, NULL, 0);
    tick();
    assert(sent_length == 48 && r35_read_be16(sent_frame + 16) == 3);
    const guint8 capabilities[8] = {0, 3, 0x49, 0, 0x1b};
    peer_ctp(0x40, 0, 1, capabilities, sizeof(capabilities));
    assert(preview.stage == PREVIEW_PEER_CAPS && preview.peer_caps_seen && preview.ack == 1);
    peer_ctp(0, 1, 2, NULL, 0);
    assert(preview.local_caps_acked);
    tick();
    assert(sent_length == 40 && sent_frame[8] == 0);
    tick();
    assert(sent_length == 23 && read_le32(sent_frame + 4) == 0);
    assert(memcmp(sent_frame + 16, "RTPC", 4) == 0);
    guint16 channel = read_le16(sent_frame + 20);
    assert(channel && !p80_media_forwarding_enabled);
    const guint8 connect[2] = {0, 0x0c};
    guint8 early = preview.ack;
    peer_ctp(R35_CTP_FLAG_DATA, early, preview.sequence, connect, sizeof(connect));
    assert(preview.stage == PREVIEW_RTPC_REPLY && sent_length == 40);
    assert(sent_frame[13] == (guint8)(early + 1u));
    rtpc_response(2, channel);
    tick();
    expect_mediareq(0x14, channel);
    assert(preview.stage == PREVIEW_ACTIVE && p80_media_forwarding_enabled);
    return channel;
}

static guint16
open_preview(const char *start)
{
    command(start);
    return finish_preview_open();
}

static void
preview_door_press_target(const char *target)
{
    /* This file is in the isolated harness RUN_DIR ".". No signal or real
     * network calls: the exact native tick and writer run against mocks. */
    assert(g_file_set_contents(V4_DOOR_TARGET_FILE, target, -1, NULL));
    v4_door_signal_pending = 1;
    assert(v4_door_tick_cb(NULL) == G_SOURCE_CONTINUE);
    assert(access(V4_DOOR_TARGET_FILE, F_OK) != 0);
}

static void
preview_door_press(void)
{
    preview_door_press_target("entrance-preview:1");
}

static void
check_preview_door(void)
{
    unsigned before = sends;
    preview_door_press_target("entrance-preview:1");
    assert(sends == before && v4_door_stage == V4_DOOR_IDLE);
    assert(open_preview("open 1\n"));
    before = sends;
    preview_door_press_target("entrance");
    preview_door_press_target("entrance-preview:2");
    preview_door_press_target("entrance-preview:18446744073709551616");
    assert(sends == before && v4_door_stage == V4_DOOR_IDLE);
    preview.refresh_pending = TRUE;
    preview_door_press();
    assert(sends == before && v4_door_stage == V4_DOOR_IDLE);
    preview.refresh_pending = FALSE;

    /* A short write cannot commit the transaction cursor. */
    preview.sequence = 255;
    guint8 ack = preview.ack;
    partial_next_write = 7;
    preview_door_press();
    assert(p12_tx_pending && p12_tx_kind == P12_TX_PREVIEW_DOOR &&
        preview.sequence == 255 && sends == before &&
        preview_door_generation == preview.generation);
    /* A second native signal, even if manually present, cannot reset or queue. */
    preview_door_press();
    assert(p12_tx_pending && preview.sequence == 255 && sends == before &&
        v4_door_stage == V4_DOOR_SENDING);
    block_write = FALSE;
    assert(p12_flush_tx());
    assert(sends == before + 1 && !p12_tx_pending && preview.sequence == 0 &&
        v4_door_writes_sent == 1 && preview_door_waiting);
    assert(sent_length == 8 + R66_CALL_TIME_DOOR_PACKET_LEN);
    assert(read_le32(sent_frame + 4) == v4_ctpp_channel_id);
    assert(r35_read_be16(sent_frame + 10) == preview.connection);
    assert(sent_frame[12] == 255 && sent_frame[13] == ack);
    assert(r35_read_be16(sent_frame + 14) == R66_CALL_TIME_DOOR_INNER_LEN);
    assert(r35_read_be16(sent_frame + 16) == R66_CALL_TIME_DOOR_OPCODE);
    assert(memcmp(sent_frame + 18, preview_peer, 10) == 0);
    assert(memcmp(sent_frame + 36, preview_local, 10) == 0);
    assert(sent_frame[28] == R66_CALL_TIME_DOOR_RELAY_ENTRANCE);
    preview_door_press();
    assert(sends == before + 1 && preview_door_waiting && preview.sequence == 0);
    time_us = preview_door_settle_until;
    assert(v4_door_tick_cb(NULL) == G_SOURCE_CONTINUE);
    assert(v4_door_stage == V4_DOOR_IDLE && !preview_door_generation);
    /* A separate manual operation advances the newly committed cursor. */
    preview_door_press();
    assert(sends == before + 2 && preview.sequence == 1 && preview_door_waiting);
    time_us = preview_door_settle_until;
    assert(v4_door_tick_cb(NULL) == G_SOURCE_CONTINUE);
    assert(v4_door_stage == V4_DOOR_IDLE);
    preview.stop_requested = TRUE;
    preview_door_press();
    assert(sends == before + 2 && v4_door_stage == V4_DOOR_IDLE);
    preview.stop_requested = FALSE;
    /* Stale completion is a bounded unknown, and never advances a different
     * owner cursor or falls back to the standalone profile. */
    partial_next_write = 7;
    preview_door_press();
    assert(p12_tx_pending && preview_door_generation);
    ++preview.sequence; /* Model a stale cursor while write is incomplete. */
    guint8 stale = preview.sequence;
    block_write = FALSE;
    (void)p12_flush_tx();
    assert(sends == before + 3 && preview.sequence == stale &&
        failed && !preview_door_generation);
    printf("PREVIEW_DOOR_HARNESS=PASS\n");
}

static void
check_preview_control_ack(void)
{
    const guint8 connect[2] = {0, 0x0c};
    guint8 sequence = preview.ack;
    guint8 acknowledged = (guint8)(sequence + 1u);
    guint8 tx_sequence = preview.sequence;
    unsigned before = sends;
    PreviewStage stage = preview.stage;

    peer_ctp(R35_CTP_FLAG_DATA, sequence, (guint8)(tx_sequence - 1u),
        connect, sizeof(connect));
    assert(sends == before + 1 && preview.ack == acknowledged);
    assert(preview.stage == stage && preview.sequence == tx_sequence);
    assert(!preview.released && !preview.peer_release_pending && p128_reserved);
    assert(sent_length == 40 && sent_frame[8] == 0);
    assert(r35_read_be16(sent_frame + 10) == preview.connection);
    assert(sent_frame[12] == tx_sequence && sent_frame[13] == acknowledged);
    assert(r35_read_be16(sent_frame + 14) == 0);
    assert(memcmp(sent_frame + 16, "\xff\xff\xff\xff", 4) == 0);
    assert(memcmp(sent_frame + 20, preview_local, sizeof(preview_local)) == 0);
    assert(memcmp(sent_frame + 30, preview_peer, sizeof(preview_peer)) == 0);

    /* A real EWOULDBLOCK leaves the framed ACK pending for duplicate coalescing. */
    guint seen = preview.control_ack_seen;
    guint rejected = preview.control_ack_rejected;
    guint queued = preview.control_ack_queued;
    guint flushed = preview.control_ack_flushed;
    block_write = TRUE;
    before = sends;
    peer_ctp(R35_CTP_FLAG_DATA, sequence, tx_sequence, connect,
             sizeof(connect));
    assert(sends == before && p12_tx_pending &&
           p12_tx_kind == P12_TX_PREVIEW_CONTROL_ACK && p12_tx_offset == 0);
    uint8_t pending_packet[P12_TX_MAX];
    unsigned pending_length = p12_tx_len;
    assert(pending_length == 40);
    memcpy(pending_packet, p12_tx, pending_length);

    peer_ctp(R35_CTP_FLAG_DATA, sequence, tx_sequence, connect,
             sizeof(connect));
    assert(sends == before && p12_tx_pending &&
           p12_tx_kind == P12_TX_PREVIEW_CONTROL_ACK &&
           p12_tx_len == pending_length && p12_tx_offset == 0 &&
           memcmp(p12_tx, pending_packet, pending_length) == 0);
    assert(preview.stage == stage && preview.sequence == tx_sequence &&
           preview.ack == acknowledged && p128_reserved);
    block_write = FALSE;
    assert(p12_flush_tx());
    assert(preview.control_ack_seen == seen + 2 && preview.control_ack_rejected == rejected &&
           preview.control_ack_queued == queued + 1 && preview.control_ack_flushed == flushed + 1);
    assert(sends == before + 1 && sent_length == pending_length &&
           memcmp(sent_frame, pending_packet, pending_length) == 0);
    assert(!p12_tx_pending && preview.ack == acknowledged && p128_reserved);

    before = sends;
    peer_ctp(R35_CTP_FLAG_DATA, sequence, tx_sequence, connect, sizeof(connect));
    assert(sends == before + 1 && preview.ack == acknowledged);
    assert(sent_frame[12] == tx_sequence && sent_frame[13] == acknowledged);
    assert(!preview.released && !preview.peer_release_pending && p128_reserved);

    before = sends;
    peer_ctp(R35_CTP_FLAG_DATA, (guint8)(acknowledged + 1u), tx_sequence,
        connect, sizeof(connect));
    assert(sends == before && preview.ack == acknowledged);
    peer_ctp(R35_CTP_FLAG_DATA, (guint8)(acknowledged - 2u), tx_sequence,
        connect, sizeof(connect));
    assert(sends == before && preview.ack == acknowledged);
    const guint8 other[2] = {0, 0x0d};
    peer_ctp(R35_CTP_FLAG_DATA, acknowledged, tx_sequence, other, sizeof(other));
    assert(sends == before && preview.ack == acknowledged);
}

static void
check_b31_control_replay(void)
{
    const guint8 connect[2] = {0, 0x0c};
    guint8 short_open[10] = {0, 0x11, 0x18, 0x02};
    write_le16(short_open + 8, 201);
    guint8 sequence = preview.ack;
    guint8 local = preview.sequence;
    unsigned before = sends;
    block_write = TRUE;
    peer_ctp(R35_CTP_FLAG_DATA, sequence, (guint8)(local - 1u), connect, sizeof(connect));
    assert(p12_tx_pending && preview.ack == (guint8)(sequence + 1u));
    peer_ctp(R35_CTP_FLAG_DATA, sequence, local, connect, sizeof(connect));
    for (unsigned copy = 0; copy != 5; ++copy)
        peer_ctp(R35_CTP_FLAG_DATA, (guint8)(sequence + 1u), local,
            short_open, sizeof(short_open));
    assert(preview.ack == (guint8)(sequence + 2u));
    assert(preview.peer_short_channel == 201 && sends == before);
    block_write = FALSE;
    assert(p12_flush_tx());
    tick();
    assert(sends == before + 2 && sent_frame[13] == preview.ack);
    assert(preview.sequence == local && preview.peer_short_channel == 201);

    before = sends;
    peer_ctp(R35_CTP_FLAG_DATA, preview.ack, local, NULL, 0);
    assert(sends == before + 1 && sent_frame[13] == preview.ack);
    assert(preview.ack == (guint8)(sequence + 2u) && preview.sequence == local);
    short_open[2] = 0x98;
    write_le16(short_open + 8, 202);
    peer_ctp(R35_CTP_FLAG_DATA, preview.ack, local, short_open, sizeof(short_open));
    assert(preview.ack == (guint8)(sequence + 2u) && preview.peer_short_channel == 201);
    short_open[2] = 0x18;
    short_open[3] = 0x82;
    peer_ctp(R35_CTP_FLAG_DATA, preview.ack, local, short_open, sizeof(short_open));
    assert(preview.ack == (guint8)(sequence + 2u) && preview.peer_short_channel == 201);
    short_open[3] = 0x02;
    peer_ctp(R35_CTP_FLAG_DATA, preview.ack, local, short_open, sizeof(short_open));
    assert(preview.ack == (guint8)(sequence + 3u) && preview.peer_short_channel == 202);
    short_open[2] = 0x98;
    write_le16(short_open + 8, 0);
    peer_ctp(R35_CTP_FLAG_DATA, preview.ack, local, short_open, sizeof(short_open));
    assert(preview.ack == (guint8)(sequence + 4u) && !preview.peer_short_channel);
    assert(!preview.released && !preview.stop_requested && p128_reserved);
}

static guint16
open_preview_audio_rx(guint16 peer_channel)
{
    char line[64];
    snprintf(line, sizeof(line), "audio r p%llu\n", (unsigned long long)preview.generation);
    command(line);
    guint16 rx_channel = p139_rx.channel;
    assert(p139_rx.stage == AUDIO_OPEN_WAIT && rx_channel && rx_channel != peer_channel);
    rtpc_response(2, peer_channel);
    assert(p139_rx.stage == AUDIO_OPEN_WAIT);
    rtpc_response(2, rx_channel);
    tick();
    assert(p139_rx.stage == AUDIO_RX && r35_read_be16(sent_frame + 14) == 10 &&
        sent_frame[18] == 0x18 && read_le16(sent_frame + 24) == rx_channel);
    return rx_channel;
}

static void
preview_audio_frame(unsigned revision, gint64 expires, char nibble)
{
    char line[400], frame[2 * P139_SAMPLES + 1];
    memset(frame, nibble, sizeof(frame) - 1);
    frame[sizeof(frame) - 1] = 0;
    snprintf(line, sizeof(line), "audio t p%llu %u %lld %s\n",
        (unsigned long long)preview.generation, revision, (long long)expires, frame);
    command(line);
}

static guint16
check_preview_audio(guint16 *local_rx)
{
    const gint64 original_time = time_us;
    p139_audio_ice_state(NICE_COMPONENT_STATE_READY);
    guint16 peer_channel = preview.channel + 211;
    guint8 open[15] = {0xcd, 0xab, 1, 0, 7, 0, 0, 0, 'R', 'T', 'P', 'C'};
    write_le16(open + 12, peer_channel);
    open[14] = 1;
    receive(0, open, sizeof(open));
    tick();
    assert(sent_length == 20 && read_le16(sent_frame + 16) == peer_channel &&
        read_le16(sent_frame + 10) == 2 && !p139_tx.channel);

    guint8 short_req[10] = {0, 0x11, 0x18, 2};
    write_le16(short_req + 8, peer_channel);
    peer_message(preview.connection ^ 0x8001u, R35_CTP_FLAG_DATA, preview.ack,
        preview.sequence, short_req, sizeof(short_req));
    tick();
    assert(!p139_tx.channel);
    peer_ctp(R35_CTP_FLAG_DATA, preview.ack, preview.sequence, short_req, sizeof(short_req));
    tick();
    assert(p139_tx.channel == peer_channel && !audio_sends);
    assert(!p139_tx.packets && !p139_tx.last_sent);

    const unsigned revision = p139_tx.revision;
    char line[64];
    p139_tx.sequence = 65535;
    p139_tx.timestamp = 0xffffff60u;
    guint32 ssrc = p139_tx.ssrc;
    preview_audio_frame(revision, time_us + 60000, '5');
    assert(audio_sends == 1 && audio_datagram[0] == 0 && audio_datagram[1] == 6);
    assert(read_le16(audio_datagram + 2) == 172 && read_le16(audio_datagram + 4) == peer_channel);
    assert(!read_le16(audio_datagram + 6) && audio_datagram[8] == 0x80 &&
        audio_datagram[9] == 8 && r35_read_be16(audio_datagram + 10) == 65535);
    assert(audio_datagram[20] == 0x55 && p139_tx.sequence == 0 && p139_tx.timestamp == 0);
    assert(p139_tx.packets == 1 && p139_tx.last_sent == time_us);
    preview_audio_frame(revision, time_us + 60000, '5');
    preview_audio_frame(revision, time_us + 60000, 'a');
    assert(audio_sends == 1 && p139_tx.count == 2);
    snprintf(line, sizeof(line), "audio m p%llu\n", (unsigned long long)preview.generation);
    command(line);
    assert(!p139_tx.count);
    assert(p139_tx.packets == 1 && !p139_tx.last_sent);
    time_us += 4 * P139_FRAME_US;
    tick();
    assert(audio_sends == 1 && !p139_tx.count && p139_tx.ssrc == ssrc && p139_tx.sequence == 0);
    preview_audio_frame(revision, time_us + 60000, '5');
    assert(audio_sends == 2 && r35_read_be16(audio_datagram + 10) == 0 &&
        p139_tx.sequence == 1 && p139_tx.timestamp == P139_SAMPLES);

    /* Two frames arrive on adjacent 512-sample callbacks. A late poll
     * must keep both in order and preserve the next 20 ms deadline. */
    const gint64 start = time_us;
    time_us = start + 11000;
    preview_audio_frame(revision, time_us + 60000, '1');
    assert(audio_sends == 2);
    time_us = start + 22000;
    preview_audio_frame(revision, time_us + 60000, '2');
    assert(audio_sends == 3 && audio_datagram[20] == 0x11);
    time_us = start + 39999;
    tick();
    assert(audio_sends == 3);
    time_us = start + 40000;
    tick();
    assert(audio_sends == 4 && audio_datagram[20] == 0x22);

    time_us += 5000;
    preview_audio_frame(revision, time_us + 15000, '3');
    time_us = start + 60000;
    tick();
    assert(audio_sends == 4 && !p139_tx.count);
    preview_audio_frame(revision, time_us + 60000, '4');
    assert(audio_sends == 5 && audio_datagram[20] == 0x44);
    time_us += 5000;
    for (char nibble = '5'; nibble <= '8'; ++nibble)
        preview_audio_frame(revision, time_us + 60000, nibble);
    assert(audio_sends == 5 && p139_tx.count == 3);
    for (guint8 expected = 0x66; expected <= 0x88; expected += 0x11) {
        time_us = start + 80000 + (expected - 0x66) / 0x11 * P139_FRAME_US;
        tick();
        assert(audio_datagram[20] == expected);
    }
    assert(audio_sends == 8 && !p139_tx.count);
    assert(p139_tx.packets == 8);

    preview_audio_frame(revision, time_us + 60000, '9');
    assert(p139_tx.count == 1);
    short_req[2] = 0x98;
    write_le16(short_req + 8, 0);
    peer_ctp(R35_CTP_FLAG_DATA, preview.ack, preview.sequence, short_req, sizeof(short_req));
    preview_audio_frame(revision, time_us + 60000, 'a');
    assert(!p139_tx.channel && !p139_tx.count && !preview.released && audio_sends == 8);
    assert(!p139_tx.packets && !p139_tx.last_sent);
    guint16 rx_channel = open_preview_audio_rx(peer_channel);
    *local_rx = rx_channel;
    write_le16(audio_datagram + 4, peer_channel);
    assert(p139_receive_audio(audio_datagram, sizeof(audio_datagram)) && !p139_rx.received);
    write_le16(audio_datagram + 4, rx_channel);
    assert(p139_receive_audio(audio_datagram, sizeof(audio_datagram)) && p139_rx.received);
    assert(p139_rx.packets == 1);
    assert(p139_receive_audio(audio_datagram, sizeof(audio_datagram)) && p139_rx.packets == 1);
    p139_audio_ice_state(NICE_COMPONENT_STATE_DISCONNECTED);
    tick();
    assert(p139_rx.closing_channel == rx_channel && !p139_rx.channel);
    rtpc_response(4, rx_channel);
    assert(!p139_rx.closing_channel && preview.stage == PREVIEW_ACTIVE && !preview.released);
    p139_audio_ice_state(NICE_COMPONENT_STATE_READY);
    time_us = original_time;
    return peer_channel;
}

static void
check_preview_ack_wrap_partial(void)
{
    const guint8 connect[2] = {0, 0x0c};
    preview.ack = 255;
    guint8 local = preview.sequence;
    guint before = sends;
    partial_next_write = 7;
    peer_ctp(R35_CTP_FLAG_DATA, 255, local, connect, sizeof(connect));
    assert(preview.ack == 0 && p12_tx_pending && p12_tx_offset == 7);
    peer_ctp(R35_CTP_FLAG_DATA, 0, local, connect, sizeof(connect));
    assert(preview.ack == 1 && preview.control_ack_pending && sends == before);
    block_write = FALSE;
    assert(p12_flush_tx());
    assert(sends == before + 1 && sent_length == 40 && sent_frame[13] == 0);
    tick();
    assert(sends == before + 2 && sent_length == 40 && sent_frame[13] == 1);
    assert(preview.sequence == local && !p12_tx_pending);
}

static void
check_preview_close(guint16 channel)
{
    assert(preview.close_sent && sent_length == 18 && read_le32(sent_frame + 4) == 0);
    assert(read_le16(sent_frame + 8) == 0x01ef && read_le16(sent_frame + 10) == 3);
    assert(read_le16(sent_frame + 16) == channel);
}

static void
check_rtp(gboolean active)
{
    guint8 wrapped[21] = {0};
    write_le16(wrapped + 2, 13);
    wrapped[8] = 0x80;
    wrapped[9] = 99;
    wrapped[20] = 0x65;
    assert(p80_try_forward_wrapped_rtp(wrapped, sizeof(wrapped)) == active);
    wrapped[9] = 8;
    assert(p80_try_forward_wrapped_rtp(wrapped, sizeof(wrapped)) == active);
}


static void
p135_wait_child(pid_t child)
{
    int status;
    assert(waitpid(child, &status, 0) == child);
    assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
}

static void
p135_make_marker(const char *path, gboolean malformed)
{
    int fd = open(path, O_CREAT | O_EXCL | O_WRONLY, 0600);
    assert(fd >= 0);
    if (malformed)
        assert(write(fd, "x", 1) == 1);
    assert(close(fd) == 0);
}

static void
p135_check_negative_recovery(void)
{
    /* A changed or malformed startup marker is not a stale reservation.
     * A current owner cannot unlink a foreign replacement either. */
    for (unsigned kind = 0; kind < 3; ++kind) {
        pid_t child = fork();
        assert(child >= 0);
        if (child == 0) {
            char dir[] = "p135-negative.XXXXXX";
            assert(mkdtemp(dir) && chdir(dir) == 0);
            if (kind < 2)
                p135_make_marker("./reservation", kind == 1);
            assert(p135_startup_guard());
            p128_control_init();
            if (kind == 0) {
                assert(rename("./reservation", "./old") == 0);
                p135_make_marker("./reservation", FALSE);
            }
            pseudotcp_open = v4_registered = TRUE;
            p135_on_listener_ready();
            if (kind < 2) {
                assert(!p135_admission_ready && !p128_reserve());
            } else {
                assert(p135_admission_ready && p128_reserve());
                assert(rename("./reservation", "./old") == 0);
                p135_make_marker("./reservation", FALSE);
                assert(!p128_release_reservation());
            }
            assert(access("./reservation", F_OK) == 0);
            _exit(0);
        }
        p135_wait_child(child);
    }
    /* Legacy helper does not participate in flock: it must still prevent
     * startup/migration while it is alive in the managed PID namespace. */
    int ready[2], stop[2];
    assert(pipe(ready) == 0 && pipe(stop) == 0);
    pid_t child = fork();
    assert(child >= 0);
    if (child == 0) {
        close(ready[0]);
        close(stop[1]);
        assert(prctl(PR_SET_NAME, "comelit-v4", 0L, 0L, 0L) == 0);
        assert(write(ready[1], "1", 1) == 1);
        char value;
        assert(read(stop[0], &value, 1) == 1);
        _exit(0);
    }
    close(ready[1]);
    close(stop[0]);
    char value;
    assert(read(ready[0], &value, 1) == 1);
    assert(!p135_startup_guard());
    assert(access("./reservation", F_OK) == 0);
    assert(write(stop[1], "1", 1) == 1);
    close(ready[0]);
    close(stop[1]);
    p135_wait_child(child);
}


/* Each scenario models a fresh process with the same registered fixture.
 * The test drives timeout callbacks explicitly using the shared fake clock. */
static void
reset_graceful_stop(void)
{
    tcp_closed = FALSE;
    failed = FALSE;
    pseudotcp_open = TRUE;
    pseudotcp_graceful_stop_started = FALSE;
    pseudotcp_graceful_stop_deadline_us = 0;
    g_p116_native_exit_intentional_stop = FALSE;
}

static void
p136_check_rotation(void)
{
    assert(!p136_rotation_busy());
    assert(absolute_timeout_cb(NULL) == G_SOURCE_REMOVE);
    assert(!failed && !p136_rotation_deadline && pseudotcp_graceful_stop_started);
    assert(graceful_closes == 1 && drain_reads == 1);
    assert(pseudotcp_graceful_stop_poll_cb(NULL) == G_SOURCE_CONTINUE);
    unsigned idle_sends = sends;
    preview_open(1); /* Raced with the native shutdown boundary. */
    v4_door_signal_pending = TRUE;
    assert(v4_door_tick_cb(NULL) == G_SOURCE_REMOVE);
    v4_door_signal_pending = FALSE;
    assert(preview.stage == PREVIEW_IDLE && !p128_reserved && sends == idle_sends);
    assert(absolute_timeout_cb(NULL) == G_SOURCE_REMOVE && graceful_closes == 1);
    (void)pseudotcp_clock_cb(NULL); /* libnice completes the close inside notify_clock. */
    assert(tcp_closed);
    assert(!pseudotcp_open && !failed && p116_native_exit_is_intentional_stop(failed));
    reset_graceful_stop();
    preview_last_generation = 0;

    assert(g_file_set_contents(STOP_FILE, "", 0, NULL));
    assert(stop_check_cb(NULL) == G_SOURCE_CONTINUE && graceful_closes == 2);
    assert(unlink(STOP_FILE) == 0);
    tcp_closed = TRUE;
    assert(pseudotcp_graceful_stop_poll_cb(NULL) == G_SOURCE_REMOVE);
    assert(!failed && !pseudotcp_open);
    reset_graceful_stop();

    /* A live preview drains via real existing protocol harness steps. */
    guint16 channel = open_preview("open 1\n");
    assert(p136_rotation_busy() && p128_reserved);
    assert(absolute_timeout_cb(NULL) == G_SOURCE_REMOVE);
    gint64 deadline = p136_rotation_deadline;
    assert(deadline == time_us + (gint64)P136_ROTATION_GRACE_SECONDS * G_USEC_PER_SEC);
    assert(!p136_rotation_poll() && p136_rotation_deadline == deadline);
    command("stop 1\n");
    check_preview_close(channel);
    tick();
    assert(preview.release_sent && p136_rotation_deadline == deadline);
    peer_ctp(0, preview.ack, preview.release_ack, NULL, 0);
    tick();
    rtpc_response(4, channel);
    assert(preview.stage == PREVIEW_IDLE && !p128_reserved);
    time_us = deadline - 1;
    assert(p136_rotation_poll() && !failed && !p136_rotation_deadline);
    assert(graceful_closes == 3 && pseudotcp_graceful_stop_deadline_us == deadline);
    assert(pseudotcp_graceful_stop_poll_cb(NULL) == G_SOURCE_CONTINUE);
    time_us = deadline;
    tcp_closed = TRUE;
    pseudotcp_closed_cb(stream, 0, NULL); /* Completion arrived after the shared bound. */
    assert(failed);
    reset_graceful_stop();

    /* CALL_INIT with no attached media must still defer. A foreign FIN
     * must not release this call. A local ACK blocked in the single writer
     * must finish before the listener is allowed to rotate. */
    const guint8 release[2] = {0, 0x0e};
    incoming_ring(0x4300, 0);
    assert(g_r35_session.call_generation == 1 && !p128_attached_generation);
    assert(p136_rotation_busy());
    assert(absolute_timeout_cb(NULL) == G_SOURCE_REMOVE);
    deadline = p136_rotation_deadline;
    peer_message(0x4301, R37_CTP_FLAG_FIN,
        (guint8)g_r35_session.call_ack, 0, release, sizeof(release));
    assert(!p136_rotation_poll() && p136_rotation_deadline == deadline);
    block_write = TRUE;
    peer_message(0x4300, R37_CTP_FLAG_FIN,
        (guint8)g_r35_session.call_ack, (guint8)g_r35_session.call_sequence,
        release, sizeof(release));
    assert(p134_current.release_seen && p12_tx_pending);
    assert(!p136_rotation_poll() && p136_rotation_deadline == deadline);
    block_write = FALSE;
    assert(p12_flush_tx());
    assert(p136_rotation_poll() && !failed && !p136_rotation_deadline);
    assert(graceful_closes == 4);
    tcp_closed = TRUE;
    assert(pseudotcp_graceful_stop_poll_cb(NULL) == G_SOURCE_REMOVE && !failed);
    reset_graceful_stop();

    /* A call with attached media at the absolute rotation bound is an
     * abnormal exit. Do not send a retry, clear the marker, or claim release. */
    incoming_ring(0x4302, 0);
    incoming_capabilities(0x4302);
    assert(p128_attached_generation == 2 && p128_reserved);
    assert(absolute_timeout_cb(NULL) == G_SOURCE_REMOVE);
    deadline = p136_rotation_deadline;
    guint before = sends;
    time_us = deadline - 1;
    assert(!p136_rotation_poll() && p136_rotation_deadline == deadline);
    assert(!failed && p128_reserved && sends == before);
    time_us = deadline;
    p128_tick();
    assert(failed && !p136_rotation_deadline);
    assert(p128_attached_generation == 2 && p128_reserved &&
        access(p128_marker, F_OK) == 0 && !p134_current.release_seen);
    assert(sends == before && graceful_closes == 4);
    reset_graceful_stop();
    /* The existing controlled stop can be requested while an owner exists.
     * An abnormal close callback still cannot certify its release. */
    assert(p128_begin_graceful_stop(0, FALSE) == G_SOURCE_CONTINUE);
    pseudotcp_closed_cb(stream, ETIMEDOUT, NULL);
    assert(failed && p128_reserved && sends == before && graceful_closes == 5);
    printf("P136_NATIVE_ROTATION=PASS\n");
}

/* Failure triage and recovery use the actual native command parser,
 * receive state machine, fake monotonic clock and single writer. Each mode
 * runs in its own empty directory/process. No listener bootstrap or network. */
static void
p470_check_preview_failure(const char *mode)
{
    loop = g_main_loop_new(NULL, FALSE);
    assert(loop);
    if (!strcmp(mode, "p470-postopen")) {
        open_preview("open 1\n");
        guint before = sends;
        command("preview-recover 1\n");
        assert(preview.stage == PREVIEW_ACTIVE && preview.media_sent &&
            !p470_retirement_started && sends == before && p128_reserved);
        assert(p128_control_open && !pseudotcp_graceful_stop_started);
        printf("P470_NATIVE_CASE=%s PASS\n", mode);
        g_main_loop_unref(loop);
        loop = NULL;
        return;
    }
    gboolean media_blocked = !strcmp(mode, "p470-media-blocked");
    gboolean media_partial = !strcmp(mode, "p470-media-partial");
    gboolean pending_at_timeout = media_blocked || media_partial ||
        !strcmp(mode, "p470-blocked") || !strcmp(mode, "p470-partial");
    if (!strcmp(mode, "p470-blocked"))
        block_write = TRUE;
    if (!strcmp(mode, "p470-partial"))
        partial_next_write = 3;
    command("open 1\n");
    assert(preview.stage == PREVIEW_INVITE && p128_reserved &&
        !preview.media_sent && !preview.opened);
    if (!strcmp(mode, "p470-mismatch")) {
        peer_ctp(0, 0, (guint8)(preview.sequence + 1u), NULL, 0);
        peer_message((preview.connection ^ 0x8000u) + 1u, 0, 0,
            preview.sequence, NULL, 0);
        assert(preview.step_diag.rejected_count == 2 &&
            !strcmp(preview.step_diag.rejected, "OTHER_SCOPE"));
    } else if (!strcmp(mode, "p470-caps") || !strcmp(mode, "p470-rtpc") ||
               media_blocked || media_partial) {
        time_us += 250000;
        peer_ctp(0, 0, preview.sequence, NULL, 0);
        assert(preview.stage == PREVIEW_PEER_CAPS && preview.step_diag.valid_rx_seen);
        assert(preview.step_diag.last_valid_rx == time_us);
        assert(preview.step_diag.stage_at == time_us);
        if (!strcmp(mode, "p470-rtpc") || media_blocked || media_partial) {
            const guint8 capabilities[8] = {0, 3, 0x49, 0, 0x1b};
            peer_ctp(0x40, 0, 1, capabilities, sizeof(capabilities));
            peer_ctp(0, 1, 2, NULL, 0);
            assert(preview.local_caps_acked);
            tick();
            tick();
            assert(preview.stage == PREVIEW_RTPC_REPLY && preview.channel);
            if (media_blocked || media_partial) {
                rtpc_response(2, preview.channel);
                assert(preview.stage == PREVIEW_MEDIA_OPEN);
                block_write = media_blocked;
                partial_next_write = media_partial ? 3 : 0;
                tick();
                assert(preview.stage == PREVIEW_MEDIA_OPEN && !preview.media_sent);
            } else {
                rtpc_response(2, preview.channel + 1u);
                assert(preview.stage == PREVIEW_RTPC_REPLY &&
                    !strcmp(preview.step_diag.rejected, "RTPC_MISMATCH"));
            }
        }
    }
    assert(preview.stage == PREVIEW_INVITE || preview.stage == PREVIEW_PEER_CAPS ||
        preview.stage == PREVIEW_RTPC_REPLY || preview.stage == PREVIEW_MEDIA_OPEN);
    if (pending_at_timeout) {
        assert(p12_tx_pending && !strcmp(preview.step_diag.write_state, "QUEUED"));
        assert(p12_tx_offset == (media_partial || !strcmp(mode, "p470-partial") ? 3u : 0u));
    } else {
        assert(!p12_tx_pending && !strcmp(preview.step_diag.write_state, "FLUSHED"));
    }
    guint before_timeout = sends;
    time_us = preview.deadline;
    tick();
    assert(preview.stage == PREVIEW_UNCERTAIN &&
        preview.recovery_preopen_timeout == !pending_at_timeout &&
        preview.recovery_pending_at_timeout == pending_at_timeout &&
        !strcmp(preview.terminal_cause, "STEP_DEADLINE") && p128_reserved &&
        access(p128_marker, F_OK) == 0 && !preview.released && sends == before_timeout);

    /* Stale scope must not consume the real owner's single decision. */
    command("preview-recover 99\n");
    assert(!preview.recovery_requested && !p470_retirement_started);
    gboolean refuse = FALSE;
    if (media_blocked || media_partial) {
        /* Reproduce the race: the late writable callback flushes the exact
         * media OPEN, but UNCERTAIN prevents recording media_sent. */
        block_write = FALSE;
        pseudotcp_writable_cb(stream, NULL);
        assert(!p12_tx_pending && p12_tx_kind == P12_TX_NONE && sends == before_timeout + 1);
        expect_mediareq(0x14, preview.channel);
        assert(!preview.media_sent && preview.stage == PREVIEW_UNCERTAIN &&
            preview.recovery_pending_at_timeout && !preview.recovery_preopen_timeout);
        refuse = TRUE;
    } else if (pending_at_timeout) {
        refuse = TRUE; /* No flush/retirement of queued bytes. */
    } else if (!strcmp(mode, "p470-ring")) {
        incoming_ring(0x4300, 0);
        assert(r35_call_ready(&g_r35_session) || g_r35_session.call_generation ||
            g_r54_tx_state != R54_TX_STATE_IDLE || p128_call_ambiguous);
        refuse = TRUE;
    } else if (!strcmp(mode, "p470-door")) {
        assert(g_file_set_contents(V4_DOOR_TARGET_FILE, "entrance", 8, NULL));
        v4_door_signal_pending = TRUE;
        refuse = TRUE;
    } else if (!strcmp(mode, "p470-rx")) {
        post_ack_capture_len = 4; /* partial inbound frame, no proof it is idle */
        refuse = TRUE;
    } else if (!strcmp(mode, "p470-marker")) {
        assert(unlink(p128_marker) == 0);
        refuse = TRUE;
    } else if (!strcmp(mode, "p470-audio")) {
        p139_rx.closing_channel = 3;
        refuse = TRUE;
    }
    guint before = sends, previous_close = graceful_closes, previous_drain = drain_reads;
    if (refuse) {
        command("preview-recover 1\n");
        assert(preview.recovery_requested && !p470_retirement_started &&
            !pseudotcp_graceful_stop_started && p128_control_open &&
            preview.stage == PREVIEW_UNCERTAIN && p128_reserved);
        /* A refusal is final for this owner: do not schedule delayed retirement. */
        p470_preview_recover(1);
        assert(!p470_retirement_started && graceful_closes == previous_close);
        /* Some refused busy states can have legitimate independent work in a
         * normal tick. The direct repeated decision cannot issue a write. */
        if (pending_at_timeout ||
            !strcmp(mode, "p470-door") || !strcmp(mode, "p470-rx") ||
            !strcmp(mode, "p470-marker"))
            assert(sends == before);
        if (!strcmp(mode, "p470-door")) {
            assert(access(V4_DOOR_TARGET_FILE, F_OK) == 0 && v4_door_signal_pending);
            assert(unlink(V4_DOOR_TARGET_FILE) == 0);
        }
    } else {
        struct stat marker;
        assert(lstat(p128_marker, &marker) == 0 &&
            p135_same_marker(&p135_owned_marker, &marker));
        command("preview-recover 1\nopen 2\n");
        assert(preview.recovery_requested && p470_retirement_started &&
            pseudotcp_graceful_stop_started && !p128_control_open && !failed &&
            g_p116_native_exit_intentional_stop && preview_last_generation == 1);
        assert(preview.stage == PREVIEW_UNCERTAIN && !preview.released && p128_reserved &&
            !preview.media_sent && lstat(p128_marker, &marker) == 0 &&
            p135_same_marker(&p135_owned_marker, &marker));
        /* Ready callbacks from the same GLib iteration cannot race the gate.
         * Clock/readable/write callbacks must not pump the old socket. */
        guint notify_before = notified;
        guint8 packet[4] = {0};
        recv_cb(NULL, stream_id, 1, sizeof(packet), (gchar *)packet, NULL);
        pseudotcp_readable_cb(stream, NULL);
        pseudotcp_writable_cb(stream, NULL);
        assert(pseudotcp_clock_cb(NULL) == G_SOURCE_REMOVE);
        assert(pseudotcp_write_packet_cb(stream, (gchar *)packet, sizeof(packet), NULL) == WR_FAIL);
        v4_door_signal_pending = TRUE;
        assert(v4_door_tick_cb(NULL) == G_SOURCE_REMOVE);
        p128_command("open 2");
        p128_tick();
        assert(preview_last_generation == 1 && sends == before && notified == notify_before &&
            graceful_closes == previous_close && drain_reads == previous_drain && !failed);
    }
    printf("P470_NATIVE_CASE=%s PASS\n", mode);
    g_main_loop_unref(loop);
    loop = NULL;
}

int
main(int argc, char **argv)
{
    assert(argc == 1 || (argc == 2 &&
        (strcmp(argv[1], "attached") == 0 || strcmp(argv[1], "reconnect") == 0 ||
         strcmp(argv[1], "normal-close") == 0 || strcmp(argv[1], "rotation") == 0 ||
         strcmp(argv[1], "preview-door") == 0 ||
         strcmp(argv[1], "p470-no-response") == 0 || strcmp(argv[1], "p470-mismatch") == 0 ||
         strcmp(argv[1], "p470-blocked") == 0 || strcmp(argv[1], "p470-partial") == 0 ||
         strcmp(argv[1], "p470-media-blocked") == 0 || strcmp(argv[1], "p470-media-partial") == 0 ||
         strcmp(argv[1], "p470-caps") == 0 || strcmp(argv[1], "p470-rtpc") == 0 ||
         strcmp(argv[1], "p470-ring") == 0 || strcmp(argv[1], "p470-door") == 0 ||
         strcmp(argv[1], "p470-rx") == 0 || strcmp(argv[1], "p470-marker") == 0 ||
         strcmp(argv[1], "p470-audio") == 0 || strcmp(argv[1], "p470-postopen") == 0)));
    int pipe_ends[2];
    assert(pipe(pipe_ends) == 0);
    if (pipe_ends[0] != STDIN_FILENO) {
        assert(dup2(pipe_ends[0], STDIN_FILENO) == STDIN_FILENO);
        close(pipe_ends[0]);
    }
    commands = pipe_ends[1];
    assert(setenv("COMELIT_MEDIA_RESERVATION", "./reservation", 1) == 0);
    gboolean reconnect = argc == 2 && strcmp(argv[1], "reconnect") == 0;
    if (reconnect)
        p135_check_negative_recovery();
    assert(p135_startup_guard());
    p128_control_init();
    assert(!p128_reserve()); /* Neither preview nor Ring can reserve before registration. */
    if (reconnect) {
        assert(p135_start_present && access(p128_marker, F_OK) == 0);
        pid_t child = fork();
        assert(child >= 0);
        if (child == 0) {
            close(p135_guard_fd);
            p135_guard_fd = -1;
            assert(!p135_startup_guard());
            assert(access(p128_marker, F_OK) == 0);
            _exit(0);
        }
        p135_wait_child(child);
    }
    pseudo_tcp = stream;
    pseudotcp_open = TRUE;
    v4_registered = TRUE;
    p135_on_listener_ready();
    assert(p135_admission_ready && access(p128_marker, F_OK) != 0);
    v4_listener_ready = TRUE;
    v4_ctpp_channel_id = 77;
    p12_stage = P12_STAGE_V4_LISTEN_RING;

    if (argc == 2 && g_str_has_prefix(argv[1], "p470-")) {
        p470_check_preview_failure(argv[1]);
        return 0;
    }

    if (argc == 2 && strcmp(argv[1], "preview-door") == 0) {
        check_preview_door();
        return 0;
    }

    if (argc == 2 && strcmp(argv[1], "rotation") == 0) {
        p136_check_rotation();
        return 0;
    }

    if (argc == 2 && strcmp(argv[1], "normal-close") == 0) {
        for (unsigned attempt = 1; attempt <= 2; ++attempt) {
            guint16 channel = open_preview(attempt == 1 ? "open 1\n" : "open 2\n");
            check_preview_control_ack();
            if (attempt == 1) {
                check_b31_control_replay();
                check_preview_ack_wrap_partial();
            }
            /* First close precedes all media; second close follows both tracks. */
            if (attempt == 2)
                check_rtp(TRUE);
            command(attempt == 1 ? "stop 1\n" : "stop 2\n");
            assert(preview.stop_requested && !preview.release_sent);
            assert(strcmp(preview.terminal_cause, "LOCAL_STOP") == 0);
            assert(p128_preview_first_rtp == (attempt == 2));
            check_preview_close(channel);
            tick();
            assert(preview.release_sent);
            assert(sent_length == 44 && sent_frame[8] == R35_CTP_FLAG_DATA);
            assert(r35_read_be16(sent_frame + 14) == 3);
            assert(r35_read_be16(sent_frame + 16) == R37_OP_RELEASE);
            assert(sent_frame[18] == 0);
            check_rtp(FALSE);
            late_rtp();
            /* Withhold final STOP until scoped RELEASE ACK, even after CLOSE. */
            unsigned before_ack = sends;
            for (unsigned wait = 0; wait < 3; ++wait)
                tick();
            assert(sends == before_ack && preview.stage == PREVIEW_RELEASE);
            rtpc_response(4, channel + 1); /* Foreign CLOSE cannot prove release. */
            peer_ctp(0, 0, preview.release_ack - 1, NULL, 0);
            peer_ctp(0, 0, preview.release_ack + 1, NULL, 0);
            peer_message((preview.connection ^ 0x8000u) + 1u,
                0, 0, preview.release_ack, NULL, 0);
            tick();
            assert(sends == before_ack && !preview.released && !preview.close_confirmed);
            assert(preview.release_unexpected_ack && preview.release_other_transaction);
            assert(!preview.release_bad_envelope && !preview.release_other_response);
            assert(p128_reserved && access(p128_marker, F_OK) == 0);
            peer_ctp(0, preview.ack, preview.release_ack, NULL, 0);
            assert(preview.released && p128_reserved);
            tick();
            assert(preview.stage == PREVIEW_TERMINAL);
            expect_mediareq(0x94, channel);
            assert(sent_frame[8] == (R35_CTP_FLAG_DATA | R37_CTP_FLAG_FIN));
            rtpc_response(4, channel + 1);
            assert(p128_reserved && !preview.close_confirmed);
            rtpc_response(4, channel);
            assert(preview.stage == PREVIEW_IDLE && !p128_reserved);
            late_rtp();
            assert(access(p128_marker, F_OK) != 0);
            assert(v4_listener_ready && pseudotcp_open && !failed);
        }
        /* An absent ACK remains a bounded failure; never infer release or
         * continue the teardown writes when it has not been proved. */
        guint16 last_channel = open_preview("open 3\n");
        command("stop 3\n");
        check_preview_close(last_channel);
        tick();
        unsigned before_timeout = sends;
        guint8 old_ack = preview.release_ack;
        assert(!preview.release_unexpected_ack && !preview.release_other_transaction);
        const guint8 malformed[32] = {0};
        receive(v4_ctpp_channel_id, malformed, sizeof(malformed));
        const guint8 other_response[2] = {0, 3};
        peer_ctp(R35_CTP_FLAG_DATA, 0, old_ack, other_response, sizeof(other_response));
        assert(preview.release_bad_envelope && preview.release_other_response);
        assert(!preview.released && sends == before_timeout);
        time_us += P12_STEP_TIMEOUT_SECONDS * G_USEC_PER_SEC + 1;
        tick();
        assert(preview.stage == PREVIEW_RELEASE && preview.release_wait_elapsed && p128_reserved);
        assert(sends == before_timeout && access(p128_marker, F_OK) == 0);
        peer_ctp(0, preview.ack, (guint8)(old_ack + 1u), NULL, 0);
        command("open 4\n");
        assert(preview.stage == PREVIEW_RELEASE && preview.release_wait_elapsed && p128_reserved);
        assert(sends == before_timeout && !p80_media_forwarding_enabled);
        peer_ctp(0, preview.ack, old_ack, NULL, 0);
        tick();
        assert(preview.stage == PREVIEW_TERMINAL && p128_reserved);
        rtpc_response(4, last_channel);
        assert(preview.stage == PREVIEW_IDLE && !p128_reserved);
        command("open 5\n");
        peer_ctp(0, 0, 1, NULL, 0);
        const guint8 caps[8] = {0, 3, 0x49, 0, 0x1b};
        peer_ctp(R35_CTP_FLAG_DATA, 0, 2, caps, sizeof(caps));
        tick();
        tick();
        assert(preview.stage == PREVIEW_RTPC_REPLY && p128_reserved);
        guint8 refusal[12] = {0xcd, 0xab, 2, 0, 4};
        write_le16(refusal + 8, preview.channel);
        write_le16(refusal + 10, 1);
        receive(0, refusal, sizeof(refusal));
        tick();
        assert(preview.release_sent && !preview.channel && !preview.media_sent && p128_reserved);
        peer_ctp(0, preview.ack, preview.release_ack, NULL, 0);
        tick();
        assert(preview.stage == PREVIEW_IDLE && !p128_reserved);
        guint16 early = open_preview("open 6\n");
        const guint8 extended_release[5] = {0, R37_OP_RELEASE, 7};
        guint8 peer_sequence = preview.ack;
        peer_message((preview.connection ^ 0x8000u) + 1u,
            R37_CTP_FLAG_FIN, peer_sequence, preview.sequence,
            extended_release, sizeof(extended_release));
        assert(!preview.terminal_cause && !preview.stop_requested);
        peer_ctp(R37_CTP_FLAG_FIN, peer_sequence, preview.sequence,
            extended_release, sizeof(extended_release));
        assert(strcmp(preview.terminal_cause, "PEER_RELEASE") == 0);
        assert(preview.media_sent && !p128_preview_first_rtp);
        command("stop 6\n");
        tick();
        check_preview_close(early);
        tick();
        rtpc_response(4, early);
        assert(preview.stage == PREVIEW_IDLE && !p128_reserved);
        guint16 next = open_preview("open 7\n");
        assert(next != early && !preview.terminal_cause);
        command("stop 6\n");
        assert(preview.stage == PREVIEW_ACTIVE && !preview.stop_requested);
        /* EOF terminates that owner. A negative scoped CLOSE leaves its
         * reservation uncertain and keeps the first cause. */
        assert(close(commands) == 0);
        tick();
        assert(strcmp(preview.terminal_cause, "STDIN_EOF") == 0);
        check_preview_close(next);
        write_le16(refusal, 0x01ef);
        write_le16(refusal + 2, 4);
        write_le16(refusal + 8, next);
        receive(0, refusal, sizeof(refusal));
        assert(preview.stage == PREVIEW_UNCERTAIN && p128_reserved);
        assert(strcmp(preview.terminal_cause, "STDIN_EOF") == 0);
        assert(unlink(p128_marker) == 0);
        return 0;
    }

    if (argc == 2 && strcmp(argv[1], "attached") == 0) {
        incoming_ring(0x4300, 0);
        incoming_capabilities(0x4300);
        guint16 channel = p128_attached_channel;
        assert(channel && p128_attached_generation == 1);
        assert(p128_attached_deadline == time_us + 600 * (gint64)G_USEC_PER_SEC);
        expect_mediareq(0x14, channel);
        assert(r42_media_stage == R42_MEDIA_ACTIVE && p80_media_forwarding_enabled);

        assert(g_r67_attached_refresh_timer_source_id);
        r67_remove_attached_refresh_timer("harness");
        assert(r67_attached_refresh_delay_cb(GUINT_TO_POINTER(1)) == G_SOURCE_REMOVE);
        assert(sent_length == 40 && sent_frame[8] == R35_CTP_FLAG_DATA);
        assert(r35_read_be16(sent_frame + 14) == 0);
        unsigned ack = g_r67_attached_refresh_sequence_after;
        assert(ack == g_r35_session.call_sequence);
        assert(ack == g_r67_attached_refresh_sequence_before);
        assert(p128_attached_refresh_deadline);
        peer_message(0x4301, 0, 0, ack, NULL, 0);
        assert(p128_attached_refresh_deadline);
        peer_message(0x4300, 0, 0, ack, NULL, 0);
        assert(p128_attached_refresh_deadline); /* wrong RX sequence */
        peer_message(0x4300, 0, 9, ack, NULL, 0);
        assert(!p128_attached_refresh_deadline);

        /* P134: empty DATA is non-consuming, CONNECT and short MEDIAREQ
         * advance exactly once; duplicate responses do not advance. */
        guint8 tx = (guint8)g_r35_session.call_sequence;
        unsigned before_ack = sends;
        peer_message(0x4300, R35_CTP_FLAG_DATA, 9, tx, NULL, 0);
        assert(sends == before_ack + 1 && sent_length == 40 && sent_frame[8] == 0);
        assert(sent_frame[12] == tx && sent_frame[13] == 9 && g_r35_session.call_ack == 9);
        const guint8 connect[2] = {0, 0x0c};
        peer_message(0x4300, R35_CTP_FLAG_DATA, 10, tx, connect, sizeof(connect));
        assert(sends == before_ack + 1 && g_r35_session.call_ack == 9);
        partial_next_write = 12;
        peer_message(0x4300, R35_CTP_FLAG_DATA, 9, tx, connect, sizeof(connect));
        assert(p12_tx_pending && g_r35_session.call_ack == 10);
        peer_message(0x4300, R35_CTP_FLAG_DATA, 9, tx, connect, sizeof(connect));
        /* Empty DATA at the old cursor while a consuming ACK is in flight
         * must not later regress the advertised cursor. */
        peer_message(0x4300, R35_CTP_FLAG_DATA, 10, tx, NULL, 0);
        guint8 short_req[10] = {0, 0x11, 0x18, 0x02};
        write_le16(short_req+8, 201);
        peer_message(0x4300, R35_CTP_FLAG_DATA, 10, tx, short_req, sizeof(short_req));
        assert(g_r35_session.call_ack == 11);
        block_write = FALSE;
        assert(p12_flush_tx());
        assert(sends == before_ack + 2 && sent_frame[13] == 10);
        tick();
        assert(sends == before_ack + 3 && sent_length == 40 &&
            sent_frame[13] == 11 && g_r35_session.call_ack == 11);
        tick();
        assert(sends == before_ack + 3);
        peer_message(0x4300, R35_CTP_FLAG_DATA, 10, tx, short_req, sizeof(short_req));
        assert(sent_frame[13] == 11 && g_r35_session.call_ack == 11);
        assert(g_r35_session.call_sequence == tx && p128_reserved);

        guint8 voice[14] = {0, 0x70};
        const guint8 first_voice_cursor = 11;
        peer_message(0x4301, R35_CTP_FLAG_DATA, first_voice_cursor, tx, voice, sizeof(voice));
        voice[13] = 1;
        peer_message(0x4300, R35_CTP_FLAG_DATA, first_voice_cursor, tx, voice, sizeof(voice));
        assert(g_r35_session.call_ack == first_voice_cursor);
        voice[13] = 0;
        for (guint state = 0; state < 2; ++state) {
            guint8 cursor = first_voice_cursor + state;
            voice[12] = state;
            for (guint copy = 0; copy < 2; ++copy) {
                peer_message(0x4300, R35_CTP_FLAG_DATA, cursor, tx, voice, sizeof(voice));
                assert(sent_frame[13] == cursor + 1u && g_r35_session.call_ack == cursor + 1u);
                assert(r35_call_ready(&g_r35_session) && !p128_attached_stopping &&
                    !p128_attached_release && p128_reserved);
                assert(p134_current.short_channel == 201 && !p137_release_diag.rx);
            }
        }
        const guint8 release_cursor = first_voice_cursor + 2;

        block_write = TRUE;
        command("attached-stop 1\n");
        assert(p128_attached_stopping && !p80_media_forwarding_enabled && stops == 0);
        rtpc_response(2, channel);
        rtpc_response(4, channel);
        assert(!p80_media_forwarding_enabled && !p128_attached_close);
        time_us += P12_STEP_TIMEOUT_SECONDS * G_USEC_PER_SEC;
        block_write = FALSE;
        assert(p12_flush_tx());
        assert(stops == 1);
        rtpc_response(4, channel);
        assert(p128_reserved && p128_attached_generation == 1);
        guint8 stop_ack = (guint8)(p128_attached_sequence + 1u);
        peer_message(0x4300, 0, 3, stop_ack, NULL, 0);
        assert(!p134_attached_stop_ack);
        peer_message(0x4300, 0, release_cursor, stop_ack, NULL, 0);
        assert(p134_attached_stop_ack && p128_reserved && r35_call_ready(&g_r35_session));
        const guint8 release[2] = {0, 0x0e};
        const guint8 bad_release[4] = {0, 0x0e};
        const guint8 bad_envelope[36] = {
            R37_CTP_FLAG_FIN, R35_CTP_VERSION, 0x43, 0, release_cursor, 0, 0, 2, 0, 0x0e
        }; /* RELEASE signature with an invalid trailer. */
        unsigned before_release = sends;
        receive(v4_ctpp_channel_id, bad_envelope, sizeof(bad_envelope));
        assert(p137_release_diag.rx == 1 && p137_release_diag.envelope == 0 &&
            !strcmp(p137_release_diag.reject, "ENVELOPE"));
        peer_message(0x4300, R37_CTP_FLAG_FIN, release_cursor, stop_ack, bad_release, sizeof(bad_release));
        assert(p137_release_diag.shape == 0 && !strcmp(p137_release_diag.reject, "SHAPE"));
        for (unsigned repeat = 0; repeat < 3; ++repeat)
            peer_message(0x4300, R37_CTP_FLAG_FIN, 3, stop_ack, release, sizeof(release));
        assert(p128_reserved && r35_call_ready(&g_r35_session) && !p128_attached_release);
        assert(sends == before_release && g_r35_session.call_ack == release_cursor);
        assert(p137_release_diag.rx == 5 && p137_release_diag.envelope == 4 &&
            p137_release_diag.current == 4 && p137_release_diag.shape == 3 &&
            p137_release_diag.cursor == 0 && p137_release_diag.window == 0 &&
            !p137_release_diag.accepted && p137_release_diag.ack == P137_ACK_NONE &&
            !strcmp(p137_release_diag.reject, "SEQUENCE"));
        /* Second signaling may proceed without second media admission. */
        incoming_ring(0x4301, 0);
        incoming_capabilities(0x4301);
        assert(g_r54_peer_data_ack_flushed && p128_reserved && p128_attached_generation == 1);
        peer_message(0x4300, R37_CTP_FLAG_FIN, 3, stop_ack, release, sizeof(release));
        assert(p128_reserved && r35_call_ready(&g_r35_session));
        peer_message(0x4300, R37_CTP_FLAG_FIN, release_cursor, stop_ack, release, sizeof(release));
        assert(!p128_reserved && !p128_attached_generation && access(p128_marker, F_OK) != 0);
        assert(p137_release_diag.retired == 2 && p137_release_diag.window == 1 &&
            p137_release_diag.accepted && p137_release_diag.ack == P137_ACK_SENT &&
            !strcmp(p137_release_diag.cleanup, "REMOVED"));
        assert(g_r35_session.call_generation == 2 && r35_call_ready(&g_r35_session));
        tick();
        assert(p128_attached_generation == 2 && p128_reserved);
        guint16 new_channel = p128_attached_channel;
        peer_message(0x4301, R37_CTP_FLAG_FIN, 3, 0, release, sizeof(release));
        assert(r35_call_ready(&g_r35_session) && !p128_attached_stopping);
        peer_message(0x4301, R37_CTP_FLAG_FIN, 9, 0, release, sizeof(release));
        assert(!r35_call_ready(&g_r35_session) && p128_attached_stopping);
        tick();
        rtpc_response(4, new_channel);
        assert(!p128_reserved && !p128_attached_generation);
        printf("P134_NATIVE_CONTROL_REGRESSION=PASS\n");

        /* Withdrawal during a partially written initial peer DATA ACK.
         * Completing that ACK must not reopen an obsolete video request. */
        incoming_ring(0x4302, 0);
        partial_next_write = 12;
        incoming_capabilities(0x4302);
        assert(p12_tx_pending && p12_tx_kind == P12_TX_R54_PEER_DATA_ACK);
        assert(g_r35_session.call_ack == 9 && !p128_reserved);
        const guint8 cleared[8] = {0, 3, 0x50, 0x07, 0};
        peer_message(0x4302, R35_CTP_FLAG_DATA, 9, 0, cleared, sizeof(cleared));
        assert(g_r35_session.call_ack == 10 && r35_call_ready(&g_r35_session));
        block_write = FALSE;
        assert(p12_flush_tx());
        tick();
        assert(g_r54_peer_data_ack_flushed && g_r54_tx_state == R54_TX_STATE_IDLE);
        assert(!p128_reserved && !p128_attached_generation &&
            !p80_media_forwarding_enabled);
        assert(r35_call_ready(&g_r35_session) && g_r35_session.call_generation == 3);
        assert(sent_length == 40 && sent_frame[13] == 10);
        printf("P134_NATIVE_DEFERRED_WITHDRAWAL=PASS\n");

        /* Replacement INVITE while old STOP is partially written: keep
         * its exact old cursor/connection, let new signaling complete,
         * and do not release before the old scoped RELEASE ACK flushes. */
        incoming_ring(0x4303, 0);
        incoming_capabilities(0x4303);
        guint16 old_channel = p128_attached_channel;
        assert(p128_attached_generation == 4 && p128_reserved);
        expect_mediareq(0x14, old_channel);
        unsigned before_stop = stops;
        partial_next_write = 12;
        command("attached-stop 4\n");
        assert(p12_tx_pending && p12_tx_kind == P12_TX_R35_MEDIA_STOP);
        assert(p128_attached_stop_flushed == 0 && stops == before_stop);
        incoming_ring(0x4304, 0);
        assert(g_r35_session.call_generation == 5 && p128_attached_generation == 4);
        assert(p128_reserved && p134_old.generation == 4);
        block_write = FALSE;
        assert(p12_flush_tx());
        tick();
        assert(stops == before_stop + 1 && p128_attached_stop_flushed == 4);
        assert(g_r54_call_adoption.diag.invite_ack_sent);
        incoming_capabilities(0x4304);
        assert(g_r54_peer_data_ack_flushed && p128_attached_generation == 4);
        rtpc_response(4, old_channel);
        guint8 old_stop_ack = (guint8)(p128_attached_sequence + 1u);
        peer_message(0x4303, 0, 9, old_stop_ack, NULL, 0);
        assert(p134_attached_stop_ack && p128_attached_close && p128_reserved);
        block_write = TRUE;
        peer_message(0x4303, R37_CTP_FLAG_FIN, 9, old_stop_ack,
            release, sizeof(release));
        assert(p137_release_diag.ack == P137_ACK_QUEUED);
        block_write = FALSE;
        partial_next_write = 12;
        assert(p12_flush_tx());
        assert(p137_release_diag.ack == P137_ACK_FLUSHED);
        assert(p12_tx_pending && p12_tx_kind == P12_TX_P134_CALL_ACK &&
            p128_reserved && !p128_attached_release);
        assert(g_r35_session.call_generation == 5 && r35_call_ready(&g_r35_session));
        block_write = FALSE;
        assert(p12_flush_tx());
        assert(!p128_reserved && !p128_attached_generation);
        assert(p137_release_diag.ack == P137_ACK_SENT &&
            !strcmp(p137_release_diag.cleanup, "REMOVED"));
        tick();
        assert(p128_attached_generation == 5 && p128_reserved);
        guint16 final_channel = p128_attached_channel;
        assert(final_channel != old_channel);
        peer_message(0x4304, R37_CTP_FLAG_FIN, 9, 0, release, sizeof(release));
        tick();
        rtpc_response(4, final_channel);
        assert(!p128_reserved && !p128_attached_generation);
        printf("P134_NATIVE_PARTIAL_STOP_REPLACEMENT=PASS\n");

        /* Explicit app exit is not attached-stop. It sends a single
         * reason-0 RELEASE and needs its own scoped ACK, STOP and CLOSE. */
        incoming_ring(0x4305, 0);
        incoming_capabilities(0x4305);
        assert(p128_attached_generation == 6 && p128_reserved);
        guint16 exit_channel = p128_attached_channel;
        unsigned before_exit = sends;
        command("attached-exit 5\n");
        assert(sends == before_exit && !p128_attached_stopping);
        guint8 exit_seq = (guint8)g_r35_session.call_sequence;
        partial_next_write = 12;
        command("attached-exit 6\n");
        assert(p12_tx_pending && p12_tx_kind == P12_TX_P136_CALL_RELEASE);
        assert(p134_current.exit_phase == P136_EXIT_WRITING &&
            p128_reserved && !p128_attached_release);
        peer_message(0x4305, 0, 9, (guint8)(exit_seq + 1u), NULL, 0);
        assert(!p128_attached_release);
        block_write = FALSE;
        assert(p12_flush_tx());
        assert(p134_current.exit_phase == P136_EXIT_SENT);
        assert(sent_length == 44 && sent_frame[8] == R35_CTP_FLAG_DATA &&
            r35_read_be16(sent_frame + 14) == 3 &&
            r35_read_be16(sent_frame + 16) == R37_OP_RELEASE &&
            sent_frame[18] == 0 && sent_frame[12] == exit_seq);
        before_exit = sends;
        command("attached-exit 6\n");
        peer_message(0x4306, 0, 9, p134_current.exit_ack, NULL, 0);
        peer_message(0x4305, 0, 3, p134_current.exit_ack, NULL, 0);
        peer_message(0x4305, 0, 9, (guint8)(p134_current.exit_ack + 1u), NULL, 0);
        assert(sends == before_exit && p128_reserved && !p128_attached_release);
        peer_message(0x4305, 0, 9, p134_current.exit_ack, NULL, 0);
        assert(p134_current.exit_phase == P136_EXIT_ACKED && p128_attached_release &&
            !r35_call_ready(&g_r35_session) && p128_reserved);
        tick();
        assert(p128_attached_stop_flushed == 6);
        rtpc_response(4, exit_channel);
        assert(p128_attached_close && p128_reserved && !p134_attached_stop_ack);
        peer_message(0x4305, 0, 9,
            (guint8)(p128_attached_sequence + 1u), NULL, 0);
        assert(p134_attached_stop_ack && !p128_reserved &&
            !p128_attached_generation && access(p128_marker, F_OK) != 0);
        printf("P136_NATIVE_EXPLICIT_EXIT=PASS\n");

        /* A missing RELEASE ACK must not starve media-only STOP, including
         * at the absolute media cap. Its separate terminal gate stays closed. */
        incoming_ring(0x4306, 0);
        incoming_capabilities(0x4306);
        assert(p128_attached_generation == 7 && p128_reserved);
        guint16 timeout_channel = p128_attached_channel;
        command("attached-exit 7\n");
        assert(p134_current.exit_phase == P136_EXIT_SENT && !p128_attached_release);
        guint8 timeout_ack = p134_current.exit_ack;
        unsigned timeout_stops = stops;
        before_exit = sends;
        time_us = p134_current.exit_wait_deadline - 1;
        tick();
        assert(sends == before_exit && p128_reserved);
        time_us = p134_current.exit_wait_deadline;
        tick();
        assert(stops == timeout_stops + 1 && p128_attached_stop_flushed == 7);
        assert(p134_current.exit_phase == P136_EXIT_SENT && p134_current.exit_wait_reported &&
            !p128_attached_release && r35_call_ready(&g_r35_session));
        assert(p128_attached_sequence == timeout_ack);
        rtpc_response(4, timeout_channel);
        peer_message(0x4306, 0, 9, (guint8)(timeout_ack + 1u), NULL, 0);
        assert(p128_attached_close && p134_attached_stop_ack && p128_reserved &&
            !p128_attached_release && r35_call_ready(&g_r35_session));
        before_exit = sends;
        command("attached-exit 7\n");
        tick();
        assert(sends == before_exit && p128_reserved);
        peer_message(0x4306, 0, 9, timeout_ack, NULL, 0);
        assert(p134_current.exit_phase == P136_EXIT_ACKED && !r35_call_ready(&g_r35_session) &&
            !p128_reserved && !p128_attached_generation);
        printf("P136_NATIVE_EXIT_TIMEOUT_MEDIA_ONLY=PASS\n");

        /* Peer RELEASE during partial local RELEASE: complete the original
         * write and the peer's independent ACK, never send a second RELEASE. */
        incoming_ring(0x4307, 0);
        incoming_capabilities(0x4307);
        assert(p128_attached_generation == 8 && p128_reserved);
        guint16 crossing_channel = p128_attached_channel;
        time_us = p136_call_deadline;
        tick();
        assert(p136_call_due_reported && !p128_attached_stopping);
        partial_next_write = 12;
        command("attached-exit 8\n");
        assert(p134_current.exit_phase == P136_EXIT_WRITING && p12_tx_pending);
        command("call-auto 8\n");
        assert(p134_current.exit_phase == P136_EXIT_WRITING && p12_tx_pending);
        peer_message(0x4307, R37_CTP_FLAG_FIN, 9, 0, release, sizeof(release));
        assert(p134_current.release_seen && !p128_attached_release && p128_reserved);
        block_write = FALSE;
        assert(p12_flush_tx());
        tick();
        assert(p128_attached_release && p128_attached_stop_flushed == 8);
        rtpc_response(4, crossing_channel);
        assert(p128_reserved);
        peer_message(0x4307, 0, 10, (guint8)(p128_attached_sequence + 1u), NULL, 0);
        assert(!p128_reserved && !p128_attached_generation);
        printf("P136_NATIVE_EXIT_PEER_CROSSING=PASS\n");

        /* A replacement INVITE must not inherit the partial old RELEASE. */
        incoming_ring(0x4308, 0);
        incoming_capabilities(0x4308);
        assert(p128_attached_generation == 9 && p128_reserved);
        guint16 exit_old_channel = p128_attached_channel;
        partial_next_write = 12;
        command("attached-exit 9\n");
        assert(p134_current.exit_phase == P136_EXIT_WRITING && p12_tx_pending);
        incoming_ring(0x4309, 0);
        assert(g_r35_session.call_generation == 10 && p134_old.generation == 9 &&
            p128_attached_generation == 9 && p128_reserved);
        block_write = FALSE;
        assert(p12_flush_tx());
        tick();
        incoming_capabilities(0x4309);
        assert(p128_attached_generation == 9 && r35_call_ready(&g_r35_session));
        peer_message(0x4308, 0, 9, p134_old.exit_ack, NULL, 0);
        assert(p128_attached_release && g_r35_session.call_generation == 10 &&
            r35_call_ready(&g_r35_session));
        tick();
        assert(p128_attached_stop_flushed == 9);
        rtpc_response(4, exit_old_channel);
        peer_message(0x4308, 0, 9, (guint8)(p128_attached_sequence + 1u), NULL, 0);
        assert(!p128_reserved && !p128_attached_generation);
        tick();
        assert(p128_attached_generation == 10 && p128_reserved);
        guint16 exit_new_channel = p128_attached_channel;
        peer_message(0x4309, R37_CTP_FLAG_FIN, 9, 0, release, sizeof(release));
        tick();
        rtpc_response(4, exit_new_channel);
        assert(!p128_reserved && !p128_attached_generation);
        printf("P136_NATIVE_EXIT_REPLACEMENT=PASS\n");

        /* The native deadline is scoped to the adopted INVITE, even
         * without peer video capabilities or a media reservation. */
        gint64 call_start = time_us;
        incoming_ring(0x4310, 0);
        assert(p136_call_deadline == call_start + 120 * (gint64)G_USEC_PER_SEC);
        assert(!p128_reserved && !p128_attached_generation);
        guint8 cursor = (guint8)g_r35_session.call_ack;
        time_us = p136_call_deadline - 1;
        before_exit = sends;
        command("call-auto 11\n");
        assert(sends == before_exit && !p136_call_due_reported);
        incoming_ring(0x4310, 1);
        assert(p136_call_deadline == time_us + 1);
        time_us = p136_call_deadline;
        tick();
        assert(p136_call_due_reported && sends == before_exit);
        command("call-auto 10\n");
        assert(sends == before_exit);
        partial_next_write = 12;
        command("call-auto 11\n");
        assert(p12_tx_kind == P12_TX_P136_CALL_RELEASE && p12_tx_pending &&
            p134_current.exit_phase == P136_EXIT_WRITING);
        guint8 auto_ack = p134_current.exit_ack;
        peer_message(0x4310, 0, cursor, auto_ack, NULL, 0);
        assert(r35_call_ready(&g_r35_session) && sends == before_exit);
        block_write = FALSE;
        assert(p12_flush_tx());
        assert(sends == before_exit + 1 && sent_length == 44 &&
            sent_frame[8] == R35_CTP_FLAG_DATA &&
            r35_read_be16(sent_frame + 16) == R37_OP_RELEASE &&
            sent_frame[18] == 0 && !p128_reserved);
        const guint8 malformed_ack = 0;
        peer_message(0x4310, 0, cursor, auto_ack, &malformed_ack, 1);
        peer_message(0x4311, 0, cursor, auto_ack, NULL, 0);
        assert(r35_call_ready(&g_r35_session));
        peer_message(0x4310, 0, cursor, auto_ack, NULL, 0);
        peer_message(0x4310, 0, cursor, auto_ack, NULL, 0);
        command("call-auto 11\n");
        assert(p134_current.exit_phase == P136_EXIT_ACKED && sends == before_exit + 1 &&
            !r35_call_ready(&g_r35_session) && !p128_reserved);

        /* The backend can withhold authorization past the fixed deadline.
         * The absolute media cap still stops RTP with the call current. */
        incoming_ring(0x4311, 0);
        incoming_capabilities(0x4311);
        guint16 cap_channel = p128_attached_channel;
        assert(p128_attached_generation == 12 && p128_reserved);
        gint64 cap = p128_attached_deadline;
        time_us = p136_call_deadline;
        before_exit = sends;
        tick();
        assert(p136_call_due_reported && sends == before_exit &&
            !p128_attached_stopping && p80_media_forwarding_enabled);
        time_us = cap;
        tick();
        assert(p128_attached_stopping && !p80_media_forwarding_enabled &&
            p128_attached_stop_flushed == 12 && r35_call_ready(&g_r35_session));
        rtpc_response(4, cap_channel);
        guint8 cap_stop_ack = (guint8)(p128_attached_sequence + 1u);
        assert(p128_reserved && p128_attached_close);
        command("call-auto 12\n");
        auto_ack = p134_current.exit_ack;
        assert(auto_ack != cap_stop_ack && p134_current.exit_phase == P136_EXIT_SENT);
        peer_message(0x4311, 0, 9, auto_ack, NULL, 0);
        assert(!r35_call_ready(&g_r35_session) && p128_reserved);
        peer_message(0x4311, 0, 9, cap_stop_ack, NULL, 0);
        assert(!p128_reserved && !p128_attached_generation);

        /* Early peer release suppresses automatic termination altogether. */
        incoming_ring(0x4312, 0);
        cursor = (guint8)g_r35_session.call_ack;
        peer_message(0x4312, R37_CTP_FLAG_FIN, cursor, 0, release, sizeof(release));
        time_us = p136_call_deadline;
        before_exit = sends;
        command("call-auto 13\n");
        assert(!r35_call_ready(&g_r35_session) && !p136_call_due_reported &&
            sends == before_exit);

        /* A signaling-only replacement cannot inherit an old policy
         * command or ACK. A late ACK for the new call can still prove its
         * one flushed release after the diagnostic wait expires. */
        incoming_ring(0x4313, 0);
        time_us = p136_call_deadline;
        command("call-auto 14\n");
        guint8 old_cursor = p134_current.cursor;
        guint8 old_auto_ack = p134_current.exit_ack;
        assert(p134_current.exit_phase == P136_EXIT_SENT && !p128_reserved);
        incoming_ring(0x4314, 0);
        before_exit = sends;
        command("call-auto 14\n");
        peer_message(0x4313, 0, old_cursor, old_auto_ack, NULL, 0);
        assert(r35_call_ready(&g_r35_session) && sends == before_exit);
        time_us = p136_call_deadline;
        command("call-auto 15\n");
        assert(p134_current.generation == 15 && p134_current.exit_phase == P136_EXIT_SENT &&
            sends == before_exit + 1);
        time_us = p134_current.exit_wait_deadline;
        tick();
        command("call-auto 15\n");
        peer_message(0x4313, 0, old_cursor, old_auto_ack, NULL, 0);
        assert(p134_current.exit_wait_reported && r35_call_ready(&g_r35_session) &&
            sends == before_exit + 1);
        peer_message(0x4314, 0, p134_current.cursor, p134_current.exit_ack, NULL, 0);
        assert(!r35_call_ready(&g_r35_session) && sends == before_exit + 1 && !p128_reserved);
        printf("P136_NATIVE_CALL_AUTO=PASS\n");

        /* An attached Answer uses the current CTP pair and only binds after
         * CONNECT and the two matching peer OPENs on the same transport. */
        const guint16 answer_pair = 0x4351;
        p139_audio_ice_state(NICE_COMPONENT_STATE_READY);
        incoming_ring(answer_pair, 0);
        incoming_capabilities(answer_pair);
        assert(p128_attached_generation == 16);
        gint64 unattended = p136_call_deadline;
        guint16 answered_video = p128_attached_channel;
        guint16 talk_channel = answered_video + 131;
        guint8 talk_open[15] = {0xcd, 0xab, 1, 0, 7, 0, 0, 0, 'R', 'T', 'P', 'C'};
        guint8 talk_short[10] = {0, 0x11, 0x18, 2};
        write_le16(talk_open + 12, talk_channel);
        talk_open[14] = 1;
        write_le16(talk_short + 8, talk_channel);
        receive(0, talk_open, sizeof(talk_open));
        command("audio r a16\n");
        guint16 answered_rx = p139_rx.channel;
        assert(answered_rx && !p139_tx.channel && p134_current.answer_phase == ANSWER_NONE);
        rtpc_response(2, answered_rx);
        tick();
        assert(p139_rx.stage == AUDIO_RX);

        /* Isolated scalar observation replay on the real attached RX path.
         * Save/restore synthetic state so the existing Answer scenario is
         * byte-for-byte unchanged. No wire actions are required. */
        {
            __typeof__(p139_rx) saved_rx = p139_rx;
            gint64 saved_time = time_us;
            guint sent_before = sends;
            guint8 probe[20 + P139_SAMPLES] = {0, 6};
            write_le16(probe + 2, sizeof(probe) - 8);
            write_le16(probe + 4, answered_rx);
            probe[8] = 0x80; probe[9] = 8; probe[19] = 1;
            const guint16 seqs[] = {65535, 0, 1, 1, 0, 3};
            const guint32 stamps[] = {0xffffffa0u, 0x40u, 0xe0u, 0xe0u, 0x40u, 0x221u};
            for (guint i = 0; i < sizeof(seqs) / sizeof(seqs[0]); ++i) {
                if (i) time_us += i == 1 ? 1000 : 20000;
                probe[10] = seqs[i] >> 8; probe[11] = seqs[i] & 255;
                probe[12] = stamps[i] >> 24; probe[13] = (stamps[i] >> 16) & 255;
                probe[14] = (stamps[i] >> 8) & 255; probe[15] = stamps[i] & 255;
                assert(p139_receive_audio(probe, sizeof(probe)));
            }
            write_le16(probe + 4, answered_rx + 1);
            assert(p139_receive_audio(probe, sizeof(probe)));
            write_le16(probe + 4, answered_rx);
            probe[0] = 1;
            assert(p139_receive_audio(probe, sizeof(probe)));
            probe[0] = 0;
            p139_rx.stage = AUDIO_OPEN_WAIT;
            assert(p139_receive_audio(probe, sizeof(probe)));
            p139_rx.stage = AUDIO_RX;
            P139RxObservation *o = &p139_rx.observation[0];
            assert(o->seen == 9 && o->stage == 1 && o->channel == 1 && o->shape == 1);
            assert(o->accepted == 4 && o->rate == 0 && o->duplicate == 1 && o->reordered == 1);
            assert(o->seq_holes == 1 && o->ts_mismatch == 1 && o->burst == 1);
            assert(o->ipc_ok + o->ipc_blocked + o->ipc_failed == o->accepted);
            assert(p139_rx.packets == 4 && sends == sent_before);
            assert(!p139_rx.observation[1].seen && !p139_rx.observation[2].seen);
            p139_rx = saved_rx;
            time_us = saved_time;
            printf("P139_RX_DIAGNOSTIC_REPLAY=PASS\n");
            /* A burst of six valid ordered frames must not lose speech.
             * The seventh and eighth are bounded; refill exactly one credit
             * at the original 10 ms rate. Duplicates never consume credit. */
            for (guint i = 0; i < 8; ++i) {
                guint16 seq = 100 + i;
                guint32 stamp = 16000 + i * P139_SAMPLES;
                probe[10] = seq >> 8; probe[11] = seq & 255;
                probe[12] = stamp >> 24; probe[13] = stamp >> 16;
                probe[14] = stamp >> 8; probe[15] = stamp;
                assert(p139_receive_audio(probe, sizeof(probe)));
                if (i == 0)
                    assert(p139_receive_audio(probe, sizeof(probe)));
            }
            assert(p139_rx.packets == 6 && p139_rx.observation[0].rate == 2);
            assert(p139_rx.observation[0].duplicate == 1);
            time_us += P139_RX_CREDIT_US - 1;
            probe[11] = 108;
            assert(p139_receive_audio(probe, sizeof(probe)) && p139_rx.packets == 6);
            time_us += 1;
            probe[11] = 109;
            assert(p139_receive_audio(probe, sizeof(probe)) && p139_rx.packets == 7);
            assert(p139_rx.observation[0].rate == 3 && sends == sent_before);
            p139_rx = saved_rx;
            time_us = saved_time;
            printf("P139_RX_BURST_REPLAY=PASS\n");
        }

        before_exit = sends;
        command("call-answer 15\n");
        assert(sends == before_exit);
        command("call-answer 16\n");
        assert(p134_current.answer_phase == ANSWER_VOICE_SENT);
        assert(r35_read_be16(sent_frame + 14) == 14 &&
            r35_read_be16(sent_frame + 16) == 0x0070 &&
            !memcmp(sent_frame + 18, p134_current.source, 10) && sent_frame[28] == 1);
        cursor = p134_current.cursor;
        guint8 voice_ack = p134_current.answer_ack;
        peer_message(answer_pair, 0, cursor, voice_ack, NULL, 0);
        assert(p134_current.answer_phase == ANSWER_CONNECT_READY);
        partial_next_write = 11;
        tick();
        assert(p134_current.answer_phase == ANSWER_CONNECT_WRITING);
        guint8 connect_ack = p134_current.answer_ack;
        peer_message(answer_pair, 0, cursor, connect_ack, NULL, 0);
        receive(0, talk_open, sizeof(talk_open));
        assert(p134_current.answer_phase == ANSWER_CONNECT_WRITING && !p139_tx.channel);
        block_write = FALSE;
        assert(p12_flush_tx());
        assert(p134_current.answer_phase == ANSWER_CONNECT_SENT &&
            r35_read_be16(sent_frame + 14) == 2 &&
            r35_read_be16(sent_frame + 16) == 0x000c);
        before_exit = sends;
        command("call-answer 16\n");
        peer_message(answer_pair + 1, 0, cursor, connect_ack, NULL, 0);
        peer_message(answer_pair, 0, cursor + 2, connect_ack, NULL, 0);
        peer_message(answer_pair, 0, cursor, voice_ack, NULL, 0);
        assert(sends == before_exit && p134_current.answer_phase == ANSWER_CONNECT_SENT);
        peer_message(answer_pair, 0, cursor, connect_ack, NULL, 0);
        assert(p134_current.answer_phase == ANSWER_MEDIA && !p139_tx.channel);
        peer_message(answer_pair, R35_CTP_FLAG_DATA, cursor, connect_ack,
            talk_short, sizeof(talk_short));
        tick(); /* The RTPC from before CONNECT ACK cannot bind. */
        assert(!p139_tx.channel && p136_call_deadline == unattended);
        receive(0, talk_open, sizeof(talk_open));
        partial_next_write = 11;
        tick();
        assert(p12_tx_pending && !p139_tx.channel);
        block_write = FALSE;
        assert(p12_flush_tx());
        tick();
        assert(p134_current.answer_phase == ANSWER_BOUND && p139_tx.channel == talk_channel &&
            !p136_call_deadline && p139_rx.stage == AUDIO_RX);

        char talk_line[400], talk_pcm[2 * P139_SAMPLES + 1];
        memset(talk_pcm, '5', sizeof(talk_pcm) - 1);
        talk_pcm[sizeof(talk_pcm) - 1] = 0;
        snprintf(talk_line, sizeof(talk_line), "audio t a16 %u %lld %s\n",
            p139_tx.revision, (long long)(time_us + 60000), talk_pcm);
        command(talk_line);
        assert(read_le16(audio_datagram + 4) == talk_channel && audio_sends == 1);
        command("audio m a16\n");
        assert(!p139_tx.count && p139_tx.channel == talk_channel);
        write_le16(audio_datagram + 4, answered_rx);
        assert(p139_receive_audio(audio_datagram, sizeof(audio_datagram)) && p139_rx.received);
        talk_short[2] = 0x98;
        peer_message(answer_pair, R35_CTP_FLAG_DATA, p134_current.cursor, connect_ack,
            talk_short, sizeof(talk_short));
        command(talk_line);
        assert(!p139_tx.channel && audio_sends == 1 && p139_peer_close_pending(16));

        time_us = unattended;
        before_exit = sends;
        command("call-auto 16\n");
        assert(sends == before_exit && !p128_attached_stopping);
        time_us = p128_attached_deadline;
        tick();
        assert(p128_attached_stopping && !p80_media_forwarding_enabled &&
            p134_current.exit_phase == P136_EXIT_SENT && r35_call_ready(&g_r35_session));
        auto_ack = p134_current.exit_ack;
        tick();
        assert(p134_current.exit_ack == auto_ack && !p128_attached_release);
        peer_message(answer_pair, 0, p134_current.cursor, auto_ack, NULL, 0);
        tick();
        assert(!r35_call_ready(&g_r35_session) && p128_reserved);
        rtpc_response(4, answered_rx);
        rtpc_response(4, answered_video);
        peer_message(answer_pair, 0, p134_current.cursor,
            (guint8)(p128_attached_sequence + 1u), NULL, 0);
        assert(p128_reserved && p139_peer_close_pending(16));
        guint8 talk_close[10] = {0xef, 1, 3, 0, 2, 0, 0, 0};
        write_le16(talk_close + 8, talk_channel);
        receive(0, talk_close, sizeof(talk_close));
        tick();
        assert(!p128_reserved && !p128_attached_generation);

        /* The same scoped ACK is stale after the Answer wait expires. */
        incoming_ring(answer_pair + 2, 0);
        incoming_capabilities(answer_pair + 2);
        command("call-answer 17\n");
        peer_message(answer_pair + 2, 0, p134_current.cursor, p134_current.answer_ack, NULL, 0);
        tick();
        assert(p134_current.answer_phase == ANSWER_CONNECT_SENT);
        time_us = p134_current.answer_deadline;
        peer_message(answer_pair + 2, 0, p134_current.cursor, p134_current.answer_ack, NULL, 0);
        tick();
        assert(p134_current.answer_phase == ANSWER_FAILED && !p139_tx.channel &&
            r35_call_ready(&g_r35_session) && p128_reserved);
        before_exit = sends;
        command("call-answer 17\n");
        assert(sends == before_exit);
        peer_message(answer_pair + 2, R37_CTP_FLAG_FIN, p134_current.cursor,
            0, release, sizeof(release));
        guint16 failed_video = p128_attached_channel;
        tick();
        rtpc_response(4, failed_video);
        assert(!p128_reserved);
        printf("P139_NATIVE_ATTACHED_ANSWER_CAP=PASS\n");
        return 0;
    }

    if (reconnect) {
        assert(access(p128_marker, F_OK) != 0 && sends == 0);
        guint16 channel = open_preview("open 1\n");
        assert(p128_reserved && access(p128_marker, F_OK) == 0);
        p135_on_listener_ready(); /* duplicate READY, current owner ACTIVE */
        assert(p128_reserved && access(p128_marker, F_OK) == 0);
        command("stop 1\n");
        p135_on_listener_ready(); /* duplicate READY, current owner STOPPING */
        assert(p128_reserved && access(p128_marker, F_OK) == 0);
        check_preview_close(channel);
        tick();
        assert(preview.release_sent);
        peer_ctp(0, preview.ack, preview.release_ack, NULL, 0);
        tick();
        rtpc_response(4, channel);
        assert(preview.stage == PREVIEW_IDLE && !p128_reserved);
        assert(access(p128_marker, F_OK) != 0);
        incoming_ring(0x4300, 0);
        assert(g_r35_session.call_generation == 1 && g_r54_call_adoption.diag.invite_ack_sent);
        incoming_capabilities(0x4300);
        assert(g_r54_peer_data_ack_flushed && p128_attached_generation == 1 &&
            p128_reserved && access(p128_marker, F_OK) == 0);
        p135_on_listener_ready();
        assert(p128_reserved && access(p128_marker, F_OK) == 0);
        printf("P135_NATIVE_GENERATION_RECOVERY=PASS\n");
        return 0;
    }

    guint16 first = open_preview("open 1\n");
    guint16 first_rx;
    guint16 peer_audio = check_preview_audio(&first_rx);
    guint16 first_connection = preview.connection;
    /* VOICE_STATUS is scoped data, not a call terminal or TX grant. */
    guint8 voice[14] = {0, 0x70};
    for (guint state = 0; state < 2; ++state) {
        voice[12] = state;
        guint8 cursor = preview.ack;
        peer_ctp(R35_CTP_FLAG_DATA, cursor, preview.sequence, voice, sizeof(voice));
        assert(preview.ack == (guint8)(cursor + 1u));
        assert(preview.stage == PREVIEW_ACTIVE && !preview.released &&
            !preview.stop_requested && !preview.peer_release_pending && p128_reserved);
        peer_ctp(R35_CTP_FLAG_DATA, cursor, preview.sequence, voice, sizeof(voice));
        assert(preview.ack == (guint8)(cursor + 1u) && !preview.released);
    }
    check_rtp(TRUE);
    assert(forwarded == 2);
    guint8 before_keepalive = preview.sequence;
    time_us += 20 * G_USEC_PER_SEC;
    tick();
    assert(sent_length == 40 && sent_frame[8] == R35_CTP_FLAG_DATA);
    assert(r35_read_be16(sent_frame + 14) == 0 && sent_frame[12] == before_keepalive);
    assert(preview.sequence == before_keepalive && preview.refresh_pending);
    peer_ctp(0, preview.ack, before_keepalive - 1u, NULL, 0);
    assert(preview.refresh_pending);
    peer_ctp(0, preview.ack, before_keepalive, NULL, 0);
    assert(!preview.refresh_pending && preview.refresh_sent_count == 1 &&
        preview.refresh_ack_count == 1 && forwarded == 2);

    assert(preview.hard_deadline == (1 + 600) * (gint64)G_USEC_PER_SEC);
    time_us = preview.hard_deadline;
    tick();
    check_preview_close(first);
    tick();
    /* Capture-derived RELEASE contract, independent of the serializer. */
    assert(sent_length == 44 && preview.release_sent);
    assert(sent_frame[8] == R35_CTP_FLAG_DATA);
    assert(r35_read_be16(sent_frame + 14) == 3);
    assert(r35_read_be16(sent_frame + 16) == R37_OP_RELEASE);
    assert(sent_frame[18] == 0);
    check_rtp(FALSE);
    tick();
    assert(preview.stage == PREVIEW_RELEASE && stops == 0);
    guint8 voice_cursor = preview.ack;
    peer_ctp(R35_CTP_FLAG_DATA, voice_cursor, preview.release_ack, voice, sizeof(voice));
    assert(preview.ack == (guint8)(voice_cursor + 1u));
    assert(!preview.released && !preview.peer_release_pending && p128_reserved);
    peer_ctp(0, preview.ack, preview.release_ack, NULL, 0);
    assert(preview.released && p128_reserved);
    tick();
    assert(preview.stage == PREVIEW_TERMINAL && stops == 1);
    expect_mediareq(0x94, first);
    assert(sent_frame[8] == (R35_CTP_FLAG_DATA | R37_CTP_FLAG_FIN));
    rtpc_response(4, first + 1);
    time_us += P12_STEP_TIMEOUT_SECONDS * G_USEC_PER_SEC;
    tick(); /* Matching CLOSE remains admissible while awaiting terminal. */
    assert(access(p128_marker, F_OK) == 0 && preview.stage == PREVIEW_TERMINAL);
    rtpc_response(4, first);
    assert(access(p128_marker, F_OK) != 0 && preview.stage == PREVIEW_IDLE);

    /* No ICE reset between previews. Reuse the peer's channel with the
     * opposite negotiation order. The old scoped request and old RTP
     * revision cannot carry authority into the new transaction. */
    guint8 reopen_rtpc[15] = {0xcd, 0xab, 1, 0, 7, 0, 0, 0, 'R', 'T', 'P', 'C'};
    write_le16(reopen_rtpc + 12, peer_audio);
    reopen_rtpc[14] = 1;
    command("open 2\n");
    receive(0, reopen_rtpc, sizeof(reopen_rtpc)); /* Before new peer capabilities. */
    guint16 second = finish_preview_open();
    assert(second > first);
    guint8 reopen_audio[10] = {0, 0x11, 0x18, 2};
    write_le16(reopen_audio + 8, peer_audio);
    peer_message(first_connection ^ 0x8000u, R35_CTP_FLAG_DATA, preview.ack,
        preview.sequence, reopen_audio, sizeof(reopen_audio));
    assert(!preview.peer_short_channel);
    guint8 short_cursor = preview.ack;
    peer_ctp(R35_CTP_FLAG_DATA, short_cursor, preview.sequence,
        reopen_audio, sizeof(reopen_audio));
    tick();
    assert(!p139_tx.channel);
    receive(0, reopen_rtpc, sizeof(reopen_rtpc));
    block_write = TRUE;
    tick();
    assert(p12_tx_pending && !p139_tx.channel);
    receive(0, reopen_rtpc, sizeof(reopen_rtpc));
    block_write = FALSE;
    assert(p12_flush_tx());
    tick();
    assert(p139_tx.channel == peer_audio);
    char stale_frame[400], fresh_frame[400], audio_payload[321];
    memset(audio_payload, '5', sizeof(audio_payload) - 1);
    audio_payload[320] = 0;
    snprintf(stale_frame, sizeof(stale_frame), "audio t p1 %u %lld %s\n",
        p139_tx.revision, (long long)(time_us + 60000), audio_payload);
    snprintf(fresh_frame, sizeof(fresh_frame), "audio t p2 %u %lld %s\n",
        p139_tx.revision, (long long)(time_us + 60000), audio_payload);
    guint prior_audio = audio_sends;
    command(stale_frame);
    assert(audio_sends == prior_audio);
    command(fresh_frame);
    assert(audio_sends == prior_audio + 1);
    assert(read_le16(audio_datagram + 4) == peer_audio);
    guint16 reopened_rx = open_preview_audio_rx(peer_audio);
    assert(p139_rx.generation == 2 && reopened_rx != first_rx &&
        p139_tx.channel == peer_audio);
    write_le16(audio_datagram + 4, first_rx);
    assert(p139_receive_audio(audio_datagram, sizeof(audio_datagram)) && !p139_rx.received);
    write_le16(audio_datagram + 4, reopened_rx);
    audio_datagram[1] = 2;
    assert(p139_receive_audio(audio_datagram, sizeof(audio_datagram)) && !p139_rx.received);
    audio_datagram[1] = 6;
    assert(p139_receive_audio(audio_datagram, sizeof(audio_datagram)) && p139_rx.received);
    reopen_audio[2] = 0x98;
    write_le16(reopen_audio + 8, peer_audio + 1);
    peer_ctp(R35_CTP_FLAG_DATA | R37_CTP_FLAG_FIN, preview.ack, preview.sequence,
        reopen_audio, sizeof(reopen_audio));
    assert(!p139_tx.channel && preview.stage == PREVIEW_ACTIVE && !preview.released);
    receive(0, reopen_rtpc, sizeof(reopen_rtpc));
    tick();
    tick();
    assert(!p139_tx.channel);
    reopen_audio[2] = 0x18;
    write_le16(reopen_audio + 8, peer_audio);
    peer_ctp(R35_CTP_FLAG_DATA, short_cursor, preview.sequence,
        reopen_audio, sizeof(reopen_audio));
    tick();
    assert(!p139_tx.channel);
    peer_ctp(R35_CTP_FLAG_DATA, preview.ack, preview.sequence,
        reopen_audio, sizeof(reopen_audio));
    tick();
    assert(p139_tx.channel == peer_audio);
    guint8 peer_close[10] = {0xef, 1, 3, 0, 2, 0, 0, 0};
    write_le16(peer_close + 8, peer_audio);
    receive(0, peer_close, sizeof(peer_close));
    assert(!p139_tx.channel && !preview.released);
    tick();
    assert(sent_length == 20 && read_le16(sent_frame + 8) == 0x01ef &&
        read_le16(sent_frame + 10) == 4 && read_le16(sent_frame + 16) == peer_audio);
    guint before = sends;
    command("stop 1\n");
    assert(preview.stage == PREVIEW_ACTIVE && sends == before);
    const guint8 release[2] = {0, 0x0e};
    peer_ctp(R37_CTP_FLAG_FIN, preview.ack, preview.sequence, release, sizeof(release));
    incoming_ring(0x4300, 0);
    assert(g_r35_session.call_generation == 1 && g_r54_call_adoption.diag.invite_ack_sent);
    assert(preview.stop_requested && !preview.close_confirmed && access(p128_marker, F_OK) == 0);
    check_rtp(FALSE);
    before = sends;
    incoming_ring(0x4300, 1); /* Same CTP transaction, changed opaque bytes. */
    assert(g_r35_session.call_generation == 1 && sends == before);
    incoming_capabilities(0x4300);
    assert(g_r54_peer_data_ack_flushed && !p128_attached_generation);
    assert(g_r54_tx_state == R54_TX_STATE_MEDIA_TRIGGER_READY);
    assert(r42_attempted_call_generation == 0);

    incoming_ring(0x4301, 0); /* Identical payload, different transaction. */
    assert(g_r35_session.call_generation == 2 && g_r54_call_adoption.diag.invite_ack_sent);
    incoming_ring(0x4300, 0);
    peer_message(0x4300, R37_CTP_FLAG_FIN, 9, 0, release, sizeof(release));
    assert(g_r35_session.call_generation == 2 && r35_call_ready(&g_r35_session));
    incoming_capabilities(0x4301);
    incoming_capabilities(0x4301); /* Peer data replay during deferred admission. */
    assert(g_r54_peer_data_ack_flushed && !p128_attached_generation);
    assert(g_r54_tx_state == R54_TX_STATE_MEDIA_TRIGGER_READY);

    tick(); /* Peer RELEASE ACK. */
    assert(p139_rx.closing_channel == reopened_rx);
    rtpc_response(4, reopened_rx);
    guint8 released_sequence = preview.peer_release_sequence;
    guint8 peer_cursor = preview.ack;
    before = sends;
    peer_ctp(R37_CTP_FLAG_FIN, released_sequence, preview.sequence, release, sizeof(release));
    tick(); /* Repeat the lost CTP acknowledgement without a second release. */
    assert(sends == before + 1 && sent_length == 40 && sent_frame[8] == 0);
    assert(sent_frame[13] == peer_cursor && preview.ack == peer_cursor && p128_reserved);
    tick(); /* RTPC CLOSE. */
    check_preview_close(second);
    tick(); /* Final MEDIAREQ STOP. */
    assert(preview.stage == PREVIEW_TERMINAL && stops == 2);
    time_us += P12_STEP_TIMEOUT_SECONDS * G_USEC_PER_SEC;
    tick();
    rtpc_response(4, first);
    assert(preview.stage == PREVIEW_TERMINAL && p128_reserved && !p128_attached_generation);
    rtpc_response(4, second);
    assert(preview.stage == PREVIEW_IDLE && !p128_reserved);
    tick();
    guint16 attached = p128_attached_channel;
    assert(attached > second && p128_attached_generation == 2);
    assert(r42_attempted_call_generation == 2);
    expect_mediareq(0x14, attached);

    before = sends;
    command("attached-stop 1\n");
    rtpc_response(4, second);
    assert(sends == before && r42_media_stage == R42_MEDIA_ACTIVE);
    peer_message(0x4301, R37_CTP_FLAG_FIN, 9, 0, release, sizeof(release));
    assert(!r35_call_ready(&g_r35_session) && p128_attached_stopping);
    tick();
    assert(stops == 3 && !p80_media_forwarding_enabled);
    assert(r42_media_stage == R42_MEDIA_CHANNEL_CLOSE_WAIT);
    /* Leave this absent CLOSE dirty for the separate reconnect invocation. */
    assert(access(p128_marker, F_OK) == 0 && p128_attached_generation == 2);
    return 0;
}
