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

typedef enum {
    ANSWER_NONE, ANSWER_REQUESTED, ANSWER_VOICE_WRITING, ANSWER_VOICE_SENT,
    ANSWER_CONNECT_READY, ANSWER_CONNECT_WRITING, ANSWER_CONNECT_SENT,
    ANSWER_MEDIA, ANSWER_BOUND, ANSWER_FAILED
} P139AnswerPhase;

/* Attached signaling, independent of the lifetime of the media owner.
 * The current transaction uses the R35 cursor; a superseded media owner
 * retains its own cursor and address roles until its reservation terminates.
 * Use the existing single P12 writer, including partial-write handling. */
typedef struct {
    unsigned generation;
    guint16 connection;
    guint8 source[10], dest[10], cursor;
    gboolean last_valid, release_seen;
    guint8 last_sequence, last_flags, last_body[14], release_ack;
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
    P139AnswerPhase answer_phase;
    guint8 answer_ack;
    gint64 answer_deadline;
} P134CallRx;

static P134CallRx p134_current, p134_old;
static unsigned p134_ack_generation;
static guint8 p134_ack_value;
static gboolean p134_ack_empty;
static unsigned p136_exit_tx_generation;
static unsigned p139_answer_tx_generation;

static gboolean
p139_answer_waiting(void)
{
    return p134_current.answer_phase >= ANSWER_VOICE_WRITING &&
        p134_current.answer_phase <= ANSWER_CONNECT_SENT;
}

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

static gboolean p139_peer_close_pending(unsigned generation);
static gboolean p139_rx_close_pending(gboolean attached, guint64 generation);
static void preview_try_terminal(void);

static void
p128_attached_terminal(void)
{
    gboolean terminal = p128_attached_generation && p128_attached_release &&
        p128_attached_close && !p139_peer_close_pending(p128_attached_generation) &&
        !p139_rx_close_pending(TRUE, p128_attached_generation) &&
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
    guint8 control_body[14];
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
    /* P470 is bounded scalar observation; it never grants ownership. */
    struct {
        gint64 started_at, stage_at, last_valid_rx;
        gboolean valid_rx_seen;
        const char *write_state, *accepted, *rejected;
        guint accepted_count, rejected_count;
    } step_diag;
    /* This latch is set only by the actual pre-open deadline branch. */
    gboolean recovery_preopen_timeout, recovery_pending_at_timeout, recovery_requested;
} preview;

static gboolean preview_door_waiting;
static const guint8 preview_local[10] = V4_FULL_ADDRESS;
static const guint8 preview_peer[10] = V4_ENTRANCE;
static guint64 preview_last_generation;

static gboolean
p139_voice_status(const guint8 *body, guint len)
{
    return len == 14u && r35_read_be16(body) == 0x0070u &&
        body[12] <= 1u && body[13] == 0u;
}

/* Track the scoped short request independently of call state and RTPC.
 * The peer's request alone is insufficient to authorize transmission. */
static gboolean
p139_receive_short_request(const guint8 *body, guint16 *peer_channel, guint16 video_channel)
{
    const guint16 channel = read_le16(body + 8);
    if (body[3] != 0x02 || body[4] || body[5] || body[6] || body[7])
        return FALSE;
    if (body[2] == 0x18 && channel && channel != v4_ctpp_channel_id &&
        channel != video_channel) {
        *peer_channel = channel;
        return TRUE;
    }
    if (body[2] == 0x98 && (!channel || channel == *peer_channel)) {
        /* Zero identifies no channel. Disable the scoped direction only. */
        *peer_channel = 0;
        return TRUE;
    }
    return FALSE;
}

/* One audio RX channel on the existing media owner. Peer RTPC offers are
 * useful only in the same transaction as a matching scoped short OPEN. */
enum { P139_SAMPLES = 160, P139_FRAME_US = 20000, P139_TX_FRAMES = 3,
       P139_PEER_OFFERS = 4, P139_REPORT_US = 5 * G_USEC_PER_SEC,
       P139_TX_IDLE_US = 100000,
       P139_RX_BURST_FRAMES = 6, P139_RX_CREDIT_US = P139_FRAME_US / 2 };
static const char p139_hex[] = "0123456789abcdef";
static gboolean p139_ice_ready;
typedef enum {
    AUDIO_IDLE, AUDIO_REQUESTED, AUDIO_OPEN_WRITING, AUDIO_OPEN_WAIT,
    AUDIO_SHORT_PENDING, AUDIO_SHORT_WRITING, AUDIO_RX, AUDIO_FAILED
} P139RxStage;
typedef enum { AUDIO_WRITE_NONE, AUDIO_WRITE_RX_OPEN, AUDIO_WRITE_SHORT,
               AUDIO_WRITE_REPLY, AUDIO_WRITE_STOP, AUDIO_WRITE_PEER_CLOSE,
               AUDIO_WRITE_RX_CLOSE } P139Write;

typedef struct {
    gint64 expires;
    guint8 data[P139_SAMPLES];
} P139TxFrame;

/* Bounded observation only; never consulted by admission, RX pacing or TX. */
typedef struct {
    guint seen, shape, stage, channel, stale, rate, ssrc, duplicate, reordered;
    guint accepted, ipc_blocked, ipc_failed, ipc_ok, seq_holes, ts_mismatch, burst;
    gint64 first_ingress, first_accept, first_ipc, last_ingress, max_gap;
} P139RxObservation;

static struct {
    guint64 generation;
    gboolean attached;
    P139RxStage stage;
    guint16 channel, closing_channel;
    gint64 deadline;
    gint64 rx_credit_us, rx_refill_at;
    guint32 ssrc;
    guint16 sequence;
    gboolean received;
    guint packets;
    gint64 next_report;
    P139RxObservation observation[3];
    gint64 observation_start, observation_next_report;
    gboolean observation_sequence_valid;
    guint32 observation_ssrc, observation_timestamp;
    guint16 observation_sequence;
} p139_rx;

static struct {
    struct {
        guint16 channel;
        gboolean replied;
    } offers[P139_PEER_OFFERS];
    guint16 channel, writing, close_reply, attached_peer_channel;
    unsigned attached_generation;
    gboolean short_revoked;
    guint revision;
    guint16 sequence;
    guint32 timestamp, ssrc;
    gint64 next_tx;
    P139TxFrame frames[P139_TX_FRAMES];
    guint head, count;
    guint packets;
    gint64 last_sent, next_report;
} p139_tx;

static P139Write p139_write;
static guint8 p139_rx_channels[0x8000 / 8];

static gboolean
p139_rx_close_pending(gboolean attached, guint64 generation)
{
    return p139_rx.generation == generation && p139_rx.attached == attached &&
        (p139_rx.channel || p139_rx.closing_channel);
}

static gboolean
p139_peer_close_pending(unsigned generation)
{
    return p139_tx.attached_generation == generation && p139_tx.attached_peer_channel;
}

static gboolean
p139_media_current(gboolean attached, guint64 generation)
{
    if (!p139_ice_ready || !p128_control_open || !pseudotcp_open ||
        pseudotcp_graceful_stop_started)
        return FALSE;
    if (attached)
        return generation && generation == p128_attached_generation &&
            generation == g_r35_session.call_generation &&
            !p128_attached_stopping && !p128_call_ambiguous &&
            p134_current.exit_phase == P136_EXIT_NONE &&
            r42_media_stage == R42_MEDIA_ACTIVE &&
            g_get_monotonic_time() < p128_attached_deadline;
    return generation == preview.generation && preview.stage == PREVIEW_ACTIVE &&
        !preview.stop_requested && g_get_monotonic_time() < preview.hard_deadline;
}

static gboolean
p139_attached_peer_current(void)
{
    return p139_media_current(TRUE, p139_tx.attached_generation) &&
        ((p134_current.answer_phase == ANSWER_MEDIA &&
          g_get_monotonic_time() < p134_current.answer_deadline) ||
         p134_current.answer_phase == ANSWER_BOUND);
}

static gboolean
p139_tx_current(void)
{
    return p139_tx.attached_generation
        ? p139_attached_peer_current() && p134_current.answer_phase == ANSWER_BOUND
        : p139_media_current(FALSE, preview.generation);
}

static void
p139_observation_add(guint *counter, guint amount)
{
    if (*counter >= 1000000000u) return;
    guint room = 1000000000u - *counter;
    *counter += amount > room ? room : amount;
}

static int
p139_observation_offset(gint64 time)
{
    if (!time || time < p139_rx.observation_start) return -1;
    gint64 ms = (time - p139_rx.observation_start) / 1000;
    return (int)(ms > 1000000000LL ? 1000000000LL : ms);
}

static P139RxObservation *
p139_observation_current(void)
{
    if (!p139_rx.attached || !p139_rx.observation_start ||
        !p139_media_current(TRUE, p139_rx.generation))
        return NULL;
    guint phase = p134_current.answer_phase == ANSWER_NONE ? 0u :
        p134_current.answer_phase == ANSWER_BOUND ? 2u : 1u;
    return &p139_rx.observation[phase];
}

/* Observe original RTP before pacing/sequence rejection, only for the
 * negotiated current channel. Unsigned subtraction handles RTP wrap.
 * Do not change any original RX decision or export SSRC/sequence/timestamp. */
