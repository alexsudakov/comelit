#!/usr/bin/env python3
"""Build the unified transport on the pinned R68 listener source."""

import argparse
import hashlib
from pathlib import Path

import entrance_p116_r68_ringid_probe_transform as r68

R68_SOURCE_SHA256 = "566ff0e554f3f2b1c7b2c89bfc1b7b3cdbb0d40a0c1eeba79500ad6f20cba420"
PREVIEW = Path(__file__).with_name("entrance_p128_preview.c")


def replace(source: str, old: str, new: str) -> str:
    if source.count(old) != 1:
        raise ValueError(f"P128 source anchor mismatch: {old.strip()!r}")
    return source.replace(old, new, 1)


def transform(source: str) -> str:
    source = r68.transform(source)
    if hashlib.sha256(source.encode()).hexdigest() != R68_SOURCE_SHA256:
        raise ValueError("P128 R68 source digest mismatch")

    for old, new in (
        ("#include <errno.h>", "#include <errno.h>\n#include <fcntl.h>"),
        ('#define RUN_DIR     "/run/comelit-p2p"',
         '#ifndef RUN_DIR\n#define RUN_DIR     "/run/comelit-p2p"\n#endif'),
        ("    P12_TX_R54_INVITE_ACK,", "    P12_TX_PREVIEW,\n    P12_TX_PREVIEW_DOOR,\n    P12_TX_PREVIEW_RELEASE_ACK,\n    P12_TX_PREVIEW_CONTROL_ACK,\n    P12_TX_P139_AUDIO,\n    P12_TX_P134_CALL_ACK,\n    P12_TX_P136_CALL_RELEASE,\n    P12_TX_P139_ANSWER,\n    P12_TX_R54_INVITE_ACK,"),
        ("static unsigned r42_attempted_call_generation = 0;",
         """static unsigned r42_attempted_call_generation = 0;
static gboolean p128_reserve(void);
static gboolean p139_answer_waiting(void);
static void p137_reset_release_diag(void);
static void p128_attached_stop(guint64 generation);
static gboolean p128_ignore_invite(const guint8 *body, guint len);
static gboolean p128_reserved;
static guint16 p128_allocate_channel(void);
static gboolean p128_call_ambiguous;
static gint64 p128_call_admission_deadline;
#define P136_CALL_AUTO_SECONDS 120
static gint64 p136_call_deadline;
static unsigned p136_call_generation;
static gboolean p136_call_due_reported;
static gboolean p128_control_open;
static unsigned p128_attached_generation;
static unsigned p128_attached_connection;
static guint16 p128_attached_channel;
static guint8 p128_attached_source[10], p128_attached_dest[10];
static gint64 p128_attached_deadline;
static gboolean p128_attached_stopping;
static gboolean p128_attached_release;
static gboolean p128_attached_release_ambiguous;
static gboolean p128_attached_close;
static unsigned p128_attached_stop_flushed;
static gboolean p134_attached_stop_queued, p134_attached_stop_ack;
static guint8 p128_attached_sequence, p128_attached_ack;
static gint64 p128_attached_refresh_deadline;

static R35MediaRequestSources
r42_media_profile(guint16 channel)
{
    return (R35MediaRequestSources){
        .form = R35_FORM_TUNNEL,
        .video_request = 1,
        .media_channel_id = channel,
        .max_rtp_payload = 0xffffu,
        .profile_halfwords = {0x0320u, 0x01e0u, 0x0140u},
        .profile_halfword_3 = 0x00f0u,
        .profile_byte_4 = 0x10u,
    };
}"""),
        ("    guint16 seed;\n    guint16 channel_id;\n\n    if (!r35_call_ready",
         "    guint16 channel_id;\n\n    if (!r35_call_ready"),
        ("""    seed = (guint16)(g_random_int() & 0x7fffu);
    channel_id = v4_allocate_channel_id(seed);
    if (channel_id == 0u)
        return FALSE;""",
         """    channel_id = p128_allocate_channel();
    if (!channel_id || !p128_reserve())
        return TRUE; /* Keep CALL_INIT signaling independent of reservation. */"""),
        ("    r42_media_channel_id = channel_id;",
         """    r42_media_channel_id = channel_id;
    p128_attached_generation = g_r35_session.call_generation;
    p137_reset_release_diag();
    p128_attached_connection = g_r35_session.call_ctp_connection;
    p128_attached_channel = channel_id;
    memcpy(p128_attached_source, g_r35_session.source_logical, 10);
    memcpy(p128_attached_dest, g_r35_session.dest_logical, 10);
    p128_attached_deadline = g_get_monotonic_time() + 600 * (gint64)G_USEC_PER_SEC;
    p128_attached_release = FALSE;
    p128_attached_release_ambiguous = FALSE;
    p128_attached_close = FALSE;
    p128_attached_stop_flushed = 0;
    p134_attached_stop_queued = FALSE;
    p134_attached_stop_ack = FALSE;
    p128_attached_refresh_deadline = 0;
    p128_attached_stopping = FALSE;
    printf("P128_ATTACHED_OWNER=%u\\n", p128_attached_generation);"""),
        ("""    memset(&src, 0, sizeof(src));
    src.form = R35_FORM_TUNNEL;
    src.video_request = 1;
    src.profile_selector = 0;
    src.media_channel_id = (unsigned)r42_media_channel_id;
    src.max_rtp_payload = 0xffffu;
    src.channel_profile_word = 0u;
    src.profile_halfwords[0] = 0x0320u;
    src.profile_halfwords[1] = 0x01e0u;
    src.profile_halfwords[2] = 0x0140u;
    src.profile_halfword_3 = 0x00f0u;
    src.profile_byte_4 = 0x10u;

    r42_media_stage = R42_MEDIAREQ_OPEN_TX;""",
         """    src = r42_media_profile(r42_media_channel_id);

    r42_media_stage = R42_MEDIAREQ_OPEN_TX;"""),
        ("    rc = r35_enable_rtp(&g_r35_session, (unsigned)r42_media_channel_id);",
         """    if (p128_attached_stopping)
        return TRUE;
    rc = r35_enable_rtp(&g_r35_session, (unsigned)r42_media_channel_id);"""),
        ("            r58_stop_publish_closed();",
         """            /* P12 completion already proves the STOP write. The
             * local R58 disposal marker cannot release the reservation. */
            p128_attached_stop_flushed = p128_attached_generation;
            printf("P134_ATTACHED_STOP_FLUSHED=%u\\n", p128_attached_generation);"""),
        ("""            if (!r42_queue_mediareq_open()) {""",
         """            if (p128_attached_stopping) {
                /* No MEDIAREQ OPEN was queued. Only the RTPC needs closing. */
                p128_attached_stop_flushed = p128_attached_generation;
                if (!r42_queue_media_channel_close())
                    r42_media_stage = R42_MEDIA_FAILED;
            } else if (!r42_queue_mediareq_open()) {"""),
        ("""    g_r54_pending_peer_capabilities = 0;
    g_r54_peer_data_ack_enqueued = 0;""",
         """    g_r54_pending_peer_capabilities = 0;
    g_r54_pending_peer_video_requested = 0;
    g_r54_peer_data_ack_enqueued = 0;"""),
        ("""    case R54_TX_STATE_MEDIA_TRIGGER_READY:
        if (!r54_trigger_r42_media_open""",
         """    case R54_TX_STATE_MEDIA_TRIGGER_READY:
        if (!p128_control_open || !r35_call_ready(&g_r35_session) ||
            !g_r54_pending_peer_video_requested || p128_call_ambiguous ||
            g_get_monotonic_time() >= p128_call_admission_deadline) {
            g_r54_tx_state = R54_TX_STATE_IDLE;
            return TRUE;
        }
        if (p128_reserved)
            return TRUE; /* Keep this transaction's first OPEN eligible. */
        if (!r54_trigger_r42_media_open"""),
        ("static void\np12_tx_completed(P12TxKind kind)",
         "static void v4_door_set_deadline(void);\n"
         "static gboolean p12_parse_control_response(const guint8 *, guint, guint16,\n"
         "    guint16, gboolean, guint16 *, guint16 *);\n\n"
         + PREVIEW.read_text(encoding="utf-8") + "\n\n"
         "static void\np12_tx_completed(P12TxKind kind)"),
        ("        case P12_TX_R54_INVITE_ACK:\n",
         """        case P12_TX_PREVIEW:
            preview_tx_completed();
            break;

        case P12_TX_PREVIEW_DOOR:
            if (!preview_door_tx_completed()) {
                failed = TRUE;
                if (loop)
                    g_main_loop_quit(loop);
            }
            break;

        case P12_TX_PREVIEW_RELEASE_ACK:
            preview.peer_release_pending = FALSE;
            preview_try_terminal();
            break;

        case P12_TX_PREVIEW_CONTROL_ACK:
            preview.control_ack_flushed++;
            break;

        case P12_TX_P139_AUDIO:
            p139_audio_tx_completed();
            break;

        case P12_TX_P134_CALL_ACK:
            p134_ack_completed();
            break;

        case P12_TX_P139_ANSWER:
            p139_answer_tx_completed();
            break;

        case P12_TX_P136_CALL_RELEASE:
            p136_exit_tx_completed();
            break;

        case P12_TX_R54_INVITE_ACK:
"""),
        ("""        case P12_TX_R67_ATTACHED_REFRESH:
            if (!r67_attached_refresh_tx_completed()) {""",
         """        case P12_TX_R67_ATTACHED_REFRESH:
            if (r67_attached_refresh_tx_completed()) {
                if (!p128_attached_stopping &&
                    p128_attached_generation == g_r35_session.call_generation)
                    p128_attached_refresh_deadline = g_get_monotonic_time() +
                        P12_STEP_TIMEOUT_SECONDS * (gint64)G_USEC_PER_SEC;
            } else {"""),
        ("            p12_tx_offset += (guint)n;",
         """            p12_tx_offset += (guint)n;
            /* First progress in the existing writer, including partial writes. */
            if (p12_tx_kind == P12_TX_P134_CALL_ACK &&
                p137_release_diag.ack == P137_ACK_QUEUED)
                p137_ack_stage(P137_ACK_FLUSHED);"""),
        ("    p12_tx_completed(completed);\n    return TRUE;",
         """    p12_tx_completed(completed);
    if (!p12_tx_pending && g_r54_tx_state == R54_TX_STATE_NEED_INVITE_ACK)
        (void)r54_tx_drive();
    return TRUE;"""),
        ("        if (r66_call_time_door_note_control_response(request_id, body, body_len)) {",
         """        if (preview_receive(request_id, body, body_len)) {
            p12_consume_post_ack(frame_len);
            continue;
        }

        if (r66_call_time_door_note_control_response(request_id, body, body_len)) {"""),
        ("""    if (prefix == 0x1800u && action == 0x0000u) {
        g_r66_call_time_door_ack_observed = TRUE;""",
         """    R35CtpEnvelopeView view;
    if (prefix == 0x1800u && action == 0x0000u &&
        r35_call_ready(&g_r35_session) &&
        g_r66_call_time_door_generation == g_r35_session.call_generation &&
        r35_parse_ctp_envelope(body, body_len, &view) &&
        view.connection == (g_r35_session.call_ctp_connection ^ 0x8000u) &&
        view.acknowledgement == g_r66_call_time_door_sequence_after &&
        memcmp(view.source_raw, g_r35_session.dest_logical, 10) == 0 &&
        memcmp(view.dest_raw, g_r35_session.source_logical, 10) == 0) {
        g_r66_call_time_door_ack_observed = TRUE;"""),
        ("                v4_ring_observed =\n                    TRUE;",
         """                p128_call_admission_deadline = g_get_monotonic_time() +
                    120 * (gint64)G_USEC_PER_SEC;
                p136_call_deadline = g_get_monotonic_time() +
                    P136_CALL_AUTO_SECONDS * (gint64)G_USEC_PER_SEC;
                p136_call_generation = g_r35_session.call_generation + 1u;
                p136_call_due_reported = FALSE;
                if (p128_call_ambiguous &&
                    r35_read_be16(body + 2) == (preview.connection ^ 0x8000u) &&
                    preview.stage != PREVIEW_IDLE)
                    preview_uncertain("AMBIGUOUS_SCOPE"); /* The same pair cannot demux both calls. */
                else {
                    if (preview.opened && !preview.stop_requested &&
                        preview.stage != PREVIEW_IDLE && preview.stage != PREVIEW_UNCERTAIN)
                        printf("P134_PREVIEW_HANDOFF=%llu\\n",
                            (unsigned long long)preview.generation);
                    preview_stop("CALL_HANDOFF");
                }
                if (p128_attached_generation &&
                    r35_read_be16(body + 2) == (p128_attached_connection ^ 0x8000u))
                    p128_attached_release_ambiguous = TRUE;
                p128_attached_stop(p128_attached_generation);
                p134_retire_current();
                printf("P128_RING_ADOPTED=%u\\n", g_r35_session.call_generation + 1u);
                v4_ring_observed =
                    TRUE;"""),
        ('    printf("R42_ATTACHED_MEDIA_ACTIVE=true\\n");',
         '    printf("P128_ATTACHED_ACTIVE=%u\\n", p128_attached_generation);'),
        ("    r58_stop_drive(&g_r35_session);\n    fflush(stdout);",
         "    fflush(stdout);"),
        ("""    if (g_r54_call_adoption.diag.peer_capabilities_seen) {
        r54_tx_terminal_failure(R53_STAGE_MEDIA_TRIGGER_REJECTED);""",
         """    if (g_r54_tx_state == R54_TX_STATE_MEDIA_TRIGGER_READY &&
        peer_view->sequence == g_r54_pending_peer_view.sequence)
        return TRUE;
    if (g_r54_call_adoption.diag.peer_capabilities_seen) {
        r54_tx_terminal_failure(R53_STAGE_MEDIA_TRIGGER_REJECTED);"""),
        ("""                    int r37_on_current_call =
                        (r37_local_connection == g_r35_session.call_ctp_connection);""",
         """                    int r37_on_current_call =
                        !p128_call_ambiguous &&
                        r37_local_connection == g_r35_session.call_ctp_connection &&
                        memcmp(r37_view.source_raw, g_r35_session.dest_logical, 10) == 0 &&
                        memcmp(r37_view.dest_raw, g_r35_session.source_logical, 10) == 0;"""),
        ("""                        R35Result r37_rc = r37_handle_capability_cleared(
                            &g_r35_session, &g_r37_telemetry, R35_FORM_TUNNEL);
                        (void)p12_flush_tx();""",
         """                        p128_attached_stop(g_r35_session.call_generation);
                        if (g_r54_tx_state == R54_TX_STATE_MEDIA_TRIGGER_READY)
                            g_r54_tx_state = R54_TX_STATE_IDLE;"""),
        ("""                        R35Result r37_rc = r37_handle_remote_release(
                            &g_r35_session, &g_r37_telemetry, R35_FORM_TUNNEL);
                        (void)p12_flush_tx();""",
         """                        p128_attached_stop(g_r35_session.call_generation);
                        r35_teardown_call(&g_r35_session);
                        g_r54_tx_state = R54_TX_STATE_IDLE;
                        printf("P128_CALL_RELEASED=%u\\n", g_r35_session.call_generation);"""),
        ("    r37_install_bounded_stop_control();",
         """    p128_control_init();"""),
        ("""static gboolean
stop_check_cb(gpointer data)
{
    (void)data;

    if (!g_file_test(STOP_FILE, G_FILE_TEST_EXISTS))
        return G_SOURCE_CONTINUE;

    if (pseudotcp_graceful_stop_started)
        return G_SOURCE_CONTINUE;
""",
         """static void p128_tick(void);
static void p128_preview_write_failed(void);

static gboolean
p128_begin_graceful_stop(gint64 bound, gboolean rotation)
{
    if (pseudotcp_graceful_stop_started)
        return G_SOURCE_CONTINUE;
    if (rotation) {
        printf("P136_LISTENER_ROTATION=%s\\n", bound ? "DRAINED" : "IDLE");
        fflush(stdout);
    }
"""),
        ("""            g_main_loop_quit(loop);
        return G_SOURCE_REMOVE;
    }

    guint drained = pseudotcp_drain_before_graceful_close();""",
         """            g_main_loop_quit(loop);
        if (rotation)
            failed = TRUE;
        return G_SOURCE_REMOVE;
    }

    guint drained = pseudotcp_drain_before_graceful_close();"""),
        ("""    pseudo_tcp_socket_close(pseudo_tcp, FALSE);
    printf("PSEUDOTCP_GRACEFUL_CLOSE_REQUESTED=true\\n");
    printf("PSEUDOTCP_GRACEFUL_CLOSE_FORCE=false\\n");

    pseudotcp_graceful_stop_deadline_us =
        g_get_monotonic_time() +
        ((gint64)PSEUDOTCP_GRACEFUL_STOP_TIMEOUT_MS * 1000);""",
         """    pseudotcp_graceful_stop_deadline_us =
        g_get_monotonic_time() +
        ((gint64)PSEUDOTCP_GRACEFUL_STOP_TIMEOUT_MS * 1000);
    if (bound && bound < pseudotcp_graceful_stop_deadline_us)
        pseudotcp_graceful_stop_deadline_us = bound;
    if (g_get_monotonic_time() >= pseudotcp_graceful_stop_deadline_us)
        return pseudotcp_graceful_stop_poll_cb(NULL);

    printf("PSEUDOTCP_GRACEFUL_CLOSE_REQUESTED=true\\n");
    printf("PSEUDOTCP_GRACEFUL_CLOSE_FORCE=false\\n");
    pseudo_tcp_socket_close(pseudo_tcp, FALSE);"""),
        ("""        fprintf(stderr, "PSEUDOTCP_GRACEFUL_CLOSE_POLL_START=FAIL\\n");""",
         """        failed = TRUE;
        fprintf(stderr, "PSEUDOTCP_GRACEFUL_CLOSE_POLL_START=FAIL\\n");"""),
        ("static guint16\nread_le16(",
         """static gboolean
stop_check_cb(gpointer data)
{
    (void)data;
    if (pseudotcp_graceful_stop_started)
        return G_SOURCE_CONTINUE;
    if (g_file_test(STOP_FILE, G_FILE_TEST_EXISTS))
        return p128_begin_graceful_stop(0, FALSE);
    p128_tick();
    return G_SOURCE_CONTINUE;
}

static guint16
read_le16("""),
        ("""    if (!pseudo_tcp) {
        printf("PSEUDOTCP_GRACEFUL_CLOSE_COMPLETE=true\\n");
        fflush(stdout);
        if (loop)
            g_main_loop_quit(loop);
        return G_SOURCE_REMOVE;
    }

    guint64 next_clock = 0;
    if (!pseudo_tcp_socket_get_next_clock(pseudo_tcp, &next_clock)) {
        printf("PSEUDOTCP_GRACEFUL_CLOSE_COMPLETE=true\\n");
        printf("PSEUDOTCP_GRACEFUL_CLOSE_TIMEOUT=false\\n");
        fflush(stdout);
        if (loop)
            g_main_loop_quit(loop);
        return G_SOURCE_REMOVE;
    }

    if (g_get_monotonic_time() >= pseudotcp_graceful_stop_deadline_us) {
        printf("PSEUDOTCP_GRACEFUL_CLOSE_COMPLETE=false\\n");
        printf("PSEUDOTCP_GRACEFUL_CLOSE_TIMEOUT=true\\n");
        printf("PSEUDOTCP_GRACEFUL_CLOSE_FORCE_RST_SENT=false\\n");
        fflush(stdout);
        if (loop)
            g_main_loop_quit(loop);
        return G_SOURCE_REMOVE;
    }

    return G_SOURCE_CONTINUE;""",
         """    gboolean expired = g_get_monotonic_time() >= pseudotcp_graceful_stop_deadline_us;
    guint64 next_clock = 0;
    if (!expired && pseudo_tcp && !pseudo_tcp_socket_is_closed(pseudo_tcp) &&
        pseudo_tcp_socket_get_next_clock(pseudo_tcp, &next_clock))
        return G_SOURCE_CONTINUE;

    if (expired || !pseudo_tcp) {
        failed = TRUE;
        printf("PSEUDOTCP_GRACEFUL_CLOSE_COMPLETE=false\\n");
        if (expired)
            printf("PSEUDOTCP_GRACEFUL_CLOSE_TIMEOUT=true\\n");
    } else {
        pseudotcp_open = FALSE;
        printf("PSEUDOTCP_GRACEFUL_CLOSE_COMPLETE=true\\n");
        printf("PSEUDOTCP_GRACEFUL_CLOSE_TIMEOUT=false\\n");
    }
    fflush(stdout);
    if (loop)
        g_main_loop_quit(loop);
    return G_SOURCE_REMOVE;"""),
        ("""    printf("PSEUDOTCP_CLOSED_CALLBACK_ERROR=%u\\n", error);""",
         """    printf("PSEUDOTCP_CLOSED_CALLBACK_ERROR=%u\\n", error);
    if (pseudotcp_graceful_stop_started) {
        if (error == 0) {
            if (g_get_monotonic_time() >= pseudotcp_graceful_stop_deadline_us) {
                (void)pseudotcp_graceful_stop_poll_cb(NULL);
                return;
            }
            pseudotcp_open = FALSE;
            printf("PSEUDOTCP_GRACEFUL_CLOSE_COMPLETE=true\\n");
            fflush(stdout);
            if (loop)
                g_main_loop_quit(loop);
            return;
        }
        printf("PSEUDOTCP_GRACEFUL_CLOSE_COMPLETE=false\\n");
    }"""),
        ("""    if (!pseudotcp_open &&
        pseudo_tcp_socket_is_closed(""",
         """    /* notify_clock may have just completed a graceful close inline. */
    if (!pseudotcp_graceful_stop_started && !pseudotcp_open &&
        pseudo_tcp_socket_is_closed("""),
        ("""    gchar buf[4096];

    while (TRUE) {""",
         """    if (pseudotcp_graceful_stop_started) {
        (void)pseudotcp_drain_before_graceful_close();
        return;
    }
    gchar buf[4096];

    while (TRUE) {"""),
        ("""            fprintf(
                stderr,
                "P12_PSEUDOTCP_SEND=FAIL error=%d\\n",""",
         """            p128_preview_write_failed();
            fprintf(
                stderr,
                "P12_PSEUDOTCP_SEND=FAIL error=%d\\n","""),
        ("""    if (!try_send_echo_ack() ||
        !try_send_uaut_open() ||""",
         """    if (pseudotcp_graceful_stop_started)
        return;
    if (!try_send_echo_ack() ||
        !try_send_uaut_open() ||"""),
        ("""    if (v4_door_stage != V4_DOOR_IDLE &&
        v4_door_deadline_us""",
         """    if (pseudotcp_graceful_stop_started)
        return G_SOURCE_REMOVE;
    if (v4_door_stage != V4_DOOR_IDLE &&
        v4_door_deadline_us"""),
        ("static gboolean\np80_try_forward_wrapped_rtp(",
         """static gboolean p139_receive_audio(const guint8 *packet, guint len);
static gboolean p128_preview_rtp;
static gboolean p128_preview_first_rtp;

/* In-flight media can arrive even if STOP preceded the first RTP packet.
 * A valid wrapper has a nonzero length in bytes 2..3, so its first four
 * bytes cannot be the zero PseudoTCP conversation. No profile is learned. */
_Static_assert(PSEUDOTCP_CONVERSATION == 0, "Recheck RTP/PseudoTCP demux");
static gboolean
p128_drop_stopped_rtp(const guint8 *packet, guint len)
{
    guint8 pt;
    if (p80_media_forwarding_enabled || !packet || len < 20u ||
        p80_read_le16(packet + 2u) + 8u != len ||
        !p80_rtp_v2_shape(packet + 8u, len - 8u, &pt))
        return FALSE;
    return pt == 99u || pt == 8u;
}

static gboolean
p80_try_forward_wrapped_rtp("""),
        ("    if (p80_try_forward_wrapped_rtp((const guint8 *)buf, len))",
         """    if (p139_receive_audio((const guint8 *)buf, len) ||
        p128_drop_stopped_rtp((const guint8 *)buf, len) ||
        p80_try_forward_wrapped_rtp((const guint8 *)buf, len))"""),
        ("    p116_observe_rtp(inner, inner_len, payload_type);",
         """    if (p128_preview_rtp)
        p128_preview_first_rtp = TRUE;
    p116_observe_rtp(inner, inner_len, payload_type);"""),
        ("""    guint16 port = payload_type == 99u
        ? P80_VIDEO_RTP_PORT : P80_AUDIO_RTP_PORT;

    if (!*target_ready)""",
         """    guint16 port = payload_type == 99u
        ? P80_VIDEO_RTP_PORT : P80_AUDIO_RTP_PORT;
    if (p128_preview_rtp)
        port = payload_type == 99u ? 18199u : 18108u;
    if (*target_ready)
        target->sin_port = htons(port);

    if (!*target_ready)"""),
    ):
        source = replace(source, old, new)

    # Poll the existing command pipe and pace audio on the same tick.
    # Polling at the frame interval would lose throughput to GLib timer drift.
    source = replace(source, "        100,\n        stop_check_cb,", "        5,\n        stop_check_cb,")

    state = "    NiceComponentState state =\n        (NiceComponentState)state_value;"
    source = replace(source, state, state + "\n    p139_audio_ice_state(state);")

    stop_tx = source.index("        case P12_TX_R35_MEDIA_STOP:")
    close_tx = source.index("        case P12_TX_R42_MEDIA_CHANNEL_CLOSE:", stop_tx)
    stop_completion = replace(
        source[stop_tx:close_tx],
        "                    g_r35_session.call_generation",
        "                    p128_attached_generation",
    )
    source = source[:stop_tx] + stop_completion + source[close_tx:]

    legacy_stop_result = r'''                        printf(
                            "R37_PROTOCOL_STOP_RESULT=%s\n",
                            r37_rc == R35_OK ? "STOP_SENT" : "NO_OP"
                        );
'''
    if source.count(legacy_stop_result) != 2:
        raise ValueError("P128 protocol STOP result anchors changed")
    source = source.replace(legacy_stop_result, "")

    # Extend the trusted internal target vocabulary without accepting a
    # generation from any public API; only the runtime can write this file.
    source = replace(source,
        "static V4DoorTarget v4_door_target = V4_DOOR_TARGET_NONE;",
        """static V4DoorTarget v4_door_target = V4_DOOR_TARGET_NONE;
static guint64 v4_door_requested_preview_generation;""")
    source = replace(source,
        "    V4DoorTarget target = V4_DOOR_TARGET_NONE;",
        """    V4DoorTarget target = V4_DOOR_TARGET_NONE;
    v4_door_requested_preview_generation = 0;""")
    source = replace(source,
        '    else if (g_strcmp0(value, "gate") == 0)\n        target = V4_DOOR_TARGET_GATE;',
        """    else if (g_strcmp0(value, "gate") == 0)
        target = V4_DOOR_TARGET_GATE;
    else if (g_str_has_prefix(value, "entrance-preview:")) {
        const gchar *digits = value + sizeof("entrance-preview:") - 1;
        guint64 generation = 0;
        gboolean valid = *digits >= '1' && *digits <= '9';
        for (; valid && *digits; ++digits) {
            if (*digits < '0' || *digits > '9' ||
                generation > (~(guint64)0 - (guint64)(*digits - '0')) / 10u)
                valid = FALSE;
            else
                generation = generation * 10u + (guint64)(*digits - '0');
        }
        if (valid && generation) {
            target = V4_DOOR_TARGET_ENTRANCE;
            v4_door_requested_preview_generation = generation;
        }
    }""")
    source = replace(source,
        "    g_r66_call_time_door_selected = r66_call_time_door_eligible();",
        """    if (v4_door_target == V4_DOOR_TARGET_ENTRANCE &&
        (preview_door_context() || v4_door_requested_preview_generation)) {
        v4_door_stage = V4_DOOR_SENDING;
        v4_door_writes_sent = 0;
        v4_door_send_started = FALSE;
        v4_door_set_deadline();
        if (!v4_door_requested_preview_generation ||
            v4_door_requested_preview_generation != preview.generation ||
            !preview_door_ready()) {
            printf("V4_DOOR_REJECT_STAGE=PREVIEW_NOT_READY\\n");
            v4_door_emit_result("REJECTED_NOT_READY");
            v4_door_reset();
            return G_SOURCE_CONTINUE;
        }
        printf("V4_DOOR_COMMAND_ACCEPTED=true\\n");
        printf("V4_DOOR_TARGET=entrance\\n");
        printf("V4_DOOR_EXISTING_CTPP_REUSED=true\\n");
        fflush(stdout);
        if (!preview_door_queue()) {
            v4_door_emit_result(v4_door_send_started ? "UNKNOWN_OUTCOME" : "FAILED_SAFE");
            preview_door_reset();
            if (v4_door_send_started) {
                p116_record_failure(P116_FAILURE_DOOR_WRITE, P116_PHASE_LISTENER_READY);
                failed = TRUE;
                if (loop)
                    g_main_loop_quit(loop);
                return G_SOURCE_REMOVE;
            }
            v4_door_reset();
        }
        return G_SOURCE_CONTINUE;
    }
    g_r66_call_time_door_selected = r66_call_time_door_eligible();""")
    source = replace(source,
        "    v4_door_signal_pending = 0;\n\n    v4_door_target = v4_door_read_target();",
        """    v4_door_signal_pending = 0;

    if (preview_door_generation) {
        (void)v4_door_read_target(); /* Consume only; never alter in-flight target. */
        printf("V4_PREVIEW_TIME_DOOR_OVERLAP_REJECTED=true\\n");
        fflush(stdout);
        return G_SOURCE_CONTINUE;
    }
    v4_door_target = v4_door_read_target();""")
    source = replace(source,
        """    if (pseudotcp_graceful_stop_started)
        return G_SOURCE_REMOVE;
    if (v4_door_stage != V4_DOOR_IDLE &&
        v4_door_deadline_us""",
        """    if (pseudotcp_graceful_stop_started)
        return G_SOURCE_REMOVE;
    if (preview_door_waiting && g_get_monotonic_time() >= preview_door_settle_until)
        preview_door_emit_settle_result();
    if (v4_door_stage != V4_DOOR_IDLE &&
        v4_door_deadline_us""")
    source = replace(source,
        "        if (g_r66_call_time_door_waiting_ack) {",
        """        if (preview_door_waiting) {
            preview_door_emit_settle_result();
            return G_SOURCE_REMOVE;
        }
        if (g_r66_call_time_door_waiting_ack) {""")

    # A new explicit action may still use the ordinary listener Door path.
    # A call-time write must not interleave with the stopped owner's sequence.
    door_media_ready = "        r42_media_stage == R42_MEDIA_ACTIVE;"
    if source.count(door_media_ready) != 2:
        raise ValueError("P128 call-time Door eligibility anchors changed")
    source = source.replace(
        door_media_ready, "        !p128_attached_stopping &&\n" + door_media_ready
    )

    close = source.index("            if (r42_media_stage == R42_MEDIA_CHANNEL_CLOSE_WAIT) {",
                         source.index("            /* R42_ATTACHED_TRIGGER_BEGIN */"))
    capabilities = source.index("            /* R42_CAPABILITIES_DIAGNOSTICS_BEGIN */", close)
    source = source[:close] + source[capabilities:]
    # Keep R68 body fingerprints as diagnostics. Suppression uses the exact
    # CTP INVITE transaction key within this registered transport.
    start = source.index("    gchar *digest =", source.index("\nv4_ring_is_retransmit("))
    end = source.index("    g_free(digest);", start)
    source = source[:start] + """    if (p128_ignore_invite(body, body_len))
        return TRUE;
    gchar *digest = g_compute_checksum_for_data(G_CHECKSUM_SHA256, body, body_len);
    if (digest) {
        printf("V4_RING_FRAME_SHA256=%s\\n", digest);
        v4_ring_probe_emit(body, body_len, "INITIAL");
    }
""" + source[end:]
    source = replace(source, "    return duplicate;\n}", "    return FALSE;\n}")

    # Admit terminal evidence for the exact old media transaction even if
    # R54 has already adopted another inbound call on this transport.
    source = replace(
        source,
        "        if (preview_receive(request_id, body, body_len)) {",
        """        guint16 attached_close_word;
        if (request_id == 0 && p128_attached_generation &&
            p128_attached_stop_flushed == p128_attached_generation &&
            r42_media_stage == R42_MEDIA_CHANNEL_CLOSE_WAIT &&
            p12_parse_control_response(body, body_len, 4, p128_attached_channel,
                FALSE, NULL, &attached_close_word)) {
            if (attached_close_word == 0) {
                p128_attached_close = TRUE;
                p137_note_close(TRUE);
                printf("P134_ATTACHED_CLOSE_CONFIRMED=%u\\n", p128_attached_generation);
                r42_media_stage = R42_MEDIA_CLOSED;
                r42_media_channel_id = 0;
                p128_attached_terminal();
            } else {
                p137_note_close(FALSE);
                r42_media_stage = R42_MEDIA_FAILED;
            }
            p12_consume_post_ack(frame_len);
            continue;
        }
        if (request_id == v4_ctpp_channel_id && p128_attached_generation) {
            R35CtpEnvelopeView view;
            if (r35_parse_ctp_envelope(body, body_len, &view) &&
                view.connection == (p128_attached_connection ^ 0x8000u) &&
                memcmp(view.source_raw, p128_attached_dest, 10) == 0 &&
                memcmp(view.dest_raw, p128_attached_source, 10) == 0) {
                if (p128_attached_refresh_deadline &&
                    g_get_monotonic_time() < p128_attached_refresh_deadline &&
                    view.flags == 0 && view.inner_len == 0 &&
                    view.acknowledgement == g_r67_attached_refresh_sequence_after) {
                    p128_attached_refresh_deadline = 0;
                    printf("P128_ATTACHED_REFRESH_ACK=STRUCTURAL\\n");
                    p12_consume_post_ack(frame_len);
                    continue;
                }
                if ((view.flags == R35_CTP_FLAG_DATA || view.flags == R37_CTP_FLAG_FIN) &&
                    view.inner_len >= 2u && r35_read_be16(view.inner_body) == R37_OP_RELEASE) {
                    if (p128_attached_release_ambiguous) {
                        /* No release attribution is safe for this reused pair. */
                        p12_consume_post_ack(frame_len);
                        continue;
                    }
                    p128_attached_release = TRUE;
                    p128_attached_terminal();
                }
            }
        }
        if (preview_receive(request_id, body, body_len)) {""",
    )


    # Route established call messages before legacy capability handling.
    # Initial INVITE and peer capability adoption remain R54-owned.
    start = source.index("        if (request_id == v4_ctpp_channel_id && p128_attached_generation) {")
    end = source.index("        if (preview_receive(request_id, body, body_len)) {", start)
    source = source[:start] + source[end:]
    source = replace(source,
        """        if (preview_receive(request_id, body, body_len)) {
            p12_consume_post_ack(frame_len);
            continue;
        }""",
        """        gboolean release_candidate = p137_release_candidate(request_id, body, body_len);
        gboolean preview_consumed = p139_audio_control(request_id, body, body_len) ||
            preview_receive(request_id, body, body_len);
        if (release_candidate && preview_consumed)
            p137_release_diag.reject = "PREVIEW";
        gboolean consumed = preview_consumed ||
            p134_receive_call(request_id, body, body_len, release_candidate);
        if (release_candidate && p137_release_diag.rx == 1 && !p137_release_diag.accepted)
            p137_summary("CANDIDATE");
        if (consumed) {
            p12_consume_post_ack(frame_len);
            continue;
        }""")
    # The unified handler owns RELEASE and capability clear, including
    # rejected messages; the legacy R37 handler must never see them.
    start = source.index("            /* R37_WIRING_PROTOCOL_STOP_BEGIN */")
    marker = "            /* R37_WIRING_PROTOCOL_STOP_END */"
    end = source.index(marker, start) + len(marker)
    source = source[:start] + source[end:]

    # R68 remains digest-pinned. Change only the final P128 runtime's R67
    # maintenance transaction: empty DATA consumes no TX sequence.
    start = source.index("/* R67_ATTACHED_MEDIA_REFRESH_BEGIN */")
    end = source.index("/* R67_ATTACHED_MEDIA_REFRESH_END */", start)
    refresh = source[start:end]
    refresh = replace(refresh, "R67_ATTACHED_REFRESH_CADENCE_SECONDS 15u",
        "R67_ATTACHED_REFRESH_CADENCE_SECONDS 20u")
    refresh = replace(refresh,
        """    R35MediaRequestSources src;
    unsigned char body[R35_MEDIAREQ26_BODY_LEN];
    unsigned char packet[R35_CALL_BOUND_PACKET_LEN];
    gboolean queued;""",
        """    unsigned char packet[80];
    unsigned length;
    gboolean queued;""")
    a = refresh.index("    memset(&src, 0, sizeof(src));")
    b = refresh.index("        g_r67_attached_refresh_fail_closed = 1u;", a)
    refresh = refresh[:a] + """    if (!r45_build_packet(packet, &length, R35_CTP_FLAG_DATA,
            g_r35_session.call_ctp_connection, g_r35_session.call_sequence,
            g_r35_session.call_ack, NULL, 0,
            g_r35_session.source_logical, g_r35_session.dest_logical)) {
""" + refresh[b:]
    refresh = replace(refresh, "(g_r67_attached_refresh_sequence_before + 1u) & 0xffu",
        "g_r67_attached_refresh_sequence_before")
    refresh = replace(refresh, "        R35_CALL_BOUND_PACKET_LEN,\n        P12_TX_R67_ATTACHED_REFRESH);",
        "        length,\n        P12_TX_R67_ATTACHED_REFRESH);")
    refresh = replace(refresh, "    if (!r67_attached_refresh_preconditions_ok()) {",
        """    if (p139_answer_waiting())
        return r67_schedule_next_attached_refresh("answer-pending");
    if (!r67_attached_refresh_preconditions_ok()) {""")
    refresh = replace(refresh, "    memset(body, 0, sizeof(body));\n", "")
    refresh = replace(refresh, '    printf("R67_ATTACHED_REFRESH_OPCODE=0x0011\\n");\n', "")
    refresh = replace(refresh, "R67_ATTACHED_REFRESH_FRAME=MEDIAREQ26_OPEN",
        "R67_ATTACHED_REFRESH_FRAME=EMPTY_DATA")
    source = source[:start] + refresh + source[end:]
    source = replace(source, "#include <fcntl.h>",
        "#include <fcntl.h>\n#include <sys/file.h>\n#include <dirent.h>\n#include <poll.h>")
    source = replace(source, "main(void)\n{\n",
        """main(void)
{
    if (!p135_startup_guard()) {
        fprintf(stderr, "P135_TRANSPORT_GUARD=BLOCKED\\n");
        return 2;
    }
""")
    source = replace(source, "                v4_listener_ready =\n                    TRUE;",
        "                p135_on_listener_ready();\n                v4_listener_ready =\n                    TRUE;")
    source = replace(source,
        "static gboolean\nabsolute_timeout_cb(gpointer data)",
        "static void p136_rotation_wait(void);\n\nstatic gboolean\nabsolute_timeout_cb(gpointer data)")
    rotation = source.index("    if (v4_listener_ready) {", source.index("\nabsolute_timeout_cb("))
    end = source.index("\n    }", rotation) + len("\n    }")
    source = source[:rotation] + """    if (v4_listener_ready) {
        p136_rotation_wait();
        return G_SOURCE_REMOVE;
    }""" + source[end:]
    source = replace(source, "    p116_emit_native_exit_summary(failed);",
        "    preview_process_exit();\n    p116_emit_native_exit_summary(failed);")

    # P470 cooperative local retirement has a stricter no-wire boundary
    # than the existing graceful close. Already-dispatched GLib callbacks
    # must not pump the old socket after the native event-loop decision.
    source = replace(source,
        "static gboolean pseudotcp_graceful_stop_started = FALSE;",
        "static gboolean pseudotcp_graceful_stop_started = FALSE;\n"
        "static gboolean p470_retirement_started = FALSE;")
    for callback, result in (
        ("recv_cb", "return;"),
        ("pseudotcp_opened_cb", "return;"),
        ("pseudotcp_readable_cb", "return;"),
        ("pseudotcp_writable_cb", "return;"),
        ("pseudotcp_closed_cb", "return;"),
        ("pseudotcp_write_packet_cb", "return WR_FAIL;"),
        ("pseudotcp_clock_cb", "return G_SOURCE_REMOVE;"),
        ("p12_flush_tx", "return FALSE;"),
    ):
        # Select the actual function definition, never its forward declaration.
        start = source.index("\n" + callback + "(void)\n{\n") if callback == "p12_flush_tx" else source.index("\n" + callback + "(")
        brace = source.index("{\n", start) + len("{\n")
        source = source[:brace] + "    if (p470_retirement_started)\n        " + result + "\n" + source[brace:]
    return source


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    options = parser.parse_args()
    options.output.write_text(transform(options.source.read_text(encoding="utf-8")), encoding="utf-8")
