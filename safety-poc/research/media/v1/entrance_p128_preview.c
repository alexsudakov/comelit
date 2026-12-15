/* Included in the R68 listener translation unit by the P128 transform. */
static const char *p128_marker;
static guint16 p128_next_channel;
static guint8 p128_ctp_pairs[0x8000];

/* One local native transport owns the guard until process exit. The guard
 * file is never removed: replacing it would split the flock domain. */
static int p135_guard_fd = -1;
static gboolean p135_start_known, p135_start_present, p135_ready_seen;
static gboolean p135_admission_ready;
static struct stat p135_start_marker, p135_owned_marker;

static gboolean
p135_empty_marker(const struct stat *st)
{
    return S_ISREG(st->st_mode) && st->st_uid == geteuid() &&
        st->st_nlink == 1 && st->st_size == 0;
}

static gboolean
p135_same_marker(const struct stat *a, const struct stat *b)
{
    return p135_empty_marker(a) && p135_empty_marker(b) &&
        a->st_dev == b->st_dev && a->st_ino == b->st_ino &&
        a->st_ctim.tv_sec == b->st_ctim.tv_sec &&
        a->st_ctim.tv_nsec == b->st_ctim.tv_nsec &&
        a->st_mtim.tv_sec == b->st_mtim.tv_sec &&
        a->st_mtim.tv_nsec == b->st_mtim.tv_nsec;
}

/* b35 and earlier do not hold the guard. On this single-owner HA runtime,
 * reject a surviving managed helper before migrating an empty legacy marker.
 * Names are the installed executable basenames, not call identities. */
static gboolean
p135_no_other_helper(void)
{
    DIR *dir = opendir("/proc");
    if (!dir)
        return FALSE;
    char self[32];
    snprintf(self, sizeof(self), "%ld", (long)getpid());
    gboolean ok = TRUE;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry) {
            ok = errno == 0;
            break;
        }
        const char *name = entry->d_name;
        if (!*name || strspn(name, "0123456789") != strlen(name) ||
            !strcmp(name, self))
            continue;
        char path[64], buf[4096];
        if (snprintf(path, sizeof(path), "/proc/%s/stat", name) >= (int)sizeof(path)) {
            ok = FALSE;
            break;
        }
        int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd < 0) {
            if (errno == ENOENT || errno == ESRCH)
                continue;
            ok = FALSE;
            break;
        }
        ssize_t n;
        do { n = read(fd, buf, sizeof(buf) - 1); } while (n < 0 && errno == EINTR);
        int err = errno;
        close(fd);
        if (n < 0 && (err == ENOENT || err == ESRCH))
            continue;
        if (n <= 0) {
            ok = FALSE;
            break;
        }
        buf[n] = 0;
        char *left = strchr(buf, '('), *right = strrchr(buf, ')');
        if (!left || !right || right <= left || right[1] != ' ' || !right[2]) {
            ok = FALSE;
            break;
        }
        char state = right[2];
        *right = 0;
        if (state != 'Z' && state != 'X' &&
            (!strcmp(left + 1, "comelit-v4") || !strcmp(left + 1, "comelit-media"))) {
            ok = FALSE;
            break;
        }
    }
    closedir(dir);
    return ok;
}

static gboolean
p135_startup_guard(void)
{
    const char *path = getenv("COMELIT_MEDIA_RESERVATION");
    if (!path || !*path)
        return TRUE; /* Legacy listener-only diagnostics: no media admission. */
    if (p135_guard_fd >= 0)
        return FALSE;
    gchar *guard = g_strconcat(path, ".guard", NULL);
    int fd = open(guard, O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0600);
    struct stat held, named;
    gboolean ok = fd >= 0 && fstat(fd, &held) == 0 && p135_empty_marker(&held) &&
        flock(fd, LOCK_EX | LOCK_NB) == 0 && lstat(guard, &named) == 0 &&
        p135_same_marker(&held, &named) && p135_no_other_helper();
    g_free(guard);
    if (!ok) {
        if (fd >= 0)
            close(fd);
        return FALSE;
    }
    p135_guard_fd = fd;
    if (lstat(path, &p135_start_marker) == 0) {
        p135_start_known = p135_empty_marker(&p135_start_marker);
        p135_start_present = TRUE;
    } else {
        p135_start_known = errno == ENOENT;
        p135_start_present = FALSE;
    }
    printf("P135_TRANSPORT_GUARD=PASS\n");
    fflush(stdout);
    return TRUE;
}

/* Invoked in the native registration callback, before listener READY is
 * exposed or either OPEN path is eligible. No wire TX and no remote proof. */
static void
p135_on_listener_ready(void)
{
    if (p135_ready_seen)
        return;
    p135_ready_seen = TRUE;
    if (p135_guard_fd >= 0 && p128_control_open && p128_marker &&
        p135_start_known && pseudotcp_open && v4_registered &&
        !v4_listener_ready && !p128_reserved && p135_no_other_helper()) {
        struct stat now;
        if (p135_start_present) {
            p135_admission_ready = lstat(p128_marker, &now) == 0 &&
                p135_same_marker(&p135_start_marker, &now) &&
                unlink(p128_marker) == 0;
        } else {
            p135_admission_ready = lstat(p128_marker, &now) != 0 && errno == ENOENT;
        }
    }
    printf("P135_RESERVATION_RECOVERY=%s\n", !p135_admission_ready ? "BLOCKED" :
        p135_start_present ? "LOCAL_STALE_CLEARED" : "NO_STALE");
    fflush(stdout);
}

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

typedef enum {
    P137_ACK_NONE, P137_ACK_QUEUED, P137_ACK_FLUSHED, P137_ACK_SENT
} P137AckStage;

/* Reset with attached ownership. Keep only stage counts and fixed classes. */
static struct {
    guint rx, envelope, current, retired, shape, cursor, window;
    const char *opcode_class, *length_class, *flags_class;
    const char *ambiguity, *reject, *close, *cleanup;
    P137AckStage ack;
    guint terminal_reports;
    gboolean accepted, stop_reported, hard_limit;
} p137_release_diag;

static const char *const p137_ack_names[] = {"NONE", "QUEUED", "FLUSHED", "SENT"};

static void
p137_reset_release_diag(void)
{
    memset(&p137_release_diag, 0, sizeof(p137_release_diag));
}

static void
p137_count(guint *count)
{
    if (*count < G_MAXUINT)
        ++*count;
}

static void
p137_summary(const char *point)
{
    printf("P137_RELDIAG_%s=rx:%u envelope:%u current:%u retired:%u "
        "shape:%u cursor:%u window:%u accepted:%u opcode:%s len:%s flags:%s "
        "ambiguity:%s reject:%s ack:%s proof:%u close:%s cleanup:%s\n",
        point, p137_release_diag.rx, p137_release_diag.envelope,
        p137_release_diag.current, p137_release_diag.retired, p137_release_diag.shape,
        p137_release_diag.cursor, p137_release_diag.window,
        (unsigned)p137_release_diag.accepted,
        p137_release_diag.opcode_class ? p137_release_diag.opcode_class : "NONE",
        p137_release_diag.length_class ? p137_release_diag.length_class : "NONE",
        p137_release_diag.flags_class ? p137_release_diag.flags_class : "NONE",
        p137_release_diag.ambiguity ? p137_release_diag.ambiguity : "NONE",
        p137_release_diag.reject ? p137_release_diag.reject : "NONE",
        p137_ack_names[p137_release_diag.ack], (unsigned)!!p128_attached_release,
        p137_release_diag.close ? p137_release_diag.close : "UNCONFIRMED",
        p137_release_diag.cleanup ? p137_release_diag.cleanup : "NOT_CHECKED");
    fflush(stdout);
}

static void
p137_ack_stage(P137AckStage stage)
{
    if (p137_release_diag.ack < stage) {
        p137_release_diag.ack = stage;
        printf("P137_RELDIAG_ACK=%s\n", p137_ack_names[stage]);
        fflush(stdout);
    }
}

static void
p137_note_close(gboolean confirmed)
{
    p137_release_diag.close = confirmed ? "CONFIRMED" : "REJECTED";
    printf("P137_RELDIAG_CLOSE=%s\n", p137_release_diag.close);
    fflush(stdout);
}