static void
p139_observation_ingress(P139RxObservation *o, const guint8 *packet, gint64 now)
{
    if (!o) return;
    if (!o->first_ingress) o->first_ingress = now;
    if (o->last_ingress && now >= o->last_ingress) {
        gint64 gap = now - o->last_ingress;
        if (gap > o->max_gap) o->max_gap = gap;
        if (gap < P139_FRAME_US / 2) p139_observation_add(&o->burst, 1);
    }
    o->last_ingress = now;
    guint32 ssrc, timestamp = ((guint32)packet[12] << 24) |
        ((guint32)packet[13] << 16) | ((guint32)packet[14] << 8) | packet[15];
    memcpy(&ssrc, packet + 16, sizeof(ssrc));
    guint16 seq = r35_read_be16(packet + 10);
    guint16 delta = seq - p139_rx.observation_sequence;
    if (p139_rx.observation_sequence_valid) {
        if (ssrc != p139_rx.observation_ssrc || !delta || delta >= 0x8000u)
            return;
        p139_observation_add(&o->seq_holes, delta - 1u);
        if ((guint32)(timestamp - p139_rx.observation_timestamp) !=
            (guint32)delta * P139_SAMPLES)
            p139_observation_add(&o->ts_mismatch, 1);
    }
    p139_rx.observation_sequence_valid = TRUE;
    p139_rx.observation_ssrc = ssrc;
    p139_rx.observation_sequence = seq;
    p139_rx.observation_timestamp = timestamp;
}

/* Best effort fixed records (< PIPE_BUF); no synchronous logging on each
 * packet and no effect on existing RTP/IPC if an observation is lost. */
static void
p139_observation_report(gint64 now)
{
    if (!p139_rx.attached || !p139_rx.observation_start) return;
    p139_rx.observation_next_report = now + P139_REPORT_US;
    const char *phases[] = {"pre", "pending", "bound"};
    for (guint i = 0; i < sizeof(phases) / sizeof(phases[0]); ++i) {
        const P139RxObservation *o = &p139_rx.observation[i];
        struct pollfd output = { .fd = STDOUT_FILENO, .events = POLLOUT };
        if (poll(&output, 1, 0) <= 0 || !(output.revents & POLLOUT)) return;
        char line[512];
        gint64 gap_ms = o->max_gap / 1000;
        int n = snprintf(line, sizeof(line),
            "P139_AUDIO_RX_DIAG=a%llu %s %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %d %d %d %lld\n",
            (unsigned long long)p139_rx.generation, phases[i],
            o->seen, o->shape, o->stage, o->channel, o->stale, o->rate, o->ssrc,
            o->duplicate, o->reordered, o->accepted, o->ipc_blocked, o->ipc_failed,
            o->ipc_ok, o->seq_holes, o->ts_mismatch, o->burst,
            p139_observation_offset(o->first_ingress), p139_observation_offset(o->first_accept),
            p139_observation_offset(o->first_ipc),
            (long long)(gap_ms > 1000000000LL ? 1000000000LL : gap_ms));
        if (n > 0 && (size_t)n < sizeof(line)) (void)write(STDOUT_FILENO, line, (size_t)n);
    }
}

static void
p139_report_rx_count(void)
{
    printf("P139_AUDIO_RX_COUNT=%c%llu %u\n", p139_rx.attached ? 'a' : 'p',
        (unsigned long long)p139_rx.generation, p139_rx.packets);
    fflush(stdout);
}

static void
p139_report_rx_state(gboolean attached, guint64 generation, P139RxStage stage,
    const char *reason)
{
    printf("P139_AUDIO_STATE=%c%llu %s %s\n", attached ? 'a' : 'p',
        (unsigned long long)generation, stage == AUDIO_RX ? "ready" : "unavailable",
        reason);
    fflush(stdout);
}

static void
p139_rx_state(P139RxStage stage, const char *reason)
{
    if (p139_rx.stage == stage)
        return;
    if (p139_rx.stage == AUDIO_RX && p139_rx.packets)
        p139_report_rx_count();
    p139_rx.stage = stage;
    p139_report_rx_state(p139_rx.attached, p139_rx.generation, stage, reason);
    if (stage == AUDIO_RX || stage == AUDIO_FAILED)
        p139_observation_report(g_get_monotonic_time());
}

static void
p139_report_tx(const char *state)
{
    printf("P139_AUDIO_TX_COUNT=%c%llu %u %u %s\n",
        p139_tx.attached_generation ? 'a' : 'p',
        p139_tx.attached_generation ? (unsigned long long)p139_tx.attached_generation :
            (unsigned long long)preview.generation,
        p139_tx.revision, p139_tx.packets, state);
    fflush(stdout);
}

static void
p139_tx_stopped(const char *reason)
{
    if (p139_tx.last_sent) {
        p139_tx.last_sent = 0;
        p139_report_tx(reason);
    }
}

static void
p139_tx_binding(guint16 channel, const char *reason)
{
    if (p139_tx.channel == channel)
        return;
    p139_tx_stopped(reason);
    p139_tx.channel = channel;
    ++p139_tx.revision;
    p139_tx.count = 0;
    p139_tx.packets = 0;
    p139_tx.next_tx = 0;
    if (channel) {
        p139_tx.sequence = (guint16)g_random_int();
        p139_tx.timestamp = g_random_int();
        p139_tx.ssrc = g_random_int();
    }
    printf("P139_AUDIO_TX=%c%llu %u %u %s\n",
        p139_tx.attached_generation ? 'a' : 'p',
        p139_tx.attached_generation ? (unsigned long long)p139_tx.attached_generation :
            (unsigned long long)preview.generation,
        p139_tx.revision, channel != 0, reason);
    fflush(stdout);
}

static void
p139_peer_stop(const char *reason)
{
    p139_tx_binding(0, reason);
    p139_tx.short_revoked = TRUE;
    p139_tx.writing = 0;
    memset(p139_tx.offers, 0, sizeof(p139_tx.offers));
}

static void
p139_audio_ice_state(NiceComponentState state)
{
    p139_ice_ready = state == NICE_COMPONENT_STATE_READY ||
        state == NICE_COMPONENT_STATE_CONNECTED;
    if (!p139_ice_ready) {
        p139_peer_stop("ice_lost");
        if (p139_rx.stage != AUDIO_IDLE && p139_rx.stage != AUDIO_FAILED)
            p139_rx_state(AUDIO_FAILED, "ice_lost");
    }
}

static void
p139_short_changed(guint16 previous, guint16 channel)
{
    if (previous == channel)
        return;
    p139_tx_binding(0, "peer_binding_changed");
    if (p139_tx.writing == previous)
        p139_tx.writing = 0;
    for (guint i = 0; i < P139_PEER_OFFERS; ++i) {
        if (!channel || p139_tx.offers[i].channel == previous)
            p139_tx.offers[i].channel = 0;
    }
}

static gboolean
p139_audio_control(guint32 request_id, const guint8 *body, guint len)
{
    guint16 word;
    if (request_id != 0)
        return FALSE;
    if (p139_rx.closing_channel &&
        p12_parse_control_response(body, len, 4, p139_rx.closing_channel, FALSE, NULL, &word)) {
        if (p139_write != AUDIO_WRITE_RX_CLOSE && word == 0) {
            p139_rx.closing_channel = 0;
            if (p139_rx.attached)
                p128_attached_terminal();
            else
                preview_try_terminal();
        }
        return TRUE;
    }
    if (p139_rx.stage == AUDIO_OPEN_WAIT &&
        p12_parse_control_response(body, len, 2, p139_rx.channel, FALSE, NULL, &word)) {
        if (word) {
            p139_rx.channel = 0;
            p139_rx_state(AUDIO_FAILED, "peer_rejected");
        } else {
            p139_rx.stage = AUDIO_SHORT_PENDING;
        }
        return TRUE;
    }
    /* P12 records are ordered. Preview uses the scoped capabilities as
     * the barrier for RTPC OPEN. Attached uses the scoped CONNECT ACK.
     * Both need the matching short OPEN and a flushed RTPC response. */
    gboolean attached = p139_tx.attached_generation != 0;
    gboolean offers_allowed = attached ? p139_attached_peer_current() :
        p139_ice_ready && preview.peer_caps_seen && !preview.stop_requested &&
        preview.stage >= PREVIEW_PEER_CAPS && preview.stage <= PREVIEW_ACTIVE;
    if (len < 10 || (!offers_allowed &&
        !(attached && p139_tx.attached_peer_channel && p139_ice_ready)))
        return FALSE;

    guint16 magic = read_le16(body);
    guint16 opcode = read_le16(body + 2);
    if (len == 10 && magic == 0x01efu && opcode == 3 && read_le32(body + 4) == 2) {
        guint16 channel = read_le16(body + 8);
        if (!channel)
            return FALSE;
        gboolean matched = attached ? channel == p139_tx.attached_peer_channel :
            channel == preview.peer_short_channel;
        if (matched) {
            if (attached) {
                if (p134_current.generation == p139_tx.attached_generation &&
                    p134_current.short_channel == channel)
                    p134_current.short_channel = 0;
            } else {
                preview.peer_short_channel = 0;
            }
            p139_short_changed(channel, 0);
        }
        for (guint i = 0; i < P139_PEER_OFFERS; ++i) {
            if (p139_tx.offers[i].channel == channel) {
                matched = matched || !attached;
                p139_tx.offers[i].channel = 0;
            }
        }
        if (p139_tx.writing == channel)
            p139_tx.writing = 0;
        if (matched)
            p139_tx.close_reply = channel;
        return matched;
    }
    if (len != 15 || magic != 0xabcdu || opcode != 1 || read_le32(body + 4) != 7 ||
        memcmp(body + 8, "RTPC", 4) || body[14] != 1)
        return FALSE;
    guint16 channel = read_le16(body + 12);
    if (!offers_allowed || !channel || (attached ? channel == p128_attached_channel :
        channel == preview.channel) || channel == p139_rx.channel ||
        channel == p139_rx.closing_channel || channel == v4_ctpp_channel_id ||
        channel == p139_tx.channel)
        return TRUE;
    guint free_slot = P139_PEER_OFFERS;
    for (guint i = 0; i < P139_PEER_OFFERS; ++i) {
        if (p139_tx.offers[i].channel == channel)
            return TRUE;
        if (!p139_tx.offers[i].channel && free_slot == P139_PEER_OFFERS)
            free_slot = i;
    }
    if (free_slot < P139_PEER_OFFERS) {
        p139_tx.offers[free_slot].channel = channel;
        p139_tx.offers[free_slot].replied = FALSE;
    }
    return TRUE;
}

