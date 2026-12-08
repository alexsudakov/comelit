/* Included in the R68 listener translation unit by the P128 transform. */
static const char *p128_marker;
static guint16 p128_next_channel;
static guint8 p128_ctp_pairs[0x8000];

static gboolean
p128_note_ctp_pair(guint16 connection)
{
    guint16 pair = connection & 0x7fffu;
    gboolean reused = p128_ctp_pairs[pair];
    p128_ctp_pairs[pair] = TRUE;
    return reused;
}

/* One CTPP/PseudoTCP registration per invocation. A SYN's sequence and
 * address roles qualify the direction-specific connection within it. Keep
 * earlier keys so an interleaved or delayed retransmit cannot replace a call. */
static gboolean
p128_ignore_invite(const guint8 *body, guint len)
{
    static GHashTable *seen;
    R35CtpEnvelopeView view;
    if (!r35_parse_ctp_envelope(body, len, &view) ||
        view.flags != 0xc0u || view.inner_len != 40u ||
        r35_read_be16(view.inner_body) != 1u ||
        (view.connection & 0x7fffu) == 0x7fffu ||
        (view.connection ^ 0x8000u) == 0 ||
        (view.connection ^ 0x8000u) == v4_ctpp_channel_id)
        return TRUE;

    guint8 key[23];
    memcpy(key, body + 2, 3); /* connection and initial sequence */
    memcpy(key + 3, view.source_raw, 10);
    memcpy(key + 13, view.dest_raw, 10);
    GBytes *transaction = g_bytes_new(key, sizeof(key));
    if (!seen)
        seen = g_hash_table_new_full(g_bytes_hash, g_bytes_equal,
            (GDestroyNotify)g_bytes_unref, NULL);
    if (g_hash_table_contains(seen, transaction)) {
        g_bytes_unref(transaction);
        printf("V4_RING_RETRANSMIT_SUPPRESSED=true\n");
        return TRUE;
    }
    g_hash_table_add(seen, transaction);
    p128_call_ambiguous = p128_note_ctp_pair(view.connection);
    return FALSE;
}

/* The file is shared across entries and listener restarts. Only the listener
 * that created it can clear it. An I/O error leaves admission closed. */