/* One reservation per local transport. Normal terminal clears only its
 * own marker; stale startup recovery is a separate registration boundary. */
static gboolean
p128_reserve(void)
{
    if (!p128_marker || p128_reserved || !p135_admission_ready || p135_guard_fd < 0)
        return FALSE;
    gchar *directory = g_path_get_dirname(p128_marker);
    int dir = open(directory, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    g_free(directory);
    if (dir < 0)
        return FALSE;
    int fd = open(p128_marker, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    gboolean durable = fd >= 0 && fstat(fd, &p135_owned_marker) == 0 &&
        p135_empty_marker(&p135_owned_marker) && fsync(fd) == 0 && fsync(dir) == 0;
    if (fd >= 0)
        close(fd);
    close(dir);
    p128_reserved = durable;
    return durable;
}

static gboolean
p128_release_reservation_checked(const char **result)
{
    struct stat now;
    if (!p128_reserved)
        *result = "UNRESERVED";
    else if (p135_guard_fd < 0)
        *result = "NO_GUARD";
    else if (!p128_marker)
        *result = "NO_MARKER";
    else if (lstat(p128_marker, &now) != 0)
        *result = "STAT_FAILED";
    else if (!p135_same_marker(&p135_owned_marker, &now))
        *result = "MARKER_MISMATCH";
    else if (unlink(p128_marker) != 0)
        *result = "UNLINK_FAILED";
    else {
        *result = "REMOVED";
        /* If unlink is rolled back by a crash, the marker conservatively remains. */
        p128_reserved = FALSE;
        return TRUE;
    }
    return FALSE;
}

static gboolean
p128_release_reservation(void)
{
    const char *result;
    return p128_release_reservation_checked(&result);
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

/* Explicit exit and the b46 policy share one attempt per native call. */
typedef enum {
    P136_EXIT_NONE, P136_EXIT_REQUESTED, P136_EXIT_WRITING,
    P136_EXIT_SENT, P136_EXIT_ACKED, P136_EXIT_ABORTED
} P136ExitPhase;

/* Attached signaling, independent of the lifetime of the media owner.
 * The current transaction uses the R35 cursor; a superseded media owner
 * retains its own cursor and address roles until its reservation terminates.
 * Use the existing single P12 writer, including partial-write handling. */
typedef struct {
    unsigned generation;
    guint16 connection;
    guint8 source[10], dest[10], cursor;
    gboolean last_valid, release_seen;
    guint8 last_sequence, last_flags, last_body[10], release_ack;
    unsigned last_len;
    guint16 short_channel;
    unsigned pending_count;
    guint8 pending_next;
    gboolean empty_pending;
    guint8 empty_ack;
    P136ExitPhase exit_phase;
    guint8 exit_ack;
    gint64 exit_wait_deadline;
    gboolean exit_wait_reported;
} P134CallRx;

static P134CallRx p134_current, p134_old;
static unsigned p134_ack_generation;
static guint8 p134_ack_value;
static gboolean p134_ack_empty;
static unsigned p136_exit_tx_generation;

static P134CallRx *
p136_exit_rx(unsigned generation)
{
    if (!generation)
        return NULL;
    if (p134_current.generation == generation)
        return &p134_current;
    if (p134_old.generation == generation && generation == p128_attached_generation)
        return &p134_old;
    return NULL;
}

static gboolean
p136_local_release_confirmed(unsigned generation)
{
    const P134CallRx *rx = p136_exit_rx(generation);
    return rx && rx->exit_phase == P136_EXIT_ACKED;
}

static gboolean
p136_exit_wire_started(const P134CallRx *rx)
{
    return rx && (rx->exit_phase == P136_EXIT_WRITING ||
        rx->exit_phase == P136_EXIT_SENT || rx->exit_phase == P136_EXIT_ACKED);
}

static void
p128_attached_terminal(void)
{
    gboolean terminal = p128_attached_generation && p128_attached_release &&
        p128_attached_close &&
        (!p136_exit_wire_started(p136_exit_rx(p128_attached_generation)) ||
         !p134_attached_stop_queued || (p134_attached_stop_ack &&
         p128_attached_stop_flushed == p128_attached_generation)) &&
        p128_release_reservation_checked(&p137_release_diag.cleanup);
    if (p128_attached_generation) {
        /* Duplicate ACKs can revisit this check while waiting for CLOSE. */
        guint report = terminal ? 4u : p137_release_diag.cleanup ? 2u : 1u;
        if (!(p137_release_diag.terminal_reports & report)) {
            p137_release_diag.terminal_reports |= report;
            p137_summary("TERMINAL");
        }
    }
    if (terminal) {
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
    const char *terminal_cause;
    gboolean peer_caps_seen;
    gboolean local_caps_acked;
    gboolean released;
    gboolean release_sent;
    guint8 release_ack;
    gboolean release_bad_envelope;
    gboolean release_other_transaction;
    gboolean release_unexpected_ack;
    gboolean release_other_response;
    gboolean peer_release_pending;
    gboolean peer_release_seen;
    guint8 peer_release_sequence;
    guint8 peer_release_flags;
    guint16 peer_release_opcode;
    guint control_ack_seen;
    guint control_ack_rejected;
    guint control_ack_queued;
    guint control_ack_flushed;
    guint pre_release_control_reject_mask;
    guint release_control_reject_mask;
    gboolean control_ack_valid;
    guint8 control_ack_sequence;
    guint8 control_body[10];
    guint control_body_len;
    guint16 peer_short_channel;
    gboolean control_ack_pending;
    guint8 control_ack_next;
    guint8 control_ack_last;
    guint8 control_ack_in_flight;
    gboolean control_ack_is_empty;
    gboolean empty_data_ack_pending;
    guint8 empty_data_ack;
    gboolean media_sent;
    gboolean opened;
    gboolean close_sent;
    gboolean close_confirmed;
    gboolean release_wait_elapsed;
    gboolean keepalive_writing;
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
preview_report_release_wait(void)
{
    if (!preview.release_wait_elapsed && preview.stage == PREVIEW_RELEASE &&
        preview.release_sent && !preview.released) {
        preview.release_wait_elapsed = TRUE;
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
    fflush(stdout);
}

/* Emit once before revoking readiness. These fields contain no wire values
 * or identifiers other than our own process-local generation. */
static void
preview_note_terminal(const char *cause, const char *shape, const char *length,
                      const char *reason)
{
    gboolean first = preview.terminal_cause == NULL;
    if (first)
        preview.terminal_cause = cause;
    else if (strcmp(cause, "PEER_RELEASE") != 0)
        return;
    printf("%s=%llu %s %s %s %s %s %s\n",
        first ? "P136_PREVIEW_CAUSE" : "P136_PREVIEW_PEER_RELEASE",
        (unsigned long long)preview.generation, cause, shape, length, reason,
        preview.media_sent ? "OPEN_FLUSHED" : "BEFORE_OPEN",
        p128_preview_first_rtp ? "AFTER_RTP" : "BEFORE_RTP");
    fflush(stdout);
}

static void
preview_process_exit(void)
{
    if (preview.stage != PREVIEW_IDLE && preview.stage != PREVIEW_UNCERTAIN) {
        preview_note_terminal("PROCESS_EXIT", "NONE", "NONE", "NONE");
        preview_report("uncertain", preview.generation);
    }
}

static void
preview_uncertain(const char *failure)
{
    if (preview.stage == PREVIEW_UNCERTAIN)
        return;
    preview_note_terminal(failure, "NONE", "NONE", "NONE");
    printf("P136_PREVIEW_FAILURE=%llu %s\n",
        (unsigned long long)preview.generation, failure);
    r42_listener_rtp_arm(FALSE);
    p128_preview_rtp = FALSE;
    preview_report_release_wait();
    preview_report_refresh();
    preview.stage = PREVIEW_UNCERTAIN;
    preview_report("uncertain", preview.generation);
}

static void
p128_preview_write_failed(void)
{
    if (p12_tx_kind == P12_TX_PREVIEW || p12_tx_kind == P12_TX_PREVIEW_CONTROL_ACK ||
        p12_tx_kind == P12_TX_PREVIEW_RELEASE_ACK)
        preview_uncertain("WRITE_FAILURE");
}

static gboolean
preview_queue(guint16 channel, const guint8 *body, guint len)
{
    if (!p12_queue_vip_frame(channel, body, len, P12_TX_PREVIEW) ||
        !p12_flush_tx()) {
        preview_uncertain("QUEUE_WRITE");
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
        preview_uncertain("QUEUE_WRITE");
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
        preview_uncertain("QUEUE_WRITE");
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
        preview_uncertain("QUEUE_WRITE");
        return;
    }
    if (stop)
        packet[0] = R35_CTP_FLAG_DATA | R37_CTP_FLAG_FIN;
    (void)preview_queue(v4_ctpp_channel_id, packet, sizeof(packet));
}

static void
preview_stop(const char *cause)
{
    if (preview.stage == PREVIEW_IDLE || preview.stage == PREVIEW_UNCERTAIN ||
        preview.stop_requested)
        return;
    if (!preview.terminal_cause)
        preview_note_terminal(cause, "NONE", "NONE", "NONE");
    preview.stop_requested = TRUE;
    preview.refresh_pending_at_stop = preview.refresh_pending;
    preview.refresh_pending = FALSE;
    preview.deadline = g_get_monotonic_time() +
        (gint64)P12_STEP_TIMEOUT_SECONDS * G_USEC_PER_SEC;
    r42_listener_rtp_arm(FALSE);
    p128_preview_rtp = FALSE;
    preview_report("stopping", preview.generation);
}

static void preview_try_terminal(void);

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
        if (!preview.stop_requested && !preview.opened) {
            preview.opened = TRUE;
            p128_preview_rtp = TRUE;
            r42_listener_rtp_arm(TRUE);
            preview_report("active", preview.generation);
        }
        break;
    case PREVIEW_ACTIVE:
        if (preview.keepalive_writing) {
            preview.keepalive_writing = FALSE;
            preview.refresh_sent_count++;
            preview.refresh_at = g_get_monotonic_time() + 20 * (gint64)G_USEC_PER_SEC;
            if (!preview.stop_requested) {
                preview.refresh_ack = preview.sequence;
                preview.refresh_pending = TRUE;
                preview.refresh_deadline = g_get_monotonic_time() +
                    P12_STEP_TIMEOUT_SECONDS * (gint64)G_USEC_PER_SEC;
            }
        }
        return;
    case PREVIEW_RELEASE:
        preview.release_sent = TRUE;
        preview.release_ack = preview.sequence + 1u;
        break;
    case PREVIEW_STOP:
        ++preview.sequence;
        preview_set_stage(PREVIEW_TERMINAL);
        preview_try_terminal();
        return;
    case PREVIEW_RTPC_CLOSE:
        preview.close_sent = TRUE;
        preview_set_stage(PREVIEW_RELEASE);
        return;
    default:
        break;
    }
    ++preview.sequence;
    preview.refresh_at = g_get_monotonic_time() +
        20 * (gint64)G_USEC_PER_SEC;
}

static void
preview_try_terminal(void)
{
    if (preview.stage != PREVIEW_TERMINAL || p12_tx_pending ||
        preview.control_ack_pending || preview.empty_data_ack_pending ||
        preview.peer_release_pending || !preview.released ||
        (preview.channel && !preview.close_confirmed))
        return;
    if (!p128_release_reservation()) {
        preview_uncertain("RESERVATION");
        return;
    }
    preview.stage = PREVIEW_IDLE;
    preview_report_refresh();
    preview_report("released", preview.generation);
}

static void
preview_flush_control_ack(void)
{
    if ((!preview.control_ack_pending && !preview.empty_data_ack_pending) || p12_tx_pending)
        return;

    gboolean empty = preview.empty_data_ack_pending;
    guint8 ack = empty ? preview.empty_data_ack : preview.control_ack_next;
    guint8 packet[R45_PACKET_MAX_LEN];
    unsigned length;
    if (!r45_build_packet(packet, &length, 0, preview.connection,
            preview.sequence, ack, NULL, 0, preview_local, preview_peer) ||
        !p12_queue_vip_frame(v4_ctpp_channel_id, packet, length,
            P12_TX_PREVIEW_CONTROL_ACK)) {
        preview_uncertain("QUEUE_WRITE");
        return;
    }
    if (empty)
        preview.empty_data_ack_pending = FALSE;
    else if (preview.control_ack_next == preview.control_ack_last)
        preview.control_ack_pending = FALSE;
    else
        ++preview.control_ack_next;
    preview.control_ack_is_empty = empty;
    preview.control_ack_in_flight = ack;
    preview.control_ack_queued++;
    if (!p12_flush_tx())
        preview_uncertain("QUEUE_WRITE");
}

static void
preview_note_local_caps_ack(const R35CtpEnvelopeView *view)
{
    if (preview.stage != PREVIEW_PEER_CAPS || preview.stop_requested ||
        (p12_tx_pending && p12_tx_kind == P12_TX_PREVIEW) ||
        view->acknowledgement != preview.sequence)
        return;

    preview.local_caps_acked = TRUE;
    if (preview.peer_caps_seen)
        preview_set_stage(PREVIEW_PEER_ACK);
}

static gboolean
preview_receive_control(const R35CtpEnvelopeView *view)
{
    if (view->flags != R35_CTP_FLAG_DATA || !preview.peer_caps_seen)
        return FALSE;

    const guint8 *body = view->inner_body;
    guint len = view->inner_len;
    if (len == 0) {
        if (view->sequence != preview.ack)
            return TRUE;
        if (!(p12_tx_pending && p12_tx_kind == P12_TX_PREVIEW_CONTROL_ACK &&
              preview.control_ack_is_empty && preview.control_ack_in_flight == view->sequence)) {
            preview_note_local_caps_ack(view);
            preview.empty_data_ack = view->sequence;
            preview.empty_data_ack_pending = TRUE;
            preview_flush_control_ack();
        }
        return TRUE;
    }
    gboolean connect = len == 2 && r35_read_be16(body) == 0x000cu;
    gboolean short_request = len == 10 && r35_read_be16(body) == 0x0011u;
    if (!connect && !short_request)
        return FALSE;

    preview.control_ack_seen++;
    gboolean duplicate = preview.control_ack_valid &&
        view->sequence == preview.control_ack_sequence &&
        preview.ack == (guint8)(view->sequence + 1u) &&
        len == preview.control_body_len && memcmp(body, preview.control_body, len) == 0;
    if (!duplicate) {
        if (view->sequence != preview.ack)
            goto reject;
        if (short_request) {
            guint16 channel = read_le16(body + 8);
            if (!channel || channel == preview.channel || channel == v4_ctpp_channel_id ||
                (body[2] != 0x18 && body[2] != 0x98) ||
                (body[2] == 0x98 && channel != preview.peer_short_channel) ||
                (preview.peer_short_channel && channel != preview.peer_short_channel))
                goto reject;
            /* Track peer signaling on this transaction. No microphone or media TX. */
            preview.peer_short_channel = body[2] == 0x18 ? channel : 0;
        }
        preview.ack = (guint8)(view->sequence + 1u);
        preview.control_ack_valid = TRUE;
        preview.control_ack_sequence = view->sequence;
        preview.control_body_len = len;
        memcpy(preview.control_body, body, len);
    }

    preview_note_local_caps_ack(view);
    /* The peer receive cursor and outbound acknowledgements are independent.
     * Only the dedicated empty-ACK path can qualify outbound terminal proof. */
    if (!(p12_tx_pending && p12_tx_kind == P12_TX_PREVIEW_CONTROL_ACK &&
          !preview.control_ack_is_empty && preview.control_ack_in_flight == preview.ack)) {
        if (!preview.control_ack_pending)
            preview.control_ack_next = preview.ack;
        preview.control_ack_last = preview.ack;
        preview.control_ack_pending = TRUE;
        preview_flush_control_ack();
    }
    return TRUE;

reject:
    preview.control_ack_rejected++;
    unsigned reasons = (duplicate || view->sequence == preview.ack) ? 0u : 1u;
    if (view->acknowledgement != preview.sequence)
        reasons |= view->acknowledgement == (guint8)(preview.sequence - 1u) ? 2u : 4u;
    if (preview.stage == PREVIEW_RELEASE && preview.release_sent && !preview.released)
        preview.release_control_reject_mask |= reasons;
    else
        preview.pre_release_control_reject_mask |= reasons;
    return TRUE;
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
            if (word != 0) {
                /* A scoped negative OPEN response proves that this channel
                 * was not acquired. The CTP transaction still needs release. */
                preview.channel = 0;
                preview_set_stage(PREVIEW_RELEASE);
                preview_stop("OPEN_REJECTED");
            } else {
                preview_set_stage(PREVIEW_MEDIA_OPEN);
            }
            return TRUE;
        }
        if (preview.close_sent && !preview.close_confirmed &&
            preview.stage != PREVIEW_UNCERTAIN &&
            p12_parse_control_response(body, len, 4, preview.channel, FALSE, NULL, &word)) {
            if (word != 0)
                preview_uncertain("CLOSE_REJECTED");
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
        ((view.flags == R35_CTP_FLAG_DATA || view.flags == R37_CTP_FLAG_FIN ||
          view.flags == (R35_CTP_FLAG_DATA | R37_CTP_FLAG_FIN)) &&
         view.inner_len >= 2u && r35_read_be16(view.inner_body) == R37_OP_RELEASE);
    if (preview.stage == PREVIEW_UNCERTAIN) {
        /* Discard old-preview frames. On a reused pair, only RELEASE is
         * ambiguous here, so leave the new call's signaling to R54. */
        return g_r35_session.call_ctp_connection != preview.connection || peer_release;
    }
    if (preview_receive_control(&view))
        return TRUE;
    if (peer_release) {
        guint16 opcode = r35_read_be16(view.inner_body);
        if (view.sequence != preview.ack) {
            if (preview.peer_release_seen && view.sequence == preview.peer_release_sequence &&
                view.flags == preview.peer_release_flags && opcode == preview.peer_release_opcode &&
                preview.ack == (guint8)(view.sequence + 1u))
                preview.peer_release_pending = TRUE;
            return TRUE;
        }
        gboolean first_peer_release = !preview.peer_release_seen;
        preview.peer_release_seen = TRUE;
        preview.peer_release_sequence = view.sequence;
        preview.peer_release_flags = view.flags;
        preview.peer_release_opcode = opcode;
        preview.ack = (guint8)(view.sequence + 1u);
        preview.released = TRUE;
        preview.peer_release_pending = TRUE;
        gboolean legacy = opcode != R37_OP_RELEASE;
        const char *shape = legacy ? "SCOPED_LEGACY" :
            view.flags == R35_CTP_FLAG_DATA ? "SCOPED_DATA" :
            view.flags == R37_CTP_FLAG_FIN ? "SCOPED_FIN" : "SCOPED_DATA_FIN";
        const char *length = legacy ? "LEGACY_14" :
            view.inner_len == 2 ? "TWO" : view.inner_len == 3 ? "THREE" : "LONG";
        const char *reason = legacy ? "LEGACY_SHAPE" : view.inner_len == 2 ? "ABSENT" :
            view.inner_len > 3 ? "EXTENDED" : view.inner_body[2] == 0 ? "ZERO" : "OTHER";
        if (first_peer_release)
            preview_note_terminal("PEER_RELEASE", shape, length, reason);
        preview_stop("PEER_RELEASE");
        return TRUE;
    }

    if (view.flags == 0 && view.inner_len == 0) {
        if (preview.stage == PREVIEW_INVITE && !preview.stop_requested &&
            !p12_tx_pending && view.acknowledgement == preview.sequence) {
            preview_set_stage(PREVIEW_PEER_CAPS);
            preview_capabilities();
        } else if (preview.stage == PREVIEW_PEER_CAPS &&
                   (view.sequence == preview.ack ||
                    (preview.peer_caps_seen && view.sequence == (guint8)(preview.ack - 1u)))) {
            preview_note_local_caps_ack(&view);
        } else if (preview.release_sent && view.acknowledgement == preview.release_ack &&
                   (view.sequence == preview.ack ||
                    view.sequence == (guint8)(preview.ack - 1u))) {
            preview.released = TRUE;
            preview_try_terminal();
        } else if (preview.refresh_pending && !preview.stop_requested &&
                   g_get_monotonic_time() < preview.refresh_deadline &&
                   view.acknowledgement == preview.refresh_ack &&
                   (view.sequence == preview.ack ||
                    view.sequence == (guint8)(preview.ack - 1u))) {
            preview.refresh_pending = FALSE;
            preview.refresh_ack_count++;
            printf("P128_PREVIEW_REFRESH_ACK=STRUCTURAL\n");
        }
        return TRUE;
    }

    unsigned capability;
    if (preview.stage == PREVIEW_PEER_CAPS && !preview.stop_requested &&
        view.flags == R35_CTP_FLAG_DATA && view.sequence == preview.ack &&
        !preview.peer_caps_seen && r53_peer_capability_word(&view, &capability) &&
        (capability & R36_CAP_VIDEO_REQUEST_BIT)) {
        preview.ack = (guint8)(view.sequence + 1u);
        preview.peer_caps_seen = TRUE;
        preview_note_local_caps_ack(&view);
        if (preview.local_caps_acked) {
            preview_set_stage(PREVIEW_PEER_ACK);
        } else {
            preview.control_ack_next = preview.ack;
            preview.control_ack_last = preview.ack;
            preview.control_ack_pending = TRUE;
            preview_flush_control_ack();
        }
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
        preview_stop("HARD_DEADLINE");
    if (!preview.stop_requested && preview.refresh_pending &&
        now >= preview.refresh_deadline) {
        printf("P128_PREVIEW_REFRESH_ACK=ABSENT\n");
        preview_stop("REFRESH_DEADLINE");
    }
    /* At TERMINAL all required local writes have flushed. Exact ACK/CLOSE
     * evidence can still arrive after the owner's local wait times out. */
    if (preview.stage != PREVIEW_TERMINAL &&
        (preview.stage != PREVIEW_ACTIVE || preview.stop_requested) &&
        now >= preview.deadline) {
        if (preview.stage == PREVIEW_RELEASE && preview.release_sent)
            preview_report_release_wait();
        else {
            preview_uncertain("STEP_DEADLINE");
            return;
        }
    }
    if (p12_tx_pending || !pseudotcp_open || pseudotcp_graceful_stop_started ||
        p12_stage != P12_STAGE_V4_LISTEN_RING)
        return;

    if (preview.control_ack_pending || preview.empty_data_ack_pending) {
        preview_flush_control_ack();
        return;
    }

    if (preview.peer_release_pending) {
        guint8 packet[R45_PACKET_MAX_LEN];
        unsigned length;
        if (!r45_build_packet(packet, &length, 0, preview.connection,
                preview.sequence, (guint8)(preview.peer_release_sequence + 1u),
                NULL, 0, preview_local, preview_peer) ||
            !p12_queue_vip_frame(v4_ctpp_channel_id, packet, length, P12_TX_PREVIEW_RELEASE_ACK) ||
            !p12_flush_tx())
            preview_uncertain("QUEUE_WRITE");
        return;
    }

    if (preview.stop_requested && preview.stage != PREVIEW_RTPC_REPLY &&
        preview.stage != PREVIEW_TERMINAL) {
        if (preview.channel && !preview.close_sent) {
            preview_set_stage(PREVIEW_RTPC_CLOSE);
            if (!p12_queue_close_channel(preview.channel, P12_TX_PREVIEW))
                preview_uncertain("QUEUE_WRITE");
        } else if (!preview.released) {
            /* CLOSE uses a separate channel-control sequence space. Keep the
             * scoped CTP RELEASE acknowledgement ahead of final CTP STOP. */
            if (!preview.release_sent) {
                preview_set_stage(PREVIEW_RELEASE);
                preview_send_release();
            }
        } else if (preview.media_sent) {
            preview_set_stage(PREVIEW_STOP);
            preview_media(TRUE);
        } else {
            preview_set_stage(PREVIEW_TERMINAL);
            preview_try_terminal();
        }
        return;
    }

    switch (preview.stage) {
    case PREVIEW_PEER_ACK: {
        guint8 packet[R45_PACKET_MAX_LEN];
        unsigned length;
        if (!r45_build_packet(packet, &length, 0, preview.connection,
                preview.sequence, preview.ack, NULL, 0, preview_local, preview_peer))
            preview_uncertain("QUEUE_WRITE");
        else
            (void)preview_queue(v4_ctpp_channel_id, packet, length);
        break;
    }
    case PREVIEW_RTPC_OPEN: {
        guint8 body[15] = {0xcd, 0xab, 1, 0, 7, 0, 0, 0, 'R', 'T', 'P', 'C'};
        preview.channel = p128_allocate_channel();
        if (!preview.channel) {
            preview_uncertain("QUEUE_WRITE");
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
            guint8 packet[R45_PACKET_MAX_LEN];
            unsigned length;
            if (!r45_build_packet(packet, &length, R35_CTP_FLAG_DATA, preview.connection,
                    preview.sequence, preview.ack, NULL, 0, preview_local, preview_peer)) {
                preview_uncertain("QUEUE_WRITE");
                break;
            }
            preview.keepalive_writing = TRUE;
            (void)preview_queue(v4_ctpp_channel_id, packet, length);
        }
        break;
    case PREVIEW_TERMINAL:
        preview_try_terminal();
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
    if (!v4_listener_ready || !v4_registered || !p128_control_open ||
        !pseudotcp_open || pseudotcp_graceful_stop_started ||
        p12_stage != P12_STAGE_V4_LISTEN_RING) {
        preview_report("rejected_not_ready", generation);
        return;
    }
    if (preview.stage != PREVIEW_IDLE || p128_reserved || p12_tx_pending ||
        v4_door_stage != V4_DOOR_IDLE || v4_door_signal_pending ||
        r35_call_ready(&g_r35_session)) {
        preview_report("rejected_busy", generation);
        return;
    }
    if (!p128_reserve()) {
        preview_report("rejected_reservation", generation);
        return;
    }

    memset(&preview, 0, sizeof(preview));
    p128_preview_first_rtp = FALSE;
    preview.generation = generation;
    preview.connection = p128_allocate_channel();
    if (!preview.connection) {
        preview_uncertain("QUEUE_WRITE");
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
    if (p128_attached_generation && generation == p128_attached_generation &&
        !p137_release_diag.stop_reported) {
        p137_release_diag.stop_reported = TRUE;
        p137_summary("STOP");
    }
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

    /* A flushed RELEASE without scoped remote proof is not terminal.
     * Wait for its own bounded ACK window, then permit the existing media-only
     * STOP using the next sequence. STOP/CLOSE never certify RELEASE. */
    const P134CallRx *rx = p136_exit_rx(p128_attached_generation);
    gboolean exit_started = p136_exit_wire_started(rx);
    if (exit_started && !p128_attached_release &&
        (rx->exit_phase != P136_EXIT_SENT || !rx->exit_wait_reported))
        return;

    guint8 body[R35_MEDIAREQ26_BODY_LEN], packet[R35_CALL_BOUND_PACKET_LEN];
    r42_media_stage = R42_MEDIAREQ_STOP_TX;
    if (!r35_serialize_mediareq26_stop(body, R35_FORM_TUNNEL, p128_attached_channel) ||
        !r35_build_call_bound_packet(packet, p128_attached_connection,
            p128_attached_sequence, p128_attached_ack, body,
            p128_attached_source, p128_attached_dest)) {
        r42_media_stage = R42_MEDIA_FAILED;
        return;
    }
    if (exit_started && p128_attached_release)
        packet[0] = R35_CTP_FLAG_DATA | R37_CTP_FLAG_FIN;
    if (!p12_queue_vip_frame(v4_ctpp_channel_id, packet, sizeof(packet),
            P12_TX_R35_MEDIA_STOP)) {
        r42_media_stage = R42_MEDIA_FAILED;
        return;
    }
    p134_attached_stop_queued = TRUE;
    if (g_r35_session.call_generation == p128_attached_generation) {
        g_r35_session.call_sequence = (guint8)(p128_attached_sequence + 1u);
        g_r35_session.stop_sent = 1;
        g_r35_session.stop_count = 1;
        (void)r35_dispose_media_rx_channel(&g_r35_session, p128_attached_channel);
    }
    (void)p12_flush_tx();
}


static P134CallRx *
p134_current_rx(void)
{
    if (p134_current.generation != g_r35_session.call_generation) {
        memset(&p134_current, 0, sizeof(p134_current));
        p134_current.generation = g_r35_session.call_generation;
        p134_current.connection = g_r35_session.call_ctp_connection;
        memcpy(p134_current.source, g_r35_session.source_logical, 10);
        memcpy(p134_current.dest, g_r35_session.dest_logical, 10);
    }
    p134_current.cursor = (guint8)g_r35_session.call_ack;
    return &p134_current;
}

static void
p134_retire_current(void)
{
    if (p128_attached_generation &&
        p128_attached_generation == g_r35_session.call_generation)
        p134_old = *p134_current_rx();
    memset(&p134_current, 0, sizeof(p134_current));
}

static gboolean
p134_rx_matches(const P134CallRx *rx, const R35CtpEnvelopeView *view)
{
    return rx->generation && view->connection == (rx->connection ^ 0x8000u) &&
        memcmp(view->source_raw, rx->dest, 10) == 0 &&
        memcmp(view->dest_raw, rx->source, 10) == 0;
}

static gboolean
p134_ack_in_flight(const P134CallRx *rx, guint8 ack, gboolean empty)
{
    return p12_tx_pending && p12_tx_kind == P12_TX_P134_CALL_ACK &&
        p134_ack_generation == rx->generation && p134_ack_value == ack &&
        p134_ack_empty == empty;
}

static void
p134_queue_ack(P134CallRx *rx, guint8 ack, gboolean empty)
{
    if (p134_ack_in_flight(rx, ack, empty))
        return;
    if (empty) {
        rx->empty_pending = TRUE;
        rx->empty_ack = ack;
        return;
    }
    if (rx->empty_pending && rx->empty_ack != ack)
        rx->empty_pending = FALSE; /* A newer consuming ACK covers it. */
    /* Every accepted nonempty message consumes one sequence. The pending
     * contiguous range is bounded to avoid ambiguous wraparound. */
    if (!rx->pending_count) {
        rx->pending_next = ack;
        rx->pending_count = 1;
    } else if (ack == (guint8)(rx->pending_next + rx->pending_count) &&
               rx->pending_count < 255u) {
        ++rx->pending_count;
    }
}

static void
p134_drive_ack(void)
{
    if (p12_tx_pending || !pseudotcp_open || pseudotcp_graceful_stop_started)
        return;
    P134CallRx *rx = NULL;
    if (p134_old.generation && p134_old.generation == p128_attached_generation &&
        !p128_attached_release_ambiguous &&
        (p134_old.pending_count || p134_old.empty_pending))
        rx = &p134_old;
    else if (p134_current.generation &&
             p134_current.generation == g_r35_session.call_generation &&
             !p128_call_ambiguous &&
             (p134_current.pending_count || p134_current.empty_pending))
        rx = &p134_current;
    if (!rx)
        return;

    gboolean empty = !rx->pending_count && rx->empty_pending;
    guint8 ack = empty ? rx->empty_ack : rx->pending_next;
    guint8 seq = rx == &p134_current ? (guint8)g_r35_session.call_sequence :
        (guint8)(p128_attached_sequence + !!p134_attached_stop_queued);
    guint8 packet[R45_PACKET_MAX_LEN];
    unsigned length;
    if (!r45_build_packet(packet, &length, 0, rx->connection, seq, ack,
            NULL, 0, rx->source, rx->dest) ||
        !p12_queue_vip_frame(v4_ctpp_channel_id, packet, length, P12_TX_P134_CALL_ACK)) {
        printf("P134_CALL_ACK_QUEUE_FAILED=%u\n", rx->generation);
        return;
    }
    p134_ack_generation = rx->generation;
    p134_ack_value = ack;
    p134_ack_empty = empty;
    if (rx->generation == p128_attached_generation && rx->release_seen &&
        !empty && ack == rx->release_ack)
        p137_ack_stage(P137_ACK_QUEUED);
    if (empty)
        rx->empty_pending = FALSE;
    else {
        ++rx->pending_next;
        --rx->pending_count;
    }
    (void)p12_flush_tx();
}

static void
p134_ack_completed(void)
{
    if (p137_release_diag.ack == P137_ACK_FLUSHED) {
        p137_ack_stage(P137_ACK_SENT);
        if (p128_attached_release_ambiguous) {
            p137_release_diag.ambiguity = "ATTACHED";
            p137_release_diag.reject = "ATTACHED_AMBIGUOUS";
        }
    }
    P134CallRx *rx = p134_ack_generation == p134_current.generation ?
        &p134_current : &p134_old;
    if (rx->generation == p134_ack_generation && rx->release_seen &&
        !p134_ack_empty && p134_ack_value == rx->release_ack &&
        rx->generation == p128_attached_generation &&
        !p128_attached_release_ambiguous) {
        p128_attached_release = TRUE;
        printf("P134_ATTACHED_RELEASE_ACK_FLUSHED=%u\n", rx->generation);
        p128_attached_terminal();
    }
}

/* A local RELEASE consumes one sequence only after the existing P12
 * writer completes. A replacement INVITE must not update the new call. */
static void
p136_exit_tx_completed(void)
{
    P134CallRx *rx = p136_exit_rx(p136_exit_tx_generation);
    if (!rx || rx->exit_phase != P136_EXIT_WRITING)
        return;
    if (rx->generation == p128_attached_generation && !p134_attached_stop_queued)
        p128_attached_sequence = rx->exit_ack;
    if (g_r35_session.call_generation == rx->generation)
        g_r35_session.call_sequence = rx->exit_ack;
    rx->exit_phase = P136_EXIT_SENT;
    rx->exit_wait_deadline = g_get_monotonic_time() +
        P12_STEP_TIMEOUT_SECONDS * (gint64)G_USEC_PER_SEC;
    printf("P136_ATTACHED_EXIT_SENT=%u\n", rx->generation);
    fflush(stdout);
}

static void
p136_exit_request(guint64 generation, gboolean automatic)
{
    if (!p128_control_open || !generation ||
        generation != g_r35_session.call_generation ||
        !r35_call_ready(&g_r35_session) || p128_call_ambiguous ||
        (automatic && (generation != p136_call_generation || !p136_call_deadline ||
                      g_get_monotonic_time() < p136_call_deadline)) ||
        (!automatic && (generation != p128_attached_generation ||
                       p128_attached_stopping || r42_media_stage != R42_MEDIA_ACTIVE)))
        return;

    P134CallRx *rx = p134_current_rx();
    if (rx->exit_phase != P136_EXIT_NONE)
        return;
    rx->exit_phase = P136_EXIT_REQUESTED;
    rx->exit_wait_deadline = g_get_monotonic_time() +
        P12_STEP_TIMEOUT_SECONDS * (gint64)G_USEC_PER_SEC;
}

static void
p136_exit_check_wait(P134CallRx *rx, gint64 now)
{
    if (!rx || rx->exit_phase != P136_EXIT_SENT || rx->exit_wait_reported ||
        (rx->generation == p128_attached_generation ? p128_attached_release : rx->release_seen) ||
        (now < rx->exit_wait_deadline &&
         (rx->generation != p128_attached_generation || now < p128_attached_deadline)))
        return;
    rx->exit_wait_reported = TRUE;
    printf("P136_ATTACHED_EXIT_UNCONFIRMED=%u\n", rx->generation);
    fflush(stdout);
}

static void
p136_exit_drive(void)
{
    gint64 now = g_get_monotonic_time();
    P134CallRx *rx = &p134_current;
    p136_exit_check_wait(rx, now);
    p136_exit_check_wait(p136_exit_rx(p134_old.generation), now);
    if (rx->exit_phase != P136_EXIT_REQUESTED)
        return;
    gboolean attached = rx->generation == p128_attached_generation;
    if (rx->generation != g_r35_session.call_generation || rx->release_seen ||
        p128_call_ambiguous || (attached && p128_attached_release_ambiguous) ||
        !r35_call_ready(&g_r35_session) || !pseudotcp_open ||
        pseudotcp_graceful_stop_started || now >= rx->exit_wait_deadline) {
        rx->exit_phase = P136_EXIT_ABORTED;
        return;
    }
    if (p12_tx_pending || rx->pending_count || rx->empty_pending ||
        (attached && p128_attached_refresh_deadline) ||
        g_r54_tx_generation != rx->generation ||
        g_r35_session.outer_ctpp_handle != v4_ctpp_channel_id ||
        (!g_r54_call_adoption.diag.waiting_peer_capabilities &&
         !g_r54_peer_data_ack_flushed) ||
        (g_r54_tx_state != R54_TX_STATE_IDLE &&
         g_r54_tx_state != R54_TX_STATE_WAIT_PEER_CAPABILITIES &&
         g_r54_tx_state != R54_TX_STATE_MEDIA_TRIGGER_READY &&
         g_r54_tx_state != R54_TX_STATE_TERMINAL_FAILURE) ||
        v4_door_stage != V4_DOOR_IDLE || v4_door_signal_pending)
        return;

    /* Attached teardown is independent. A call without media needs
     * only its signaling transaction and never allocates media here. */
    g_r54_pending_peer_video_requested = 0;
    r54_tx_clear_wait_deadline();
    g_r54_tx_state = R54_TX_STATE_IDLE;
    if (attached)
        p128_attached_stop(rx->generation);
    const guint8 body[3] = {0, R37_OP_RELEASE, 0};
    guint8 packet[R45_PACKET_MAX_LEN];
    unsigned length;
    guint8 sequence = (guint8)g_r35_session.call_sequence;
    rx->exit_ack = (guint8)(sequence + 1u);
    rx->exit_phase = P136_EXIT_WRITING;
    p136_exit_tx_generation = rx->generation;
    if (!r45_build_packet(packet, &length, R35_CTP_FLAG_DATA,
            rx->connection, sequence, rx->cursor, body, sizeof(body),
            rx->source, rx->dest) ||
        !p12_queue_vip_frame(v4_ctpp_channel_id, packet, length,
            P12_TX_P136_CALL_RELEASE)) {
        rx->exit_phase = P136_EXIT_ABORTED;
        return;
    }
    (void)p12_flush_tx();
}

static gboolean
p136_exit_receive_ack(P134CallRx *rx, gboolean current,
    const R35CtpEnvelopeView *view)
{
    if (rx->exit_phase != P136_EXIT_SENT || view->acknowledgement != rx->exit_ack ||
        (rx->generation == p128_attached_generation && p128_attached_release_ambiguous))
        return FALSE;
    rx->exit_phase = P136_EXIT_ACKED;
    gboolean attached = rx->generation == p128_attached_generation;
    /* If a peer RELEASE crossed ours, its own ACK must still flush. */
    if (attached && !rx->release_seen)
        p128_attached_release = TRUE;
    printf("P136_ATTACHED_EXIT_ACK=%u\n", rx->generation);
    if (current && !rx->release_seen) {
        r35_teardown_call(&g_r35_session);
        r54_tx_clear_wait_deadline();
        g_r54_tx_state = R54_TX_STATE_IDLE;
        printf("P128_CALL_RELEASED=%u\n", rx->generation);
    }
    fflush(stdout);
    if (attached)
        p128_attached_terminal();
    return TRUE;
}

/* Before CTPP parsing, recognize only the RELEASE opcode at its nominal
 * offset. A malformed envelope may still carry that signature. */
static gboolean
p137_release_candidate(guint32 request_id, const guint8 *body, guint len)
{
    if (!p128_attached_generation || !body || len < 10u ||
        (request_id != v4_ctpp_channel_id && body[1] != R35_CTP_VERSION) ||
        r35_read_be16(body + 8) != R37_OP_RELEASE)
        return FALSE;
    p137_count(&p137_release_diag.rx);
    p137_release_diag.opcode_class = "UNPARSED";
    p137_release_diag.length_class = NULL;
    p137_release_diag.flags_class = NULL;
    return TRUE;
}

static gboolean
p134_receive_call(guint32 request_id, const guint8 *body, guint len,
    gboolean candidate)
{
    R35CtpEnvelopeView view;
    if (request_id != v4_ctpp_channel_id) {
        if (candidate)
            p137_release_diag.reject = "DEMUX";
        return FALSE;
    }
    if (!r35_parse_ctp_envelope(body, len, &view)) {
        if (candidate)
            p137_release_diag.reject = "ENVELOPE";
        return FALSE;
    }
    if (candidate) {
        p137_count(&p137_release_diag.envelope);
        p137_release_diag.opcode_class = view.inner_len >= 2u ? "RELEASE" : "OTHER";
        p137_release_diag.length_class = view.inner_len == 2u ? "TWO" :
            view.inner_len == 3u ? "THREE" : "OTHER";
        switch (view.flags) {
        case R35_CTP_FLAG_DATA: p137_release_diag.flags_class = "DATA"; break;
        case R37_CTP_FLAG_FIN: p137_release_diag.flags_class = "FIN"; break;
        case R35_CTP_FLAG_DATA | R37_CTP_FLAG_FIN:
            p137_release_diag.flags_class = "DATA_FIN"; break;
        default: p137_release_diag.flags_class = "OTHER"; break;
        }
        /* An opcode-shaped prefix may lie in padding or the trailer. */
        if (view.inner_len < 2u) {
            p137_release_diag.reject = "OPCODE";
            candidate = FALSE;
        }
    }
    if (view.flags & R35_CTP_FLAG_SYN_MASK) {
        if (candidate)
            p137_release_diag.reject = "SYN";
        return FALSE;
    }

    P134CallRx *rx = NULL;
    gboolean current = FALSE;
    if (g_r35_session.call_generation &&
        (r35_call_ready(&g_r35_session) ||
         (p134_current.generation == g_r35_session.call_generation &&
          p134_current.release_seen) ||
         p136_local_release_confirmed(g_r35_session.call_generation)) &&
        view.connection == (g_r35_session.call_ctp_connection ^ 0x8000u) &&
        memcmp(view.source_raw, g_r35_session.dest_logical, 10) == 0 &&
        memcmp(view.dest_raw, g_r35_session.source_logical, 10) == 0) {
        rx = p134_current_rx();
        current = TRUE;
    } else if (p134_old.generation == p128_attached_generation &&
               p134_rx_matches(&p134_old, &view)) {
        rx = &p134_old;
    }
    if (!rx) {
        if (candidate) {
            gboolean owner_pair = view.connection == (p128_attached_connection ^ 0x8000u) &&
                memcmp(view.source_raw, p128_attached_dest, 10) == 0 &&
                memcmp(view.dest_raw, p128_attached_source, 10) == 0;
            p137_release_diag.reject = owner_pair ? "GENERATION" : "PAIR";
        }
        return FALSE;
    }
    gboolean attached_candidate = candidate && rx->generation == p128_attached_generation;
    if (attached_candidate)
        p137_count(current ? &p137_release_diag.current : &p137_release_diag.retired);
    else if (candidate)
        p137_release_diag.reject = "GENERATION";

    const guint8 *inner = view.inner_body;
    guint n = view.inner_len;
    guint16 op = n >= 2u ? r35_read_be16(inner) : 0;
    gboolean caps = view.flags == R35_CTP_FLAG_DATA && n == 8u &&
        op == R36_OP_CAPABILITIES;
    /* R54 still owns the initial capability exchange. Remember the exact
     * peer DATA for later duplicate detection; do not generate a second ACK. */
    if (current && caps && !g_r54_peer_data_ack_flushed && !rx->release_seen &&
        !p136_exit_wire_started(rx) &&
        (inner[4] & R36_CAP_VIDEO_REQUEST_BIT)) {
        if (g_r54_call_adoption.diag.peer_capabilities_seen)
            return TRUE;
        if (view.sequence != (guint8)(g_r54_invite_view.sequence + 1u))
            return TRUE;
        rx->last_valid = TRUE;
        rx->last_sequence = view.sequence;
        rx->last_flags = view.flags;
        rx->last_len = n;
        memcpy(rx->last_body, inner, n);
        return FALSE;
    }
    if ((current && p128_call_ambiguous) ||
        (!current && p128_attached_release_ambiguous)) {
        if (candidate) {
            p137_release_diag.ambiguity = current ? "CALL" : "ATTACHED";
            p137_release_diag.reject = current ? "CALL_AMBIGUOUS" : "ATTACHED_AMBIGUOUS";
        }
        return TRUE;
    }

    if (view.flags == 0 && n == 0) {
        gboolean cursor_ok = view.sequence == rx->cursor ||
            view.sequence == (guint8)(rx->cursor - 1u);
        if (!cursor_ok)
            return FALSE; /* Other independent ACK consumers still scope their own messages. */
        if (p136_exit_receive_ack(rx, current, &view))
            return TRUE;
        if (rx->generation == p128_attached_generation &&
            p128_attached_refresh_deadline &&
            g_get_monotonic_time() < p128_attached_refresh_deadline &&
            view.acknowledgement == g_r67_attached_refresh_sequence_after) {
            p128_attached_refresh_deadline = 0;
            printf("P128_ATTACHED_REFRESH_ACK=STRUCTURAL\n");
            return TRUE;
        }
        if (rx->generation == p128_attached_generation &&
            p134_attached_stop_queued &&
            p128_attached_stop_flushed == rx->generation &&
            view.acknowledgement == (guint8)(p128_attached_sequence + 1u)) {
            if (!p134_attached_stop_ack) {
                p134_attached_stop_ack = TRUE;
                printf("P134_ATTACHED_STOP_ACK=%u\n", rx->generation);
                if (p136_exit_wire_started(rx))
                    p128_attached_terminal();
            }
            return TRUE;
        }
        return FALSE;
    }

    if (view.flags == R35_CTP_FLAG_DATA && n == 0) {
        if (!rx->release_seen && !p136_local_release_confirmed(rx->generation) &&
            view.sequence == rx->cursor) {
            p134_queue_ack(rx, rx->cursor, TRUE);
            p134_drive_ack();
        }
        return TRUE;
    }
    gboolean release = op == R37_OP_RELEASE &&
        (n == 2u || n == 3u) &&
        (view.flags == R35_CTP_FLAG_DATA || view.flags == R37_CTP_FLAG_FIN ||
         view.flags == (R35_CTP_FLAG_DATA | R37_CTP_FLAG_FIN));
    gboolean connect = view.flags == R35_CTP_FLAG_DATA && n == 2u && op == 0x000cu;
    gboolean short_req = view.flags == R35_CTP_FLAG_DATA && n == 10u && op == 0x0011u;
    if (attached_candidate) {
        if (release) {
            p137_count(&p137_release_diag.shape);
            if (view.sequence == rx->cursor)
                p137_count(&p137_release_diag.cursor);
        } else {
            p137_release_diag.reject = "SHAPE";
        }
    }
    if (p136_local_release_confirmed(rx->generation) && !release)
        return TRUE;
    if (!release && !connect && !short_req && !caps)
        return op == R37_OP_RELEASE; /* malformed RELEASE cannot fall through */

    gboolean duplicate = rx->last_valid && view.sequence == rx->last_sequence &&
        rx->cursor == (guint8)(view.sequence + 1u) &&
        view.flags == rx->last_flags && n == rx->last_len &&
        memcmp(inner, rx->last_body, n) == 0;
    if (duplicate) {
        if (attached_candidate)
            p137_release_diag.reject = "DUPLICATE";
        p134_queue_ack(rx, rx->cursor, FALSE);
        p134_drive_ack();
        return TRUE;
    }
    if (rx->release_seen || view.sequence != rx->cursor || rx->pending_count >= 255u) {
        if (attached_candidate)
            p137_release_diag.reject = rx->release_seen ? "ALREADY_SEEN" :
                view.sequence != rx->cursor ? "SEQUENCE" : "ACK_WINDOW";
        return TRUE;
    }
    if (attached_candidate)
        p137_count(&p137_release_diag.window);
    if (short_req) {
        guint16 channel = read_le16(inner + 8);
        if (!channel || channel == v4_ctpp_channel_id ||
            (p128_attached_generation == rx->generation && channel == p128_attached_channel) ||
            (inner[2] != 0x18 && inner[2] != 0x98) ||
            (inner[2] == 0x98 && channel != rx->short_channel) ||
            (rx->short_channel && channel != rx->short_channel))
            return TRUE;
        rx->short_channel = inner[2] == 0x18 ? channel : 0;
    }

    ++rx->cursor;
    if (current)
        g_r35_session.call_ack = rx->cursor;
    if (rx->generation == p128_attached_generation && p128_attached_stopping)
        p128_attached_ack = rx->cursor;
    rx->last_valid = TRUE;
    rx->last_sequence = view.sequence;
    rx->last_flags = view.flags;
    rx->last_len = n;
    memcpy(rx->last_body, inner, n);
    p134_queue_ack(rx, rx->cursor, FALSE);

    if (release) {
        rx->release_seen = TRUE;
        rx->release_ack = rx->cursor;
        if (rx->generation == p128_attached_generation &&
            p136_local_release_confirmed(rx->generation))
            p128_attached_release = FALSE; /* The crossed peer ACK must flush. */
        if (attached_candidate) {
            p137_release_diag.accepted = TRUE;
            p137_summary("ACCEPTED");
        }
        if (rx->generation == p128_attached_generation)
            printf("P134_ATTACHED_CALL_ENDED=%u\n", rx->generation);
        if (current) {
            r64_note_remote_release();
            p128_attached_stop(rx->generation);
            r35_teardown_call(&g_r35_session);
            r54_tx_clear_wait_deadline();
            g_r54_tx_state = R54_TX_STATE_IDLE;
            printf("R37_REMOTE_RELEASE_OBSERVED=true\n");
            if (!p136_local_release_confirmed(rx->generation))
                printf("P128_CALL_RELEASED=%u\n", rx->generation);
            fflush(stdout);
        }
    } else if (caps && !(inner[4] & R36_CAP_VIDEO_REQUEST_BIT) && current) {
        r64_note_capability_cleared();
        /* The initial R54 peer DATA ACK may still be in the P12 writer.
         * Its completion must not revive a withdrawn media request. */
        g_r54_pending_peer_video_requested = 0;
        p128_attached_stop(rx->generation);
        if (g_r54_tx_state == R54_TX_STATE_MEDIA_TRIGGER_READY)
            g_r54_tx_state = R54_TX_STATE_IDLE;
        printf("R37_CAPABILITY_CLEARED_OBSERVED=true\n");
        fflush(stdout);
    }
    p134_drive_ack();
    return TRUE;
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
        preview_stop("LOCAL_STOP");
    else if (length == 13 && memcmp(line, "attached-stop", 13) == 0)
        p128_attached_stop(generation);
    else if (length == 13 && memcmp(line, "attached-exit", 13) == 0)
        p136_exit_request(generation, FALSE);
    else if (length == 9 && memcmp(line, "call-auto", 9) == 0)
        p136_exit_request(generation, TRUE);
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
        printf("P136_PREVIEW_CONTROL_CLOSED=true\n");
        fflush(stdout);
        preview_stop(count == 0 ? "STDIN_EOF" : "STDIN_READ");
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
    if (path && *path && p135_guard_fd >= 0 &&
        fcntl(STDIN_FILENO, F_SETFL, O_NONBLOCK) == 0) {
        p128_marker = path;
        p128_control_open = TRUE;
        printf("P128_CONTROL_READY=true\n");
        printf("P136_APP_EXIT_READY=true\n");
        fflush(stdout);
    }
}


/* The original 3300 s cycle is a local scheduling boundary, not a call
 * terminal. Drain already admitted work on the existing tick, for a
 * single bounded interval. A deadline must never certify remote release. */
#define P136_ROTATION_GRACE_SECONDS 660
static gint64 p136_rotation_deadline;

static gboolean
p136_rotation_busy(void)
{
    /* A call without video is still a call. A missing/mismatched receive
     * tracker for an adopted generation is conservatively nonterminal. */
    gboolean call_unreleased = g_r35_session.call_generation &&
        (p134_current.generation != g_r35_session.call_generation ||
         (!p134_current.release_seen &&
          !p136_local_release_confirmed(g_r35_session.call_generation)));
    return call_unreleased || r35_call_ready(&g_r35_session) ||
        p128_reserved || p128_attached_generation ||
        preview.stage != PREVIEW_IDLE || p12_tx_pending ||
        g_r54_tx_state != R54_TX_STATE_IDLE ||
        p134_current.pending_count || p134_current.empty_pending ||
        v4_door_stage != V4_DOOR_IDLE || v4_door_signal_pending;
}

static void
p136_rotation_wait(void)
{
    if (pseudotcp_graceful_stop_started)
        return;
    gint64 now = g_get_monotonic_time();
    if (p136_rotation_deadline && now >= p136_rotation_deadline) {
        /* Leave ownership/marker untouched. The close handshake shares
         * this bound with the drain. */
        p136_rotation_deadline = 0;
        if (p128_attached_generation)
            p137_summary("ROTATION_LIMIT");
        printf("P136_LISTENER_ROTATION=BOUND_EXPIRED\n");
        fflush(stdout);
        failed = TRUE;
        if (loop)
            g_main_loop_quit(loop);
    } else if (!p136_rotation_busy()) {
        gint64 bound = p136_rotation_deadline;
        p136_rotation_deadline = 0;
        (void)p128_begin_graceful_stop(bound, TRUE);
    } else if (!p136_rotation_deadline) {
        p136_rotation_deadline = now +
            (gint64)P136_ROTATION_GRACE_SECONDS * G_USEC_PER_SEC;
        printf("P136_LISTENER_ROTATION=DEFERRED\n");
        fflush(stdout);
    }
}

static gboolean
p136_rotation_poll(void)
{
    if (!p136_rotation_deadline ||
        (g_get_monotonic_time() < p136_rotation_deadline && p136_rotation_busy()))
        return FALSE;
    (void)absolute_timeout_cb(NULL);
    return TRUE;
}

static void
p128_tick(void)
{
    if (pseudotcp_graceful_stop_started || p136_rotation_poll())
        return;
    p128_read_commands();
    gint64 now = g_get_monotonic_time();
    gboolean refresh_unconfirmed =
        p128_attached_refresh_deadline && now >= p128_attached_refresh_deadline;
    if (refresh_unconfirmed)
        printf("P128_ATTACHED_REFRESH_ACK=ABSENT\n");
    if (p128_attached_generation && now >= p128_attached_deadline &&
        !p137_release_diag.hard_limit) {
        p137_release_diag.hard_limit = TRUE;
        p137_summary("HARD_LIMIT");
    }
    if (p128_attached_generation &&
        (now >= p128_attached_deadline ||
         (r42_media_stage == R42_MEDIA_ACTIVE && g_r67_attached_refresh_fail_closed) ||
         refresh_unconfirmed))
        p128_attached_stop(p128_attached_generation);
    if (!p136_call_due_reported && p136_call_deadline &&
        now >= p136_call_deadline &&
        p136_call_generation == g_r35_session.call_generation &&
        r35_call_ready(&g_r35_session) &&
        !p128_call_ambiguous && p134_current.exit_phase == P136_EXIT_NONE) {
        p136_call_due_reported = TRUE;
        printf("P136_CALL_AUTO_DUE=%u\n", g_r35_session.call_generation);
        fflush(stdout);
    }
    p134_drive_ack();
    p136_exit_drive();
    if (g_r54_tx_state == R54_TX_STATE_MEDIA_TRIGGER_READY && !p128_reserved)
        (void)r54_tx_drive();
    p128_drive_attached_stop();
    preview_drive();
    (void)p136_rotation_poll();
}