static void
p139_audio_tx_completed(void)
{
    switch (p139_write) {
    case AUDIO_WRITE_RX_OPEN:
        if (p139_rx.stage == AUDIO_OPEN_WRITING)
            p139_rx.stage = AUDIO_OPEN_WAIT;
        break;
    case AUDIO_WRITE_SHORT:
    case AUDIO_WRITE_STOP:
        if (p139_rx.attached && p139_rx.generation == g_r35_session.call_generation) {
            g_r35_session.call_sequence = (guint8)(g_r35_session.call_sequence + 1u);
            if (p128_attached_stopping)
                p128_attached_sequence = g_r35_session.call_sequence;
        } else if (!p139_rx.attached && p139_rx.generation == preview.generation) {
            ++preview.sequence;
        }
        if (p139_rx.stage == AUDIO_SHORT_WRITING)
            p139_rx_state(AUDIO_RX, "bound");
        break;
    case AUDIO_WRITE_PEER_CLOSE:
        if (p139_tx.attached_generation && p139_tx.close_reply == p139_tx.attached_peer_channel) {
            p139_tx.attached_peer_channel = 0;
            p128_attached_terminal();
        }
        p139_tx.close_reply = 0;
        break;
    case AUDIO_WRITE_REPLY:
        for (guint i = 0; i < P139_PEER_OFFERS; ++i) {
            if (p139_tx.writing && p139_tx.offers[i].channel == p139_tx.writing) {
                p139_tx.offers[i].replied = TRUE;
                break;
            }
        }
        p139_tx.writing = 0;
        break;
    default:
        break;
    }
    p139_write = AUDIO_WRITE_NONE;
}

static gboolean
p139_queue(guint16 channel, const guint8 *body, guint len, P139Write kind)
{
    if (!p12_queue_vip_frame(channel, body, len, P12_TX_P139_AUDIO))
        return FALSE;
    p139_write = kind;
    return p12_flush_tx();
}

/* P139 short MEDIAREQ bodies are 10 bytes; r45_build_packet only carries
 * 8-byte capabilities, so audio short frames need the padded CTPP layout. */
static gboolean
p139_build_packet(guint8 *out, unsigned *out_len, guint8 flags,
    guint16 connection, guint8 sequence, guint8 ack,
    const guint8 *inner, unsigned inner_len,
    const guint8 *source, const guint8 *dest)
{
    unsigned padded = (inner_len + 3u) & ~3u;
    unsigned trailer = 8u + padded;
    unsigned length = trailer + 4u + 20u;
    if (inner_len > 26u || length > R35_CALL_BOUND_PACKET_LEN)
        return FALSE;
    memset(out, 0, length);
    out[0] = flags;
    out[1] = R35_CTP_VERSION;
    r35_write_be16(out + 2, connection);
    out[4] = sequence;
    out[5] = ack;
    r35_write_be16(out + 6, (guint16)inner_len);
    memcpy(out + 8, inner, inner_len);
    memset(out + trailer, 0xff, 4);
    memcpy(out + trailer + 4, source, R35_CTP_LOGADDR_LEN);
    memcpy(out + trailer + 14, dest, R35_CTP_LOGADDR_LEN);
    *out_len = length;
    return TRUE;
}

static void
p139_audio_drive(gint64 now)
{
    gboolean rx_current = p139_media_current(p139_rx.attached, p139_rx.generation);
    if (rx_current && p139_rx.attached && p139_rx.stage == AUDIO_RX &&
        now >= p139_rx.observation_next_report)
        p139_observation_report(now);
    if (!p139_tx_current()) {
        p139_tx.count = 0;
        if (p139_tx.attached_generation)
            p139_tx_binding(0, "media_ended");
    }
    if (p12_tx_pending || !pseudotcp_open || pseudotcp_graceful_stop_started ||
        p12_stage != P12_STAGE_V4_LISTEN_RING)
        return;
    if (!rx_current && p139_rx.stage == AUDIO_RX) {
        p139_rx_state(AUDIO_FAILED, "media_ended");
        gboolean scoped = p139_rx.attached
            ? p139_rx.generation == g_r35_session.call_generation &&
              p139_rx.generation == p128_attached_generation &&
              !p134_current.release_seen && p134_current.exit_phase < P136_EXIT_WRITING
            : p139_rx.generation == preview.generation &&
              !preview.released && preview.stage == PREVIEW_ACTIVE;
        if (scoped && p139_ice_ready) {
            guint8 body[10] = {0, 0x11, 0x98, 2}, packet[R35_CALL_BOUND_PACKET_LEN];
            unsigned length;
            write_le16(body + 8, p139_rx.channel);
            if (p139_build_packet(packet, &length, R35_CTP_FLAG_DATA,
                    p139_rx.attached ? g_r35_session.call_ctp_connection : preview.connection,
                    p139_rx.attached ? g_r35_session.call_sequence : preview.sequence,
                    p139_rx.attached ? g_r35_session.call_ack : preview.ack, body, sizeof(body),
                    p139_rx.attached ? g_r35_session.source_logical : preview_local,
                    p139_rx.attached ? g_r35_session.dest_logical : preview_peer))
                (void)p139_queue(v4_ctpp_channel_id, packet, length, AUDIO_WRITE_STOP);
            return;
        }
    }
    if (p139_rx.channel && (!rx_current || p139_rx.stage == AUDIO_FAILED ||
        (p139_rx.stage != AUDIO_RX && now >= p139_rx.deadline))) {
        guint16 channel = p139_rx.channel;
        p139_rx.channel = 0;
        p139_rx.closing_channel = channel;
        p139_rx_state(AUDIO_FAILED, rx_current ? "open_timeout" : "media_ended");
        p139_write = AUDIO_WRITE_RX_CLOSE;
        if (!p12_queue_close_channel(channel, P12_TX_P139_AUDIO))
            p139_write = AUDIO_WRITE_NONE;
        return;
    }
    if (p139_rx.stage == AUDIO_REQUESTED && now >= p139_rx.deadline)
        p139_rx_state(AUDIO_FAILED, "open_timeout");
    if (rx_current && p139_rx.stage == AUDIO_REQUESTED) {
        guint8 body[15] = {0xcd, 0xab, 1, 0, 7, 0, 0, 0, 'R', 'T', 'P', 'C'};
        p139_rx.channel = p128_allocate_channel();
        if (p139_rx.channel == preview.peer_short_channel)
            p139_rx.channel = p128_allocate_channel();
        if (p139_rx.channel)
            p139_rx_channels[p139_rx.channel / 8] |= 1u << (p139_rx.channel % 8);
        write_le16(body + 12, p139_rx.channel);
        body[14] = 1;
        p139_rx.stage = AUDIO_OPEN_WRITING;
        if (!p139_rx.channel ||
            !p139_queue(0, body, sizeof(body), AUDIO_WRITE_RX_OPEN))
            p139_rx_state(AUDIO_FAILED, "open_failed");
        return;
    }
    if (rx_current && p139_rx.stage == AUDIO_SHORT_PENDING &&
        (p139_rx.attached
            ? !p139_answer_waiting() && !p128_attached_refresh_deadline && !p134_current.pending_count &&
              !p134_current.empty_pending && v4_door_stage == V4_DOOR_IDLE
            : !preview.refresh_pending && !preview.control_ack_pending &&
              !preview.empty_data_ack_pending && !preview_door_waiting)) {
        guint8 body[10] = {0, 0x11, 0x18, 2}, packet[R35_CALL_BOUND_PACKET_LEN];
        unsigned length;
        write_le16(body + 8, p139_rx.channel);
        p139_rx.stage = AUDIO_SHORT_WRITING;
        if (!p139_build_packet(packet, &length, R35_CTP_FLAG_DATA,
                p139_rx.attached ? g_r35_session.call_ctp_connection : preview.connection,
                p139_rx.attached ? g_r35_session.call_sequence : preview.sequence,
                p139_rx.attached ? g_r35_session.call_ack : preview.ack, body, sizeof(body),
                p139_rx.attached ? g_r35_session.source_logical : preview_local,
                p139_rx.attached ? g_r35_session.dest_logical : preview_peer) ||
            !p139_queue(v4_ctpp_channel_id, packet, length, AUDIO_WRITE_SHORT))
            p139_rx_state(AUDIO_FAILED, "open_failed");
        return;
    }
    gboolean attached = p139_tx.attached_generation != 0;
    if (!p139_ice_ready)
        return;
    if (!attached && (preview.stop_requested || !preview.peer_caps_seen ||
        preview.stage < PREVIEW_PEER_CAPS || preview.stage > PREVIEW_ACTIVE ||
        preview.control_ack_pending || preview.empty_data_ack_pending))
        return;
    if (p139_tx.close_reply) {
        guint8 reply[12] = {0xef, 1, 4, 0, 4, 0, 0, 0};
        write_le16(reply + 8, p139_tx.close_reply);
        if (!p139_queue(0, reply, sizeof(reply), AUDIO_WRITE_PEER_CLOSE))
            p139_tx.close_reply = 0;
        return;
    }
    if (attached && (!p139_attached_peer_current() ||
        p134_current.pending_count || p134_current.empty_pending))
        return;
    guint16 short_channel = attached ? p134_current.short_channel : preview.peer_short_channel;
    for (guint i = 0; i < P139_PEER_OFFERS; ++i) {
        guint16 channel = p139_tx.offers[i].channel;
        if (!channel || (attached ? channel != short_channel ||
            (p139_tx.attached_peer_channel && channel != p139_tx.attached_peer_channel) :
            channel == preview.channel) || channel == p139_rx.channel ||
            channel == p139_rx.closing_channel)
            continue;
        if (p139_tx.offers[i].replied) {
            if (!p139_tx.short_revoked && channel == short_channel &&
                channel != p139_tx.channel) {
                if (attached && p134_current.answer_phase == ANSWER_MEDIA) {
                    p134_current.answer_phase = ANSWER_BOUND;
                    p136_call_deadline = 0;
                    printf("P139_CALL_BOUND=%u\n", p134_current.generation);
                    fflush(stdout);
                }
                p139_tx_binding(channel, "bound");
                p139_tx.offers[i].channel = 0;
            }
            continue;
        }
        if (channel == p139_tx.channel) {
            p139_tx.offers[i].channel = 0;
            continue;
        }
        guint8 reply[12] = {0xcd, 0xab, 2, 0, 4, 0, 0, 0};
        write_le16(reply + 8, channel);
        p139_tx.writing = channel;
        if (attached)
            p139_tx.attached_peer_channel = channel;
        if (!p139_queue(0, reply, sizeof(reply), AUDIO_WRITE_REPLY))
            p139_tx.offers[i].channel = 0;
        return;
    }
}