static gboolean
p128_reserve(void)
{
    if (!p128_marker || p128_reserved)
        return FALSE;
    gchar *directory = g_path_get_dirname(p128_marker);
    int dir = open(directory, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    g_free(directory);
    if (dir < 0)
        return FALSE;
    int fd = open(p128_marker, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    gboolean durable = fd >= 0 && fsync(fd) == 0 && fsync(dir) == 0;
    if (fd >= 0)
        close(fd);
    close(dir);
    p128_reserved = durable;
    return durable;
}

static gboolean
p128_release_reservation(void)
{
    if (!p128_reserved || unlink(p128_marker) != 0)
        return FALSE;
    /* If unlink is rolled back by a crash, the marker conservatively remains. */
    p128_reserved = FALSE;
    return TRUE;
}

static guint16
p128_allocate_channel(void)
{
    while (p128_next_channel < 0x7ffeu) {
        guint16 minimum = p128_next_channel + 1;
        p128_next_channel = v4_allocate_channel_id(minimum);
        if (p128_next_channel < minimum || p128_next_channel > 0x7ffeu) {
            p128_next_channel = 0x7ffeu;
            return 0;
        }
        if (!p128_ctp_pairs[p128_next_channel])
            return p128_next_channel;
    }
    return 0;
}

static void
p128_attached_terminal(void)
{
    if (p128_attached_generation && p128_attached_release &&
        p128_attached_close && p128_release_reservation()) {
        printf("P128_ATTACHED_TERMINAL=%u\n", p128_attached_generation);
        fflush(stdout);
        p128_attached_generation = 0;
    }
}

/* Only the preview transaction is stored here. R54 keeps its own signaling
 * context and can adopt an INVITE while these media writes are pending. */
typedef enum {
    PREVIEW_IDLE, PREVIEW_INVITE, PREVIEW_PEER_CAPS, PREVIEW_PEER_ACK,
    PREVIEW_RTPC_OPEN, PREVIEW_RTPC_REPLY, PREVIEW_MEDIA_OPEN, PREVIEW_ACTIVE,
    PREVIEW_RELEASE, PREVIEW_STOP, PREVIEW_RTPC_CLOSE, PREVIEW_TERMINAL,
    PREVIEW_UNCERTAIN
} PreviewStage;

static struct {
    PreviewStage stage;
    guint64 generation;
    guint16 connection;
    guint16 channel;
    guint8 sequence;
    guint8 ack;
    gboolean stop_requested;
    gboolean released;
    gboolean release_sent;
    guint8 release_ack;
    gboolean release_bad_envelope;
    gboolean release_other_transaction;
    gboolean release_unexpected_ack;
    gboolean release_other_response;
    gboolean peer_release_pending;
    guint control_ack_seen;
    guint control_ack_rejected;
    guint control_ack_queued;
    guint control_ack_flushed;
    guint pre_release_control_reject_mask;
    guint release_control_reject_mask;
    gboolean control_ack_valid;
    guint8 control_ack_sequence;
    gboolean media_sent;
    gboolean opened;
    gboolean close_confirmed;
    gboolean refreshing;
    gboolean refresh_pending;
    gboolean refresh_pending_at_stop;
    guint refresh_sent_count;
    guint refresh_ack_count;
    guint8 refresh_ack;
    gint64 refresh_deadline;
    gint64 deadline;
    gint64 hard_deadline;
    gint64 refresh_at;
} preview;

static const guint8 preview_local[10] = V4_FULL_ADDRESS;
static const guint8 preview_peer[10] = V4_ENTRANCE;
static guint64 preview_last_generation;

static void
preview_report(const char *state, guint64 generation)
{
    printf("P128_PREVIEW=%llu %s\n", (unsigned long long)generation, state);
    fflush(stdout);
}

static void
preview_set_stage(PreviewStage stage)
{
    preview.stage = stage;
    preview.deadline = g_get_monotonic_time() +
        (gint64)P12_STEP_TIMEOUT_SECONDS * G_USEC_PER_SEC;
}

static void
preview_report_refresh(void)
{
    printf("P131_PREVIEW_REFRESH=%llu %u %u %u\n",
        (unsigned long long)preview.generation, preview.refresh_sent_count,
        preview.refresh_ack_count, (unsigned)preview.refresh_pending_at_stop);
}

static void
preview_uncertain(void)
{
    if (preview.stage == PREVIEW_UNCERTAIN)
        return;
    r42_listener_rtp_arm(FALSE);
    p128_preview_rtp = FALSE;
    if (preview.stage == PREVIEW_RELEASE && preview.release_sent && !preview.released) {
        printf("P130_PREVIEW_RELEASE_DIAG=%llu %u %u %u %u\n",
            (unsigned long long)preview.generation,
            preview.control_ack_seen, preview.control_ack_rejected,
            preview.control_ack_queued, preview.control_ack_flushed);
        printf("P131_PREVIEW_CONTROL_REJECT=%llu %u %u\n",
            (unsigned long long)preview.generation,
            preview.pre_release_control_reject_mask, preview.release_control_reject_mask);
        printf("P128_PREVIEW_RELEASE_TIMEOUT=%llu %d%d%d%d\n",
            (unsigned long long)preview.generation,
            !!preview.release_bad_envelope, !!preview.release_other_transaction,
            !!preview.release_unexpected_ack, !!preview.release_other_response);
    }
    preview_report_refresh();
    preview.stage = PREVIEW_UNCERTAIN;
    preview_report("uncertain", preview.generation);
}

static gboolean
preview_queue(guint16 channel, const guint8 *body, guint len)
{
    if (!p12_queue_vip_frame(channel, body, len, P12_TX_PREVIEW) ||
        !p12_flush_tx()) {
        preview_uncertain();
        return FALSE;
    }
    return TRUE;
}

static void
preview_header(guint8 *body, guint8 flags, guint16 length)
{
    body[0] = flags;
    body[1] = R35_CTP_VERSION;
    r35_write_be16(body + 2, preview.connection);
    body[4] = preview.sequence;
    body[5] = preview.ack;
    r35_write_be16(body + 6, length);
}

static void
preview_invite(void)
{
    /* Outbound INVITE from the self-activation profile, with a connection
     * allocated for this transport and the existing registered addresses. */
    guint8 body[72] = {0};
    preview_header(body, 0xc0, 40);
    body[9] = 1;
    memcpy(body + 10, preview_local, 10);
    memcpy(body + 20, preview_peer, 10);
    memcpy(body + 30, "\x01\x20\x05\x80\x31\x18", 6);
    memcpy(body + 36, preview_local, 10);
    body[46] = 0x49;
    body[47] = 0x49;
    memset(body + 48, 0xff, 4);
    memcpy(body + 52, preview_local, 10);
    memcpy(body + 62, preview_peer, 10);
    (void)preview_queue(v4_ctpp_channel_id, body, sizeof(body));
}

static void
preview_capabilities(void)
{
    guint8 body[R45_CAPABILITIES_BODY_LEN], packet[R45_PACKET_MAX_LEN];
    unsigned length;
    R45RuntimeFields runtime = r53_runtime_fields();
    if (!r45_serialize_capabilities(body, &runtime) ||
        !r45_build_packet(packet, &length, R35_CTP_FLAG_DATA, preview.connection,
            preview.sequence, preview.ack, body, sizeof(body), preview_local, preview_peer)) {
        preview_uncertain();
        return;
    }
    (void)preview_queue(v4_ctpp_channel_id, packet, length);
}

static void
preview_send_release(void)
{
    /* Official-app capture a77103a1: CTP RELEASE, reason 0. The inner
     * opcode is 0x000e; it is distinct from the CTP inner-length field. */
    const guint8 body[3] = {0, R37_OP_RELEASE, 0};
    guint8 packet[R45_PACKET_MAX_LEN];
    unsigned length;
    if (!r45_build_packet(packet, &length, R35_CTP_FLAG_DATA,
            preview.connection, preview.sequence, preview.ack,
            body, sizeof(body), preview_local, preview_peer)) {
        preview_uncertain();
        return;
    }
    (void)preview_queue(v4_ctpp_channel_id, packet, length);
}

static void
preview_media(gboolean stop)
{
    guint8 body[R35_MEDIAREQ26_BODY_LEN], packet[R35_CALL_BOUND_PACKET_LEN];
    R35MediaRequestSources profile = r42_media_profile(preview.channel);
    gboolean valid = stop
        ? r35_serialize_mediareq26_stop(body, R35_FORM_TUNNEL, preview.channel)
        : r35_serialize_mediareq26_open(body, &profile);
    if (!valid || !r35_build_call_bound_packet(packet,
            preview.connection, preview.sequence, preview.ack,
            body, preview_local, preview_peer)) {
        preview_uncertain();
        return;
    }
    (void)preview_queue(v4_ctpp_channel_id, packet, sizeof(packet));
}

static void
preview_stop(void)
{
    if (preview.stage == PREVIEW_IDLE || preview.stage == PREVIEW_UNCERTAIN ||
        preview.stop_requested)
        return;
    preview.stop_requested = TRUE;
    preview.refresh_pending_at_stop = preview.refresh_pending;
    preview.refresh_pending = FALSE;
    preview.deadline = g_get_monotonic_time() +
        (gint64)P12_STEP_TIMEOUT_SECONDS * G_USEC_PER_SEC;
    r42_listener_rtp_arm(FALSE);
    p128_preview_rtp = FALSE;
    preview_report("stopping", preview.generation);
}

static void
preview_tx_completed(void)
{
    if (preview.stage == PREVIEW_UNCERTAIN)
        return;

    switch (preview.stage) {
    case PREVIEW_PEER_ACK:
        preview_set_stage(PREVIEW_RTPC_OPEN);
        return;
    case PREVIEW_RTPC_OPEN:
        preview_set_stage(PREVIEW_RTPC_REPLY);
        return;
    case PREVIEW_MEDIA_OPEN:
        preview.media_sent = TRUE;
        preview.stage = PREVIEW_ACTIVE;
        if (preview.refreshing)
            preview.refresh_sent_count++;
        if (preview.refreshing && !preview.stop_requested) {
            preview.refresh_ack = preview.sequence + 1u;
            preview.refresh_pending = TRUE;
            preview.refresh_deadline = g_get_monotonic_time() +
                P12_STEP_TIMEOUT_SECONDS * (gint64)G_USEC_PER_SEC;
        }
        preview.refreshing = FALSE;
        if (!preview.stop_requested && !preview.opened) {
            preview.opened = TRUE;
            p128_preview_rtp = TRUE;
            r42_listener_rtp_arm(TRUE);
            preview_report("active", preview.generation);
        }
        break;
    case PREVIEW_RELEASE:
        preview.release_sent = TRUE;
        preview.release_ack = preview.sequence + 1u;
        break;
    case PREVIEW_STOP:
        preview_set_stage(PREVIEW_RTPC_CLOSE);
        break;
    case PREVIEW_RTPC_CLOSE:
        preview_set_stage(PREVIEW_TERMINAL);
        return;
    default:
        break;
    }
    ++preview.sequence;
    preview.refresh_at = g_get_monotonic_time() +
        (gint64)R67_ATTACHED_REFRESH_CADENCE_SECONDS * G_USEC_PER_SEC;
}

static void
preview_try_terminal(void)
{
    if (preview.stage == PREVIEW_IDLE || preview.stage == PREVIEW_UNCERTAIN ||
        preview.peer_release_pending || !preview.released ||
        (preview.channel && !preview.close_confirmed))
        return;
    if (!p128_release_reservation()) {
        preview_uncertain();
        return;
    }
    preview.stage = PREVIEW_IDLE;
    preview_report_refresh();
    preview_report("released", preview.generation);
}

static gboolean
preview_receive(guint32 request_id, const guint8 *body, guint len)
{
    guint16 word;
    if (preview.stage == PREVIEW_IDLE)
        return FALSE;
    if (request_id == 0 && preview.channel) {
        if (preview.stage == PREVIEW_RTPC_REPLY &&
            p12_parse_control_response(body, len, 2, preview.channel, FALSE, NULL, &word)) {
            if (word != 0)
                preview_uncertain();
            else
                preview_set_stage(PREVIEW_MEDIA_OPEN);
            return TRUE;
        }
        if (preview.stage == PREVIEW_TERMINAL &&
            p12_parse_control_response(body, len, 4, preview.channel, FALSE, NULL, &word)) {
            if (word != 0)
                preview_uncertain();
            else {
                preview.close_confirmed = TRUE;
                preview_try_terminal();
            }
            return TRUE;
        }
    }

    if (request_id != v4_ctpp_channel_id)
        return FALSE;
    gboolean awaiting_release = preview.stage == PREVIEW_RELEASE &&
        preview.release_sent && !preview.released;
    R35CtpEnvelopeView view;
    if (!r35_parse_ctp_envelope(body, len, &view)) {
        if (awaiting_release)
            preview.release_bad_envelope = TRUE;
        return FALSE;
    }
    if ((view.flags & R35_CTP_FLAG_SYN_MASK) ||
        view.connection != (preview.connection ^ 0x8000u) ||
        memcmp(view.source_raw, preview_peer, sizeof(preview_peer)) != 0 ||
        memcmp(view.dest_raw, preview_local, sizeof(preview_local)) != 0) {
        if (awaiting_release)
            preview.release_other_transaction = TRUE;
        return FALSE;
    }
    if (awaiting_release) {
        if (view.flags == 0 && view.inner_len == 0) {
            if (view.acknowledgement != preview.release_ack)
                preview.release_unexpected_ack = TRUE;
        } else {
            preview.release_other_response = TRUE;
        }
    }

    gboolean peer_release =
        (view.flags == R35_CTP_FLAG_DATA && view.inner_len == 14u &&
         r35_read_be16(view.inner_body) == 0x0070u && view.inner_body[12] == 1u) ||
        ((view.flags == R35_CTP_FLAG_DATA || view.flags == R37_CTP_FLAG_FIN) &&
         view.inner_len >= 2u && r35_read_be16(view.inner_body) == R37_OP_RELEASE);
    if (preview.stage == PREVIEW_UNCERTAIN) {
        /* Discard old-preview frames. On a reused pair, only RELEASE is
         * ambiguous here, so leave the new call's signaling to R54. */
        return g_r35_session.call_ctp_connection != preview.connection || peer_release;
    }
    if ((preview.stage == PREVIEW_ACTIVE || preview.stage == PREVIEW_RELEASE) &&
        view.flags == R35_CTP_FLAG_DATA && view.inner_len == 2u &&
        r35_read_be16(view.inner_body) == 0x000cu) {
        preview.control_ack_seen++;
        gboolean expected = view.sequence == preview.ack;
        gboolean duplicate = preview.control_ack_valid &&
            view.sequence == preview.control_ack_sequence &&
            preview.ack == (guint8)(view.sequence + 1u);
        if ((expected || duplicate) && view.acknowledgement == preview.sequence) {
            /* An identical retransmission is already covered by this queued ACK. */
            if (duplicate && p12_tx_pending &&
                p12_tx_kind == P12_TX_PREVIEW_CONTROL_ACK)
                return TRUE;
            guint8 packet[R45_PACKET_MAX_LEN];
            unsigned length;
            if (expected) {
                preview.ack = (guint8)(view.sequence + 1u);
                preview.control_ack_valid = TRUE;
                preview.control_ack_sequence = view.sequence;
            }
            if (!r45_build_packet(packet, &length, 0, preview.connection,
                    preview.sequence, preview.ack, NULL, 0, preview_local, preview_peer) ||
                !p12_queue_vip_frame(v4_ctpp_channel_id, packet, length,
                    P12_TX_PREVIEW_CONTROL_ACK)) {
                preview_uncertain();
                return TRUE;
            }
            preview.control_ack_queued++;
            if (!p12_flush_tx())
                preview_uncertain();
        } else {
            preview.control_ack_rejected++;
            /* Categories only: no wire sequence numbers or peer data. */
            guint reasons = (expected || duplicate) ? 0u : 1u;
            if (view.acknowledgement != preview.sequence) {
                reasons |= view.acknowledgement == (guint8)(preview.sequence - 1u)
                    ? 2u : 4u;
            }
            if (awaiting_release)
                preview.release_control_reject_mask |= reasons;
            else
                preview.pre_release_control_reject_mask |= reasons;
        }
        return TRUE;
    }
    if (peer_release) {
        preview.ack = view.sequence + 1u;
        preview.released = TRUE;
        preview.peer_release_pending = TRUE;
        preview_stop();
        return TRUE;
    }

    if (view.flags == 0 && view.inner_len == 0) {
        if (preview.stage == PREVIEW_INVITE && !preview.stop_requested &&
            !p12_tx_pending && view.acknowledgement == preview.sequence) {
            preview_set_stage(PREVIEW_PEER_CAPS);
            preview_capabilities();
        } else if (preview.release_sent && view.acknowledgement == preview.release_ack) {
            preview.released = TRUE;
            preview_try_terminal();
        } else if (preview.refresh_pending && !preview.stop_requested &&
                   g_get_monotonic_time() < preview.refresh_deadline &&
                   view.acknowledgement == preview.refresh_ack) {
            preview.refresh_pending = FALSE;
            preview.refresh_ack_count++;
            printf("P128_PREVIEW_REFRESH_ACK=STRUCTURAL\n");
        }
        return TRUE;
    }

    unsigned capability;
    if (preview.stage == PREVIEW_PEER_CAPS && !preview.stop_requested &&
        !p12_tx_pending && view.flags == R35_CTP_FLAG_DATA &&
        view.acknowledgement == preview.sequence &&
        r53_peer_capability_word(&view, &capability) &&
        (capability & R36_CAP_VIDEO_REQUEST_BIT)) {
        preview.ack = view.sequence + 1u;
        preview_set_stage(PREVIEW_PEER_ACK);
    }
    return TRUE;
}

static void
preview_drive(void)
{
    if (preview.stage == PREVIEW_IDLE || preview.stage == PREVIEW_UNCERTAIN)
        return;
    gint64 now = g_get_monotonic_time();
    if (now >= preview.hard_deadline)
        preview_stop();
    if (!preview.stop_requested && preview.refresh_pending &&
        now >= preview.refresh_deadline) {
        printf("P128_PREVIEW_REFRESH_ACK=ABSENT\n");
        preview_stop();
    }
    /* At TERMINAL all required local writes have flushed. Exact ACK/CLOSE
     * evidence can still arrive after the owner's local wait times out. */
    if (preview.stage != PREVIEW_TERMINAL &&
        (preview.stage != PREVIEW_ACTIVE || preview.stop_requested) &&
        now >= preview.deadline) {
        preview_uncertain();
        return;
    }
    if (p12_tx_pending || !pseudotcp_open || pseudotcp_graceful_stop_started ||
        p12_stage != P12_STAGE_V4_LISTEN_RING)
        return;

    if (preview.peer_release_pending) {
        guint8 packet[R45_PACKET_MAX_LEN];
        unsigned length;
        if (!r45_build_packet(packet, &length, 0, preview.connection,
                preview.sequence, preview.ack, NULL, 0, preview_local, preview_peer) ||
            !p12_queue_vip_frame(v4_ctpp_channel_id, packet, length, P12_TX_PREVIEW_RELEASE_ACK) ||
            !p12_flush_tx())
            preview_uncertain();
        return;
    }

    if (preview.stop_requested && preview.stage != PREVIEW_RTPC_CLOSE &&
        preview.stage != PREVIEW_TERMINAL && preview.stage != PREVIEW_RTPC_REPLY) {
        /* The app waits for the exact RELEASE acknowledgement before the
         * next CTP write. Pipelining STOP lets a cumulative ACK skip the
         * RELEASE value that qualifies our terminal proof. */
        if (!preview.released) {
            if (!preview.release_sent) {
                preview_set_stage(PREVIEW_RELEASE);
                preview_send_release();
            }
            return;
        } else if (preview.media_sent) {
            preview_set_stage(PREVIEW_STOP);
            preview_media(TRUE);
        } else if (preview.channel) {
            preview_set_stage(PREVIEW_RTPC_CLOSE);
        } else {
            preview_set_stage(PREVIEW_TERMINAL);
            preview_try_terminal();
        }
        if (preview.stage != PREVIEW_RTPC_CLOSE)
            return;
    }

    switch (preview.stage) {
    case PREVIEW_PEER_ACK: {
        guint8 packet[R45_PACKET_MAX_LEN];
        unsigned length;
        if (!r45_build_packet(packet, &length, 0, preview.connection,
                preview.sequence, preview.ack, NULL, 0, preview_local, preview_peer))
            preview_uncertain();
        else
            (void)preview_queue(v4_ctpp_channel_id, packet, length);
        break;
    }
    case PREVIEW_RTPC_OPEN: {
        guint8 body[15] = {0xcd, 0xab, 1, 0, 7, 0, 0, 0, 'R', 'T', 'P', 'C'};
        preview.channel = p128_allocate_channel();
        if (!preview.channel) {
            preview_uncertain();
            break;
        }
        write_le16(body + 12, preview.channel);
        body[14] = 1;
        (void)preview_queue(0, body, sizeof(body));
        break;
    }
    case PREVIEW_MEDIA_OPEN:
        preview_media(FALSE);
        break;
    case PREVIEW_ACTIVE:
        if (!preview.refresh_pending && now >= preview.refresh_at) {
            preview.refreshing = TRUE;
            preview_set_stage(PREVIEW_MEDIA_OPEN);
            preview_media(FALSE);
        }
        break;
    case PREVIEW_RTPC_CLOSE:
        if (!p12_queue_close_channel(preview.channel, P12_TX_PREVIEW))
            preview_uncertain();
        break;
    default:
        break;
    }
}

static void
preview_open(guint64 generation)
{
    if (generation <= preview_last_generation)
        return;
    preview_last_generation = generation;
    if (preview.stage != PREVIEW_IDLE || !v4_listener_ready || !v4_registered ||
        !pseudotcp_open || pseudotcp_graceful_stop_started ||
        p12_stage != P12_STAGE_V4_LISTEN_RING || p12_tx_pending ||
        v4_door_stage != V4_DOOR_IDLE || v4_door_signal_pending ||
        r35_call_ready(&g_r35_session) || !p128_reserve()) {
        preview_report("rejected", generation);
        return;
    }

    memset(&preview, 0, sizeof(preview));
    preview.generation = generation;
    preview.connection = p128_allocate_channel();
    if (!preview.connection) {
        preview_uncertain();
        return;
    }
    (void)p128_note_ctp_pair(preview.connection);
    preview.hard_deadline = g_get_monotonic_time() + 600 * (gint64)G_USEC_PER_SEC;
    preview_set_stage(PREVIEW_INVITE);
    preview_invite();
}

static void
p128_attached_stop(guint64 generation)
{
    if (!p128_attached_generation || generation != p128_attached_generation ||
        generation != g_r35_session.call_generation || p128_attached_stopping)
        return;
    p128_attached_stopping = TRUE;
    p128_attached_sequence = g_r35_session.call_sequence;
    p128_attached_ack = g_r35_session.call_ack;
    /* These writers commit their sequence on flush. STOP follows them even
     * when a new CALL_INIT replaces the current signaling context. */
    if (p12_tx_pending && p12_tx_kind == P12_TX_R67_ATTACHED_REFRESH)
        p128_attached_sequence = g_r67_attached_refresh_sequence_after;
    if (p12_tx_pending && p12_tx_kind == P12_TX_CALL_TIME_DOOR &&
        g_r66_call_time_door_generation == generation)
        p128_attached_sequence = g_r66_call_time_door_sequence_after;
    r42_listener_rtp_arm(FALSE);
    g_r35_session.rtp_armed = 0;
    p128_attached_refresh_deadline = 0;
    r67_cancel_attached_refresh("attached-media-stop");
    printf("P128_ATTACHED_STOPPING=%u\n", p128_attached_generation);
    fflush(stdout);
}

static void
p128_drive_attached_stop(void)
{
    if (!p128_attached_generation || !p128_attached_stopping ||
        p12_tx_pending || !pseudotcp_open || pseudotcp_graceful_stop_started ||
        (r42_media_stage != R42_MEDIA_ACTIVE &&
         r42_media_stage != R42_MEDIAREQ_OPEN_TX))
        return;

    guint8 body[R35_MEDIAREQ26_BODY_LEN], packet[R35_CALL_BOUND_PACKET_LEN];
    r42_media_stage = R42_MEDIAREQ_STOP_TX;
    if (!r35_serialize_mediareq26_stop(body, R35_FORM_TUNNEL, p128_attached_channel) ||
        !r35_build_call_bound_packet(packet, p128_attached_connection,
            p128_attached_sequence, p128_attached_ack, body,
            p128_attached_source, p128_attached_dest) ||
        !p12_queue_vip_frame(v4_ctpp_channel_id, packet, sizeof(packet),
            P12_TX_R35_MEDIA_STOP)) {
        r42_media_stage = R42_MEDIA_FAILED;
        return;
    }
    if (g_r35_session.call_generation == p128_attached_generation) {
        g_r35_session.call_sequence = (guint8)(p128_attached_sequence + 1u);
        g_r35_session.stop_sent = 1;
        g_r35_session.stop_count = 1;
        (void)r35_dispose_media_rx_channel(&g_r35_session, p128_attached_channel);
    }
    (void)p12_flush_tx();
}

static void
p128_command(const char *line)
{
    const char *separator = strchr(line, ' ');
    if (!separator || separator[1] < '1' || separator[1] > '9')
        return;
    char *end;
    errno = 0;
    guint64 generation = strtoull(separator + 1, &end, 10);
    if (errno || *end)
        return;
    gsize length = separator - line;
    if (length == 4 && memcmp(line, "open", 4) == 0)
        preview_open(generation);
    else if (length == 4 && memcmp(line, "stop", 4) == 0 &&
             generation == preview.generation)
        preview_stop();
    else if (length == 13 && memcmp(line, "attached-stop", 13) == 0)
        p128_attached_stop(generation);
}

/* Read the process's own command pipe on the existing listener tick. Each
 * record is short. No mailbox, PID reuse or additional GLib timer is involved. */
static void
p128_read_commands(void)
{
    static char line[64];
    static guint length;
    if (!p128_control_open)
        return;
    char bytes[128];
    ssize_t count = read(STDIN_FILENO, bytes, sizeof(bytes));
    if (count < 0 && (errno == EAGAIN || errno == EINTR))
        return;
    if (count <= 0) {
        p128_control_open = FALSE;
        preview_stop();
        p128_attached_stop(p128_attached_generation);
        return;
    }
    for (ssize_t i = 0; i < count; ++i) {
        if (bytes[i] == '\n') {
            if (length < sizeof(line)) {
                line[length] = 0;
                p128_command(line);
            }
            length = 0;
        } else if (length < sizeof(line)) {
            if (bytes[i] == 0)
                length = sizeof(line);
            else
                line[length++] = bytes[i];
        }
    }
}

static void
p128_control_init(void)
{
    const char *path = getenv("COMELIT_MEDIA_RESERVATION");
    if (path && *path &&
        fcntl(STDIN_FILENO, F_SETFL, O_NONBLOCK) == 0) {
        p128_marker = path;
        p128_control_open = TRUE;
        printf("P128_CONTROL_READY=true\n");
        fflush(stdout);
    }
}

static void
p128_tick(void)
{
    p128_read_commands();
    gint64 now = g_get_monotonic_time();
    gboolean refresh_unconfirmed =
        p128_attached_refresh_deadline && now >= p128_attached_refresh_deadline;
    if (refresh_unconfirmed)
        printf("P128_ATTACHED_REFRESH_ACK=ABSENT\n");
    if (p128_attached_generation &&
        (now >= p128_attached_deadline ||
         (r42_media_stage == R42_MEDIA_ACTIVE && g_r67_attached_refresh_fail_closed) ||
         refresh_unconfirmed))
        p128_attached_stop(p128_attached_generation);
    if (g_r54_tx_state == R54_TX_STATE_MEDIA_TRIGGER_READY && !p128_reserved)
        (void)r54_tx_drive();
    p128_drive_attached_stop();
    preview_drive();
}