static void
p139_pop_tx_frame(void)
{
    p139_tx.head = (p139_tx.head + 1) % P139_TX_FRAMES;
    --p139_tx.count;
}

static void
p139_send_audio(gint64 now)
{
    if (!p139_tx_current()) {
        p139_tx.count = 0;
        p139_tx_stopped("media_ended");
        return;
    }
    if (p139_tx.last_sent && now - p139_tx.last_sent >= P139_TX_IDLE_US)
        p139_tx_stopped("no_frames");
    while (p139_tx.count && now >= p139_tx.frames[p139_tx.head].expires)
        p139_pop_tx_frame();
    if (!p139_tx.count || now < p139_tx.next_tx)
        return;

    guint8 packet[20 + P139_SAMPLES] = {0, 6};
    write_le16(packet + 2, 12 + P139_SAMPLES);
    write_le16(packet + 4, p139_tx.channel);
    packet[8] = 0x80;
    packet[9] = 8;
    r35_write_be16(packet + 10, p139_tx.sequence);
    guint32 timestamp = htonl(p139_tx.timestamp), ssrc = htonl(p139_tx.ssrc);
    memcpy(packet + 12, &timestamp, sizeof(timestamp));
    memcpy(packet + 16, &ssrc, sizeof(ssrc));
    memcpy(packet + 20, p139_tx.frames[p139_tx.head].data, P139_SAMPLES);
    p139_pop_tx_frame();
    /* Keep the 20 ms phase despite polling jitter. After a longer gap,
     * start a new phase, and always leave spacing before the next packet. */
    if (!p139_tx.next_tx || now - p139_tx.next_tx >= P139_FRAME_US)
        p139_tx.next_tx = now;
    else if (now - p139_tx.next_tx > P139_FRAME_US / 2)
        p139_tx.next_tx = now - P139_FRAME_US / 2;
    p139_tx.next_tx += P139_FRAME_US;
    /* The selected ICE component owns datagram egress. This is the only
     * media wrapper; the PseudoTCP writer is reserved for VIP control. */
    if (nice_agent_send(agent, stream_id, 1, sizeof(packet), (const gchar *)packet) !=
            (gint)sizeof(packet)) {
        p139_peer_stop("send_failed");
        return;
    }
    ++p139_tx.sequence;
    p139_tx.timestamp += P139_SAMPLES;
    gboolean starting = !p139_tx.last_sent;
    p139_tx.last_sent = now;
    ++p139_tx.packets;
    if (starting || now >= p139_tx.next_report) {
        p139_report_tx(starting ? "started" : "sending");
        p139_tx.next_report = now + P139_REPORT_US;
    }
}

static gboolean
p139_receive_audio(const guint8 *packet, guint len)
{
    if (len < 20u || read_le16(packet + 2) + 8u != len ||
        (packet[8] & 0xc0u) != 0x80u || (packet[9] & 0x7fu) != 8u)
        return FALSE;
    guint16 channel = read_le16(packet + 4);
    gboolean allocated = channel < 0x8000u &&
        (p139_rx_channels[channel / 8] & (1u << (channel % 8)));
    if (!allocated && !p139_rx_close_pending(p139_rx.attached, p139_rx.generation) &&
        !p139_media_current(p139_rx.attached, p139_rx.generation))
        return FALSE;
    /* Negotiated conversation audio is separate from legacy loopback outputs. */
    P139RxObservation *o = p139_observation_current();
    if (o) p139_observation_add(&o->seen, 1);
    if (len != 20 + P139_SAMPLES || packet[0] != 0 || packet[1] != 6 ||
        packet[6] || packet[7] || packet[8] != 0x80 ||
        p139_rx.stage != AUDIO_RX || channel != p139_rx.channel ||
        !p139_media_current(p139_rx.attached, p139_rx.generation)) {
        if (o) {
            if (len != 20 + P139_SAMPLES || packet[0] != 0 || packet[1] != 6 ||
                packet[6] || packet[7] || packet[8] != 0x80)
                p139_observation_add(&o->shape, 1);
            else if (p139_rx.stage != AUDIO_RX) p139_observation_add(&o->stage, 1);
            else if (channel != p139_rx.channel) p139_observation_add(&o->channel, 1);
            else p139_observation_add(&o->stale, 1);
        }
        return TRUE;
    }
    gint64 now = g_get_monotonic_time();
    p139_observation_ingress(o, packet, now);
    guint32 ssrc;
    memcpy(&ssrc, packet + 16, sizeof(ssrc));
    guint16 sequence = r35_read_be16(packet + 10);
    guint16 delta = sequence - p139_rx.sequence;
    if (p139_rx.received && (p139_rx.ssrc != ssrc || !delta || delta >= 0x8000u)) {
        if (o) {
            if (p139_rx.ssrc != ssrc) p139_observation_add(&o->ssrc, 1);
            else if (!delta) p139_observation_add(&o->duplicate, 1);
            else p139_observation_add(&o->reordered, 1);
        }
        return TRUE;
    }
    /* A valid 20 ms RTP stream may arrive in bursts. Allow six immediately
     * available frames, while retaining the former 100 frames/s sustained
     * ceiling. Invalid/duplicate/reordered packets do not spend credit. */
    const gint64 capacity = P139_RX_BURST_FRAMES * P139_RX_CREDIT_US;
    if (!p139_rx.received) {
        p139_rx.rx_credit_us = capacity;
        p139_rx.rx_refill_at = now;
    } else if (now > p139_rx.rx_refill_at) {
        gint64 elapsed = now - p139_rx.rx_refill_at;
        if (elapsed > capacity) elapsed = capacity;
        p139_rx.rx_credit_us += elapsed;
        if (p139_rx.rx_credit_us > capacity) p139_rx.rx_credit_us = capacity;
        p139_rx.rx_refill_at = now;
    }
    if (p139_rx.rx_credit_us < P139_RX_CREDIT_US) {
        if (o) p139_observation_add(&o->rate, 1);
        return TRUE;
    }
    p139_rx.rx_credit_us -= P139_RX_CREDIT_US;
    p139_rx.received = TRUE;
    p139_rx.ssrc = ssrc;
    p139_rx.sequence = sequence;
    ++p139_rx.packets;
    if (o) {
        p139_observation_add(&o->accepted, 1);
        if (!o->first_accept) o->first_accept = now;
    }
    struct pollfd output = { .fd = STDOUT_FILENO, .events = POLLOUT };
    if (poll(&output, 1, 0) <= 0 || !(output.revents & POLLOUT)) {
        if (o) p139_observation_add(&o->ipc_blocked, 1);
        return TRUE;
    }
    char line[384];
    int prefix = snprintf(line, sizeof(line), "P139_AUDIO_RX=%c%llu ",
        p139_rx.attached ? 'a' : 'p', (unsigned long long)p139_rx.generation);
    for (guint i = 0; i < P139_SAMPLES; ++i) {
        guint8 value = packet[20 + i];
        line[prefix + 2 * i] = p139_hex[value >> 4];
        line[prefix + 2 * i + 1] = p139_hex[value & 15];
    }
    /* Retain the RTP sample clock with the decoded RX record. The Python
     * consumer still accepts legacy records; the browser wire format is unchanged. */
    guint32 timestamp = ((guint32)packet[12] << 24) | ((guint32)packet[13] << 16) |
        ((guint32)packet[14] << 8) | packet[15];
    int suffix = snprintf(line + prefix + P139_SAMPLES * 2,
        sizeof(line) - prefix - P139_SAMPLES * 2, " %u\n", timestamp);
    int line_len = prefix + P139_SAMPLES * 2 + suffix;
    /* This fixed record fits within PIPE_BUF and stdout has a single writer. */
    ssize_t written = write(STDOUT_FILENO, line, line_len);
    if (o) {
        if (written == line_len) {
            p139_observation_add(&o->ipc_ok, 1);
            if (!o->first_ipc) o->first_ipc = now;
        } else p139_observation_add(&o->ipc_failed, 1);
    }
    if (now >= p139_rx.next_report) {
        p139_report_rx_count();
        p139_rx.next_report = now + P139_REPORT_US;
    }
    return TRUE;
}

static void
preview_report(const char *state, guint64 generation)
{
    printf("P128_PREVIEW=%llu %s\n", (unsigned long long)generation, state);
    fflush(stdout);
}

static gboolean
p470_preview_preopen(PreviewStage stage)
{
    return stage >= PREVIEW_INVITE && stage <= PREVIEW_MEDIA_OPEN;
}

static const char *
p470_step_name(PreviewStage stage)
{
    switch (stage) {
    case PREVIEW_INVITE: return "INVITE";
    case PREVIEW_PEER_CAPS: return "PEER_CAPS";
    case PREVIEW_PEER_ACK: return "PEER_ACK";
    case PREVIEW_RTPC_OPEN: return "RTPC_OPEN";
    case PREVIEW_RTPC_REPLY: return "RTPC_REPLY";
    case PREVIEW_MEDIA_OPEN: return "MEDIA_OPEN";
    default: return "NONE";
    }
}

static guint
p470_elapsed_ms(gint64 now, gint64 start)
{
    gint64 elapsed = now >= start ? (now - start) / 1000 : 0;
    return elapsed > 600000 ? 600000u : (guint)elapsed;
}

static void
p470_step_received(gboolean accepted, const char *category)
{
    if (!p470_preview_preopen(preview.stage))
        return;
    if (accepted) {
        preview.step_diag.accepted = category;
        if (preview.step_diag.accepted_count < 255u)
            ++preview.step_diag.accepted_count;
        preview.step_diag.last_valid_rx = g_get_monotonic_time();
        preview.step_diag.valid_rx_seen = TRUE;
    } else {
        preview.step_diag.rejected = category;
        if (preview.step_diag.rejected_count < 255u)
            ++preview.step_diag.rejected_count;
    }
}

static void
p470_report_step_deadline(gint64 now)
{
    if (!p470_preview_preopen(preview.stage))
        return;
    const char *pending = !p12_tx_pending ? "NONE" :
        p12_tx_kind == P12_TX_PREVIEW ? "PREVIEW" :
        p12_tx_kind == P12_TX_PREVIEW_CONTROL_ACK ? "CONTROL_ACK" : "OTHER";
    const char *progress = !p12_tx_pending ? "NONE" :
        p12_tx_offset ? "PARTIAL" : "ZERO";
    printf("P470_PREVIEW_STEP=%llu %s %u %u %s %s %s %s %u %s %u %d\n",
        (unsigned long long)preview.generation, p470_step_name(preview.stage),
        p470_elapsed_ms(now, preview.step_diag.stage_at),
        p470_elapsed_ms(now, preview.step_diag.started_at),
        preview.step_diag.write_state ? preview.step_diag.write_state : "NONE",
        pending, progress,
        preview.step_diag.accepted ? preview.step_diag.accepted : "NONE",
        preview.step_diag.accepted_count,
        preview.step_diag.rejected ? preview.step_diag.rejected : "NONE",
        preview.step_diag.rejected_count,
        preview.step_diag.valid_rx_seen ?
            (int)p470_elapsed_ms(now, preview.step_diag.last_valid_rx) : -1);
    fflush(stdout);
}

static void
preview_set_stage(PreviewStage stage)
{
    gint64 now = g_get_monotonic_time();
    preview.stage = stage;
    preview.deadline = now + (gint64)P12_STEP_TIMEOUT_SECONDS * G_USEC_PER_SEC;
    if (p470_preview_preopen(stage)) {
        preview.step_diag.stage_at = now;
        preview.step_diag.write_state = "NONE";
        preview.step_diag.accepted = preview.step_diag.rejected = "NONE";
        preview.step_diag.accepted_count = preview.step_diag.rejected_count = 0;
    }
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
    p139_tx_binding(0, "transport_error");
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
    if (!p12_queue_vip_frame(channel, body, len, P12_TX_PREVIEW)) {
        preview_uncertain("QUEUE_WRITE");
        return FALSE;
    }
    if (p470_preview_preopen(preview.stage))
        preview.step_diag.write_state = "QUEUED";
    if (!p12_flush_tx()) {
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

/* Entrance Door in a current native preview. The action/roles use the
 * historical P122/R66 active-video contract. Only this owner's CTP envelope
 * and existing registered writer are used; there is no standalone fallback.
 * A completed write is local TX evidence, never a proof of physical opening. */
static guint64 preview_door_generation;
static guint16 preview_door_connection, preview_door_channel;
static guint8 preview_door_sequence;
static gint64 preview_door_settle_until;
static gboolean
preview_door_context(void)
{
    return preview.stage != PREVIEW_IDLE;
}

static gboolean
preview_door_ready(void)
{
    gint64 now = g_get_monotonic_time();
    return preview.generation &&
        v4_door_requested_preview_generation == preview.generation &&
        preview.stage == PREVIEW_ACTIVE &&
        p128_reserved && p128_control_open && p128_preview_rtp &&
        preview.opened && preview.media_sent &&
        preview.peer_caps_seen && preview.local_caps_acked &&
        preview.connection && preview.channel && v4_ctpp_channel_id &&
        !preview.stop_requested && !preview.released &&
        !preview.peer_release_pending && !preview.refresh_pending &&
        !preview.keepalive_writing && !preview.control_ack_pending &&
        !preview.empty_data_ack_pending && now < preview.hard_deadline &&
        !p128_attached_generation && !p128_call_ambiguous &&
        !r35_call_ready(&g_r35_session) &&
        g_r54_tx_state == R54_TX_STATE_IDLE &&
        v4_registered && v4_listener_ready && pseudotcp_open &&
        !pseudotcp_graceful_stop_started &&
        p12_stage == P12_STAGE_V4_LISTEN_RING &&
        v4_door_stage == V4_DOOR_SENDING && !p12_tx_pending &&
        !preview_door_generation && !preview_door_waiting;
}

static gboolean
preview_door_serialize(guint8 out[R66_CALL_TIME_DOOR_PACKET_LEN])
{
    if (!out || !preview_door_ready() ||
        v4_door_target != V4_DOOR_TARGET_ENTRANCE)
        return FALSE;
    memset(out, 0, R66_CALL_TIME_DOOR_PACKET_LEN);
    preview_header(out, R35_CTP_FLAG_DATA, R66_CALL_TIME_DOOR_INNER_LEN);
    r35_write_be16(out + 8, R66_CALL_TIME_DOOR_OPCODE);
    memcpy(out + 10, preview_peer, 10);
    out[20] = R66_CALL_TIME_DOOR_RELAY_ENTRANCE;
    memset(out + 24, 0xff, 4);
    memcpy(out + 28, preview_local, 10);
    r66_write_padded_ascii(out + 38, V4_APT_ADDRESS, 10);
    return TRUE;
}

static void
preview_door_reset(void)
{
    preview_door_generation = 0;
    preview_door_connection = 0;
    preview_door_channel = 0;
    preview_door_sequence = 0;
    preview_door_settle_until = 0;
    preview_door_waiting = FALSE;
}

static gboolean
preview_door_queue(void)
{
    guint8 packet[R66_CALL_TIME_DOOR_PACKET_LEN];
    if (!preview_door_serialize(packet))
        return FALSE;
    preview_door_generation = preview.generation;
    preview_door_connection = preview.connection;
    preview_door_channel = v4_ctpp_channel_id;
    preview_door_sequence = preview.sequence;
    gboolean queued = p12_queue_vip_frame(v4_ctpp_channel_id, packet,
        sizeof(packet), P12_TX_PREVIEW_DOOR);
    memset(packet, 0, sizeof(packet));
    if (!queued) {
        preview_door_reset();
        return FALSE;
    }
    v4_door_send_started = TRUE;
    printf("V4_DOOR_PATH=PREVIEW_TIME_SINGLE\n");
    printf("V4_PREVIEW_TIME_DOOR_QUEUED=true\n");
    fflush(stdout);
    return p12_flush_tx();
}

static void
preview_door_emit_settle_result(void)
{
    preview_door_reset();
    printf("V4_DOOR_DOOR_SPECIFIC_ACK_PROVEN=false\n");
    v4_door_emit_result("UNKNOWN_OUTCOME");
    v4_door_reset();
}

static gboolean
preview_door_tx_completed(void)
{
    gboolean same_owner = preview_door_generation &&
        preview.generation == preview_door_generation &&
        preview.connection == preview_door_connection &&
        v4_ctpp_channel_id == preview_door_channel &&
        preview.sequence == preview_door_sequence &&
        preview.stage == PREVIEW_ACTIVE && !preview.stop_requested &&
        !preview.released && !preview.peer_release_pending && p128_reserved &&
        !p128_attached_generation && !p128_call_ambiguous &&
        !r35_call_ready(&g_r35_session);
    v4_door_writes_sent = 1;
    printf("V4_PREVIEW_TIME_DOOR_SENT=true\n");
    printf("PREVIEW_TIME_DOOR_SEQUENCE_COMMITTED=%s\n", same_owner ? "true" : "false");
    if (!same_owner) {
        printf("PREVIEW_TIME_DOOR_STALE_GENERATION=true\n");
        preview_door_emit_settle_result();
        /* An uncertain sequence must never continue on the same writer. */
        return FALSE;
    }
    ++preview.sequence;
    preview_door_waiting = TRUE;
    preview_door_settle_until = g_get_monotonic_time() +
        (gint64)V4_DOOR_SETTLE_MS * 1000;
    v4_door_stage = V4_DOOR_WAIT_SETTLE;
    v4_door_set_deadline();
    fflush(stdout);
    return TRUE;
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
    p139_tx_binding(0, "media_ended");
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
    if (p470_preview_preopen(preview.stage))
        preview.step_diag.write_state = "FLUSHED";

    switch (preview.stage) {
    case PREVIEW_PEER_ACK:
        preview_set_stage(PREVIEW_RTPC_OPEN);
        return;
    case PREVIEW_RTPC_OPEN:
        preview_set_stage(PREVIEW_RTPC_REPLY);
        /* This wait is entered only after the actual RTPC write flushed. */
        preview.step_diag.write_state = "FLUSHED";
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
        p139_rx_close_pending(FALSE, preview.generation) ||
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
    if (preview.stage != PREVIEW_PEER_CAPS || preview.stop_requested)
        return;
    if (p12_tx_pending && p12_tx_kind == P12_TX_PREVIEW) {
        p470_step_received(FALSE, "WRITE_PENDING");
        return;
    }
    if (view->acknowledgement != preview.sequence) {
        p470_step_received(FALSE, "ACK_MISMATCH");
        return;
    }

    p470_step_received(TRUE, "LOCAL_CAPS_ACK");
    preview.local_caps_acked = TRUE;
    if (preview.peer_caps_seen)
        preview_set_stage(PREVIEW_PEER_ACK);
}

static gboolean
preview_receive_control(const R35CtpEnvelopeView *view)
{
    if (!preview.peer_caps_seen)
        return FALSE;

    const guint8 *body = view->inner_body;
    guint len = view->inner_len;
    gboolean short_request = len == 10 && r35_read_be16(body) == 0x0011u;
    /* A final short media STOP can carry FIN. It revokes audio only. */
    if (view->flags != R35_CTP_FLAG_DATA &&
        !(view->flags == (R35_CTP_FLAG_DATA | R37_CTP_FLAG_FIN) &&
          short_request && body[2] == 0x98))
        return FALSE;
    if (len == 0) {
        if (view->sequence != preview.ack) {
            p470_step_received(FALSE, "CONTROL_MISMATCH");
            return TRUE;
        }
        p470_step_received(TRUE, "CONTROL");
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
    if (!connect && !short_request && !p139_voice_status(body, len))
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
            guint16 previous = preview.peer_short_channel;
            guint16 channel = read_le16(body + 8);
            if (body[2] == 0x18 && channel &&
                (channel == p139_rx.channel || channel == p139_rx.closing_channel))
                goto reject;
            gboolean valid = p139_receive_short_request(body, &preview.peer_short_channel,
                preview.channel);
            if (body[2] == 0x98 && body[3] == 2 && !read_le32(body + 4)) {
                /* A scoped but conflicting STOP also revokes the TX gate. */
                p139_peer_stop("peer_stop");
            }
            if (!valid)
                goto reject;
            if (body[2] == 0x18)
                p139_tx.short_revoked = !p139_ice_ready;
            p139_short_changed(previous, preview.peer_short_channel);
        }
        preview.ack = (guint8)(view->sequence + 1u);
        preview.control_ack_valid = TRUE;
        preview.control_ack_sequence = view->sequence;
        preview.control_body_len = len;
        memcpy(preview.control_body, body, len);
    }

    p470_step_received(TRUE, "CONTROL");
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
    p470_step_received(FALSE, "CONTROL_MISMATCH");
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
            p470_step_received(TRUE, word != 0 ? "RTPC_OPEN_REJECT" : "RTPC_OPEN_OK");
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

    if (request_id != v4_ctpp_channel_id) {
        /* Other channels are not evidence of this preview. A control response
         * during RTPC_REPLY is relevant only as a rejected match. */
        if (request_id == 0 && preview.stage == PREVIEW_RTPC_REPLY)
            p470_step_received(FALSE, "RTPC_MISMATCH");
        return FALSE;
    }
    gboolean awaiting_release = preview.stage == PREVIEW_RELEASE &&
        preview.release_sent && !preview.released;
    R35CtpEnvelopeView view;
    if (!r35_parse_ctp_envelope(body, len, &view)) {
        p470_step_received(FALSE, "BAD_ENVELOPE");
        if (awaiting_release)
            preview.release_bad_envelope = TRUE;
        return FALSE;
    }
    if ((view.flags & R35_CTP_FLAG_SYN_MASK) ||
        view.connection != (preview.connection ^ 0x8000u) ||
        memcmp(view.source_raw, preview_peer, sizeof(preview_peer)) != 0 ||
        memcmp(view.dest_raw, preview_local, sizeof(preview_local)) != 0) {
        p470_step_received(FALSE, "OTHER_SCOPE");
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
            p470_step_received(FALSE, "CONTROL_MISMATCH");
            if (preview.peer_release_seen && view.sequence == preview.peer_release_sequence &&
                view.flags == preview.peer_release_flags && opcode == preview.peer_release_opcode &&
                preview.ack == (guint8)(view.sequence + 1u))
                preview.peer_release_pending = TRUE;
            return TRUE;
        }
        p470_step_received(TRUE, "PEER_RELEASE");
        gboolean first_peer_release = !preview.peer_release_seen;
        preview.peer_release_seen = TRUE;
        preview.peer_release_sequence = view.sequence;
        preview.peer_release_flags = view.flags;
        preview.peer_release_opcode = opcode;
        preview.ack = (guint8)(view.sequence + 1u);
        preview.released = TRUE;
        preview.peer_release_pending = TRUE;
        const char *shape = view.flags == R35_CTP_FLAG_DATA ? "SCOPED_DATA" :
            view.flags == R37_CTP_FLAG_FIN ? "SCOPED_FIN" : "SCOPED_DATA_FIN";
        const char *length = view.inner_len == 2 ? "TWO" :
            view.inner_len == 3 ? "THREE" : "LONG";
        const char *reason = view.inner_len == 2 ? "ABSENT" :
            view.inner_len > 3 ? "EXTENDED" : view.inner_body[2] == 0 ? "ZERO" : "OTHER";
        if (first_peer_release)
            preview_note_terminal("PEER_RELEASE", shape, length, reason);
        preview_stop("PEER_RELEASE");
        return TRUE;
    }

    if (view.flags == 0 && view.inner_len == 0) {
        if (preview.stage == PREVIEW_INVITE && !preview.stop_requested &&
            !p12_tx_pending && view.acknowledgement == preview.sequence) {
            p470_step_received(TRUE, "INVITE_ACK");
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
        } else if (p470_preview_preopen(preview.stage)) {
            p470_step_received(FALSE, p12_tx_pending ? "WRITE_PENDING" : "ACK_MISMATCH");
        }
        return TRUE;
    }

    unsigned capability;
    if (preview.stage == PREVIEW_PEER_CAPS && !preview.stop_requested &&
        view.flags == R35_CTP_FLAG_DATA && view.sequence == preview.ack &&
        !preview.peer_caps_seen && r53_peer_capability_word(&view, &capability) &&
        (capability & R36_CAP_VIDEO_REQUEST_BIT)) {
        p470_step_received(TRUE, "PEER_CAPS");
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
    } else if (p470_preview_preopen(preview.stage)) {
        p470_step_received(FALSE, preview.stage == PREVIEW_PEER_CAPS ?
            "CAPABILITY_MISMATCH" : "UNEXPECTED_SCOPED");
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
            /* Observe the precise stage before changing it to UNCERTAIN.
             * Recovery eligibility is a separate state-machine fact, not a
             * telemetry value: no previous cause, no OPEN, no stop intent. */
            p470_report_step_deadline(now);
            gboolean preopen = p470_preview_preopen(preview.stage) &&
                !preview.terminal_cause && !preview.stop_requested &&
                !preview.media_sent && !preview.opened && !p128_preview_first_rtp;
            /* Late writable callbacks can drain this frame after UNCERTAIN,
             * where preview_tx_completed no longer records MEDIA_OPEN.
             * The deadline's pending-write evidence must never disappear. */
            preview.recovery_pending_at_timeout = preopen &&
                (p12_tx_pending || p12_tx_kind != P12_TX_NONE);
            preview.recovery_preopen_timeout = preopen && !preview.recovery_pending_at_timeout;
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
        if (!preview_door_waiting && !preview.refresh_pending && now >= preview.refresh_at) {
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

    memset(&p139_tx, 0, sizeof(p139_tx));
    memset(&preview, 0, sizeof(preview));
    p128_preview_first_rtp = FALSE;
    preview.generation = generation;
    preview.step_diag.started_at = g_get_monotonic_time();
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
    if (p12_tx_pending && p12_tx_kind == P12_TX_P139_AUDIO &&
        p139_rx.attached && p139_rx.generation == generation &&
        (p139_write == AUDIO_WRITE_SHORT || p139_write == AUDIO_WRITE_STOP))
        p128_attached_sequence = (guint8)(g_r35_session.call_sequence + 1u);
    if (p12_tx_pending && p12_tx_kind == P12_TX_P139_ANSWER &&
        p139_answer_tx_generation == generation)
        p128_attached_sequence = p134_current.answer_ack;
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
    if (rx && rx->exit_phase == P136_EXIT_REQUESTED)
        return;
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
p136_exit_begin(P134CallRx *rx)
{
    rx->exit_phase = P136_EXIT_REQUESTED;
    rx->exit_wait_deadline = g_get_monotonic_time() +
        P12_STEP_TIMEOUT_SECONDS * (gint64)G_USEC_PER_SEC;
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
    if (rx->exit_phase != P136_EXIT_NONE ||
        (automatic && rx->answer_phase != ANSWER_NONE))
        return;
    p136_exit_begin(rx);
}

static void
p139_answer_fail(P134CallRx *rx)
{
    rx->answer_phase = ANSWER_FAILED;
    p139_peer_stop("answer_failed");
    printf("P139_CALL_UNCONFIRMED=%u\n", rx->generation);
    fflush(stdout);
}

static void
p139_answer_request(guint64 generation)
{
    if (!generation || generation != p128_attached_generation ||
        generation != g_r35_session.call_generation || !r35_call_ready(&g_r35_session) ||
        p128_call_ambiguous)
        return;
    P134CallRx *rx = p134_current_rx();
    if (rx->answer_phase != ANSWER_NONE || rx->exit_phase != P136_EXIT_NONE || rx->release_seen)
        return;
    if (!p139_media_current(TRUE, generation)) {
        p139_answer_fail(rx);
        return;
    }

    rx->answer_phase = ANSWER_REQUESTED;
    rx->answer_deadline = g_get_monotonic_time() +
        P12_STEP_TIMEOUT_SECONDS * (gint64)G_USEC_PER_SEC;
    memset(&p139_tx, 0, sizeof(p139_tx));
    p139_tx.attached_generation = rx->generation;
    rx->short_channel = 0;
}

static void
p139_answer_tx_completed(void)
{
    P134CallRx *rx = p136_exit_rx(p139_answer_tx_generation);
    if (!rx)
        return;
    if (rx->generation == p128_attached_generation && p128_attached_stopping)
        p128_attached_sequence = rx->answer_ack;
    if (rx != &p134_current || rx->generation != g_r35_session.call_generation)
        return;
    g_r35_session.call_sequence = rx->answer_ack;
    if (rx->answer_phase == ANSWER_VOICE_WRITING)
        rx->answer_phase = ANSWER_VOICE_SENT;
    else if (rx->answer_phase == ANSWER_CONNECT_WRITING)
        rx->answer_phase = ANSWER_CONNECT_SENT;
}

static void
p139_answer_drive(gint64 now)
{
    P134CallRx *rx = &p134_current;
    if (rx->answer_phase < ANSWER_REQUESTED || rx->answer_phase > ANSWER_MEDIA ||
        rx->release_seen || rx->exit_phase != P136_EXIT_NONE)
        return;
    if (now >= rx->answer_deadline || !p139_media_current(TRUE, rx->generation)) {
        p139_answer_fail(rx);
        return;
    }
    gboolean voice = rx->answer_phase == ANSWER_REQUESTED;
    if ((!voice && rx->answer_phase != ANSWER_CONNECT_READY) ||
        p12_tx_pending || rx->pending_count || rx->empty_pending ||
        p128_attached_refresh_deadline || v4_door_stage != V4_DOOR_IDLE ||
        v4_door_signal_pending || !r35_call_ready(&g_r35_session) ||
        g_r54_tx_generation != rx->generation ||
        g_r35_session.outer_ctpp_handle != v4_ctpp_channel_id)
        return;

    guint8 body[14] = {0, 0x0c};
    if (voice) {
        body[1] = 0x70;
        memcpy(body + 2, rx->source, 10);
        body[12] = 1;
    }
    guint8 packet[R35_CALL_BOUND_PACKET_LEN];
    unsigned length;
    guint8 sequence = (guint8)g_r35_session.call_sequence;
    if (!p139_build_packet(packet, &length, R35_CTP_FLAG_DATA, rx->connection,
            sequence, rx->cursor, body, voice ? sizeof(body) : 2u, rx->source, rx->dest) ||
        !p12_queue_vip_frame(v4_ctpp_channel_id, packet, length, P12_TX_P139_ANSWER)) {
        p139_answer_fail(rx);
        return;
    }
    rx->answer_ack = (guint8)(sequence + 1u);
    rx->answer_phase = voice ? ANSWER_VOICE_WRITING : ANSWER_CONNECT_WRITING;
    p139_answer_tx_generation = rx->generation;
    (void)p12_flush_tx();
}

static gboolean
p139_answer_receive_ack(P134CallRx *rx, const R35CtpEnvelopeView *view)
{
    if ((rx->answer_phase != ANSWER_VOICE_SENT && rx->answer_phase != ANSWER_CONNECT_SENT) ||
        rx->exit_phase != P136_EXIT_NONE || rx->release_seen ||
        g_get_monotonic_time() >= rx->answer_deadline ||
        !p139_media_current(TRUE, rx->generation) ||
        view->acknowledgement != rx->answer_ack)
        return FALSE;
    if (rx->answer_phase == ANSWER_VOICE_SENT) {
        rx->answer_phase = ANSWER_CONNECT_READY;
    } else {
        /* Only requests received after the scoped CONNECT ACK can bind TX. */
        rx->short_channel = 0;
        rx->answer_phase = ANSWER_MEDIA;
        printf("P139_CALL_ANSWERING=%u\n", rx->generation);
        fflush(stdout);
    }
    return TRUE;
}

static void
p136_exit_check_wait(P134CallRx *rx, gint64 now)
{
    if (!rx || rx->exit_phase != P136_EXIT_SENT || rx->exit_wait_reported ||
        (rx->generation == p128_attached_generation ? p128_attached_release : rx->release_seen) ||
        (now < rx->exit_wait_deadline &&
         (rx->generation != p128_attached_generation || now < p128_attached_deadline ||
          rx->answer_phase == ANSWER_BOUND)))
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
        if (!rx->release_seen && rx->generation == g_r35_session.call_generation) {
            printf("P136_ATTACHED_EXIT_UNCONFIRMED=%u\n", rx->generation);
            fflush(stdout);
        }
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
        if (!rx->release_seen && rx->generation == g_r35_session.call_generation) {
            printf("P136_ATTACHED_EXIT_UNCONFIRMED=%u\n", rx->generation);
            fflush(stdout);
        }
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
        if (p136_exit_receive_ack(rx, current, &view) ||
            (current && p139_answer_receive_ack(rx, &view)))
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
    gboolean voice_status = view.flags == R35_CTP_FLAG_DATA && p139_voice_status(inner, n);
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
    if (!release && !connect && !short_req && !caps && !voice_status)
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
        gboolean peer_current = current && p139_attached_peer_current();
        guint16 previous = rx->short_channel;
        guint16 channel = read_le16(inner + 8);
        if (peer_current && inner[2] == 0x98 && inner[3] == 2 && !read_le32(inner + 4))
            p139_peer_stop("peer_stop");
        if (peer_current && inner[2] == 0x18 &&
            (channel == p139_rx.channel || channel == p139_rx.closing_channel))
            return TRUE;
        guint16 video_channel = rx->generation == p128_attached_generation
            ? p128_attached_channel : 0;
        if (!p139_receive_short_request(inner, &rx->short_channel, video_channel))
            return TRUE;
        if (peer_current) {
            if (inner[2] == 0x18)
                p139_tx.short_revoked = FALSE;
            p139_short_changed(previous, rx->short_channel);
        }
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
p139_audio_command(const char *line)
{
    char operation, kind;
    unsigned long long parsed_generation;
    int offset = 0;
    if (sscanf(line, "audio %c %c%llu%n", &operation, &kind,
            &parsed_generation, &offset) != 3 || !offset ||
        (kind != 'a' && kind != 'p'))
        return;
    guint64 generation = parsed_generation;
    gboolean attached = kind == 'a';
    const char *args = line + offset;
    if (!p139_media_current(attached, generation)) {
        if (operation == 'r' && !*args && generation &&
            generation == (attached ? p128_attached_generation : preview.generation))
            p139_report_rx_state(attached, generation, AUDIO_FAILED, "not_current");
        return;
    }
    if (operation == 'r' && !*args) {
        if (p139_rx.generation == generation && p139_rx.attached == attached) {
            if (p139_rx.stage == AUDIO_RX || p139_rx.stage == AUDIO_FAILED)
                p139_report_rx_state(attached, generation, p139_rx.stage, "existing");
        } else if (!p139_rx.channel && !p139_rx.closing_channel) {
            memset(&p139_rx, 0, sizeof(p139_rx));
            p139_rx.generation = generation;
            p139_rx.attached = attached;
            p139_rx.stage = AUDIO_REQUESTED;
            if (attached) p139_rx.observation_start = g_get_monotonic_time();
            p139_rx.deadline = g_get_monotonic_time() +
                P12_STEP_TIMEOUT_SECONDS * (gint64)G_USEC_PER_SEC;
        }
        return;
    }
    if (attached != (p139_tx.attached_generation != 0) || !p139_tx_current())
        return;
    if (operation == 'm' && !*args) {
        p139_tx.count = 0;
        p139_tx_stopped("flushed");
        return;
    }
    unsigned revision;
    long long expires;
    offset = 0;
    if (operation != 't' || !p139_tx.channel ||
        sscanf(args, " %u %lld %n", &revision, &expires, &offset) != 2 || !offset ||
        revision != p139_tx.revision || strlen(args + offset) != P139_SAMPLES * 2)
        return;
    gint64 now = g_get_monotonic_time();
    if (expires <= now || expires > now + 80000)
        return;
    const char *data = args + offset;
    P139TxFrame frame = {.expires = expires};
    for (guint i = 0; i < P139_SAMPLES; ++i) {
        const char *high = strchr(p139_hex, data[2 * i]);
        const char *low = strchr(p139_hex, data[2 * i + 1]);
        if (!high || !low)
            return;
        frame.data[i] = (guint8)(((high - p139_hex) << 4) | (low - p139_hex));
    }
    if (p139_tx.count == P139_TX_FRAMES)
        p139_pop_tx_frame();
    guint tail = (p139_tx.head + p139_tx.count) % P139_TX_FRAMES;
    p139_tx.frames[tail] = frame;
    ++p139_tx.count;
}

static void
p470_recovery_report(guint64 generation, const char *result)
{
    printf("P470_PREVIEW_RECOVERY=%llu %s\n", (unsigned long long)generation, result);
    fflush(stdout);
}

static gboolean
p470_recovery_call_or_door_busy(void)
{
    gboolean call_unreleased = g_r35_session.call_generation &&
        (p134_current.generation != g_r35_session.call_generation ||
         (!p134_current.release_seen &&
          !p136_local_release_confirmed(g_r35_session.call_generation)));
    struct stat target;
    gboolean door_queued = lstat(V4_DOOR_TARGET_FILE, &target) == 0 || errno != ENOENT;
    return call_unreleased || r35_call_ready(&g_r35_session) || p128_call_ambiguous ||
        p128_attached_generation ||
        (r42_media_stage != R42_MEDIA_IDLE && r42_media_stage != R42_MEDIA_CLOSED) ||
        g_r54_tx_state != R54_TX_STATE_IDLE || p139_answer_waiting() ||
        p134_current.pending_count || p134_current.empty_pending ||
        p134_old.pending_count || p134_old.empty_pending ||
        v4_door_stage != V4_DOOR_IDLE || v4_door_signal_pending || door_queued ||
        preview_door_generation || preview_door_waiting;
}

static gboolean
p470_recovery_pending(void)
{
    if (p12_tx_pending || p12_tx_kind != P12_TX_NONE || post_ack_capture_len ||
        preview.control_ack_pending || preview.empty_data_ack_pending ||
        preview.peer_release_pending || preview.refresh_pending ||
        preview.peer_short_channel || p139_rx.channel || p139_rx.closing_channel ||
        p139_write != AUDIO_WRITE_NONE || p139_tx.writing || p139_tx.close_reply ||
        p139_tx.channel || p139_tx.attached_peer_channel || p139_tx.count)
        return TRUE;
    for (guint i = 0; i < P139_PEER_OFFERS; ++i)
        if (p139_tx.offers[i].channel)
            return TRUE;
    return FALSE;
}

/* The handler runs on the one native loop, not from a signal handler or
 * Python. A stale/unsafe request never becomes a deferred process kill.
 * This is LOCAL transport retirement, deliberately not graceful FIN (which
 * could flush unconfirmed application bytes), not a remote release, and
 * not permission to reissue OPEN. Next-process P135 owns local admission. */
static void
p470_preview_recover(guint64 generation)
{
    if (generation != preview.generation) {
        p470_recovery_report(generation, "REFUSED_SCOPE");
        return;
    }
    if (preview.recovery_requested)
        return; /* one decision per exact owner */
    preview.recovery_requested = TRUE;
    if (preview.stage != PREVIEW_UNCERTAIN || !preview.terminal_cause || strcmp(preview.terminal_cause, "STEP_DEADLINE") ||
        preview.media_sent || preview.opened || p128_preview_first_rtp ||
        preview.stop_requested || preview.released || !preview.connection) {
        p470_recovery_report(generation, "REFUSED_SCOPE");
        return;
    }
    if (!preview.recovery_preopen_timeout) {
        p470_recovery_report(generation, preview.recovery_pending_at_timeout ?
            "REFUSED_PENDING" : "REFUSED_SCOPE");
        return;
    }
    struct stat marker;
    if (!loop || failed || !p128_control_open || !pseudotcp_open || !pseudo_tcp ||
        pseudotcp_graceful_stop_started || p470_retirement_started ||
        !v4_listener_ready || !v4_registered || !v4_ctpp_channel_id ||
        p12_stage != P12_STAGE_V4_LISTEN_RING || !p135_admission_ready ||
        p135_guard_fd < 0 || !p128_reserved || !p128_marker ||
        lstat(p128_marker, &marker) != 0 || !p135_same_marker(&p135_owned_marker, &marker) ||
        g_file_test(STOP_FILE, G_FILE_TEST_EXISTS)) {
        p470_recovery_report(generation, "REFUSED_TRANSPORT");
        return;
    }
    if (p470_recovery_call_or_door_busy()) {
        p470_recovery_report(generation, "REFUSED_BUSY");
        return;
    }
    if (p470_recovery_pending()) {
        p470_recovery_report(generation, "REFUSED_PENDING");
        return;
    }
    /* Last native admission boundary. No further command/read/tick can
     * acquire work after this point. Keep reservation inode and guard
     * untouched; process exit alone is not remote release proof. */
    p470_retirement_started = TRUE;
    pseudotcp_graceful_stop_started = TRUE; /* reuse existing event gates */
    p128_control_open = FALSE;
    g_p116_native_exit_intentional_stop = TRUE;
    p470_recovery_report(generation, "ACCEPTED");
    printf("P136_PREVIEW_CONTROL_CLOSED=true\n");
    fflush(stdout);
    g_main_loop_quit(loop);
}

static void
p128_command(const char *line)
{
    if (p470_retirement_started)
        return;
    if (g_str_has_prefix(line, "audio ")) {
        p139_audio_command(line);
        return;
    }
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
    else if (length == 11 && memcmp(line, "call-answer", 11) == 0)
        p139_answer_request(generation);
    else if (length == 9 && memcmp(line, "call-auto", 9) == 0)
        p136_exit_request(generation, TRUE);
    else if (length == 15 && memcmp(line, "preview-recover", 15) == 0)
        p470_preview_recover(generation);
}

/* Read the process's own command pipe on the existing listener tick. Each
 * record is short. No mailbox, PID reuse or additional GLib timer is involved. */
static void
p128_read_commands(void)
{
    static char line[400];
    static guint length;
    if (!p128_control_open)
        return;
    char bytes[1600];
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
            if (p470_retirement_started)
                return;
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
        printf("P139_AUDIO_READY=true\n");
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
    if (p470_retirement_started)
        return;
    gint64 now = g_get_monotonic_time();
    gboolean refresh_unconfirmed =
        p128_attached_refresh_deadline && now >= p128_attached_refresh_deadline;
    if (refresh_unconfirmed)
        printf("P128_ATTACHED_REFRESH_ACK=ABSENT\n");
    if (p128_attached_generation && now >= p128_attached_deadline &&
        !p137_release_diag.hard_limit) {
        p137_release_diag.hard_limit = TRUE;
        p137_summary("HARD_LIMIT");
        if (p134_current.generation == p128_attached_generation &&
            p134_current.answer_phase == ANSWER_BOUND &&
            p134_current.exit_phase == P136_EXIT_NONE &&
            r35_call_ready(&g_r35_session) && !p128_call_ambiguous)
            p136_exit_begin(&p134_current);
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
        !p128_call_ambiguous && p134_current.exit_phase == P136_EXIT_NONE &&
        p134_current.answer_phase == ANSWER_NONE) {
        p136_call_due_reported = TRUE;
        printf("P136_CALL_AUTO_DUE=%u\n", g_r35_session.call_generation);
        fflush(stdout);
    }
    p134_drive_ack();
    p136_exit_drive();
    p139_answer_drive(now);
    if (g_r54_tx_state == R54_TX_STATE_MEDIA_TRIGGER_READY && !p128_reserved)
        (void)r54_tx_drive();
    p139_audio_drive(now);
    p128_drive_attached_stop();
    preview_drive();
    p139_send_audio(g_get_monotonic_time());
    (void)p136_rotation_poll();
}
