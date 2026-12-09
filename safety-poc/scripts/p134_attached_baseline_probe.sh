#!/usr/bin/env bash
# Offline baseline research only. Never starts the listener or changes HA.
set -Eeuo pipefail
umask 077
export LC_ALL=C
BASE=1d281a65b8dfb7c207e9a0ffd1bde9566b8d72a6
TREE=2e5070ab5bd3b3516c700410eac87651a7655728
REPO=/home/hermes/tmp/comelit-p133
GEN=8ea984c9507242aa2b3ffd19b5baae8b25ed1a51fc8cd572ca2ace9416389d1e
HARNESS=35f37da2cd558e36230a87a025149504f7e6ffcb101a03343777878206cd36cc
APK_MANIFEST=6da07d55894e45dab3be425b90761ea88c121dbfe89871743ef16212b3c85cc1
IMAGE=sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b
fail() { printf 'RESULT=BLOCKED_%s\n' "$1"; exit 2; }
sha() { sha256sum -- "$1" | awk '{print $1}'; }
g() { runuser -u hermes -- git -C "$REPO" "$@"; }
[[ "$(id -u)" == 0 ]] || fail ROOT_REQUIRED
[[ "$(g rev-parse "$BASE^{tree}")" == "$TREE" ]] || fail BASE_TREE
[[ "$(docker image inspect --format '{{.Id}}' "$IMAGE" 2>/dev/null)" == "$IMAGE" ]] || fail PINNED_IMAGE
WORK=$(mktemp -d /var/tmp/p134-baseline.XXXXXX)
printf 'BASE=%s\nTREE=%s\nWORK=%s\n' "$BASE" "$TREE" "$WORK"
trap 'rc=$?; printf "EXIT_CODE=%s\n" "$rc"' EXIT
# Reuse an exact generated source if retained. Otherwise regenerate from
# the exact Git object in a private scratch tree, never the dirty checkout.
generated=
while IFS= read -r -d '' p; do
    if [[ "$(sha "$p")" == "$GEN" ]]; then generated=$p; break; fi
done < <(find /home/hermes/tmp /var/tmp /tmp -maxdepth 8 -type f -name comelit-v4.c -print0 2>/dev/null)
if [[ -n "$generated" ]]; then
    cp -- "$generated" "$WORK/comelit-v4.c"
else
    mkdir "$WORK/src"
    mapfile -t inputs < <(g ls-tree -r --name-only "$BASE" safety-poc/research/media/v1 |
        grep -E '\.py$|/entrance_p128_preview\.c$')
    (( ${#inputs[@]} > 0 )) || fail INPUTS
    g archive "$BASE" "${inputs[@]}" \
        safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c |
        tar -x -C "$WORK/src"
    PYTHONDONTWRITEBYTECODE=1 python3 \
        "$WORK/src/safety-poc/research/media/v1/entrance_p128_unified_transport_transform.py" \
        --source "$WORK/src/safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c" \
        --output "$WORK/comelit-v4.c" >"$WORK/generate.log" 2>&1 || fail GENERATION
fi
[[ "$(sha "$WORK/comelit-v4.c")" == "$GEN" ]] || fail GENERATED_DIGEST
g show "$BASE:safety-poc/tests/native/p128_unified_transport_harness.c" > "$WORK/baseline.c"
[[ "$(sha "$WORK/baseline.c")" == "$HARNESS" ]] || fail HARNESS_DIGEST
printf 'SOURCE_IDENTITY=PASS\n'

# Require the existing pinned offline dependency closure. Never pull an image
# or install packages into CT122. Environment overrides are verified too.
manifest=${APK_SHA256SUMS:-}
if [[ -z "$manifest" ]]; then
    while IFS= read -r -d '' p; do
        if [[ "$(sha "$p")" == "$APK_MANIFEST" ]]; then manifest=$p; break; fi
    done < <(find /home/hermes/tmp /var/tmp /tmp -maxdepth 8 -type f -size -128k \
        \( -iname '*sha*' -o -iname '*sum*' -o -iname '*manifest*' \) -print0 2>/dev/null)
fi
[[ -f "$manifest" && "$(sha "$manifest")" == "$APK_MANIFEST" ]] || fail APK_MANIFEST
manifest=$(realpath "$manifest")
check_apks() {
    (cd -- "$1" && sha256sum --strict -c "$manifest" >/dev/null 2>&1 &&
        diff -q <(printf '%s\n' *.apk | sort) \
        <(awk '{sub(/^\*/, "", $2); sub(/^\.\//, "", $2); print $2}' "$manifest" | sort) >/dev/null)
}
apkdir=${APK_CLOSURE:-}
if [[ -z "$apkdir" ]]; then
    first=$(awk 'NR==1 {sub(/^\*/, "", $2); sub(/^\.\//, "", $2); print $2}' "$manifest")
    [[ "$first" == *.apk && "$first" != */* ]] || fail APK_FORMAT
    while IFS= read -r -d '' p; do
        d=$(dirname "$p")
        if check_apks "$d"; then apkdir=$d; break; fi
    done < <(find /home/hermes/tmp /var/tmp /tmp -maxdepth 8 -type f -name "$first" -print0 2>/dev/null)
fi
[[ -d "$apkdir" ]] && check_apks "$apkdir" || fail APK_CLOSURE
apkdir=$(realpath "$apkdir")
printf 'BUILD_INPUTS=PASS\n'

# Extend the existing harness in scratch only. The generated production C
# stays byte-identical. Each probe uses synthetic messages and a fresh cwd.
python3 - "$WORK" <<'PY'
import pathlib,sys
d=pathlib.Path(sys.argv[1])
s=(d/"baseline.c").read_text()
a='strcmp(argv[1], "normal-close") == 0)))'
b='strcmp(argv[1], "normal-close") == 0 || strncmp(argv[1], "p134-", 5) == 0)))'
assert s.count(a)==1
s=s.replace(a,b)
a='    if (argc == 2 && strcmp(argv[1], "attached") == 0) {'
assert s.count(a)==1
probe=r'''
    if (argc == 2 && strncmp(argv[1], "p134-", 5) == 0) {
        incoming_ring(0x4300, 0);
        incoming_capabilities(0x4300);
        guint16 ch = p128_attached_channel;
        assert(ch && p128_attached_generation == 1 && p128_reserved);
        assert(r42_media_stage == R42_MEDIA_ACTIVE);
        /* The synthetic peer capability message uses sequence 8, hence 9
         * is the next peer DATA sequence. Not a real capture constant. */
        const guint8 rx = 9;
        guint8 tx = (guint8)g_r35_session.call_sequence;
        printf("P134_ADOPTION_CURSOR_OK=%d\n", g_r35_session.call_ack == rx);
        if (!strcmp(argv[1], "p134-empty") ||
            !strcmp(argv[1], "p134-connect") ||
            !strcmp(argv[1], "p134-short")) {
            guint8 inner[10] = {0, 0x11, 0x18};
            guint len = 0;
            if (!strcmp(argv[1], "p134-connect")) {
                inner[1] = 0x0c;
                len = 2;
            } else if (!strcmp(argv[1], "p134-short")) {
                write_le16(inner+8, 201);
                assert(ch != 201 && v4_ctpp_channel_id != 201);
                len = 10;
            }
            unsigned before = sends;
            peer_message(0x4300, R35_CTP_FLAG_DATA, rx, tx, inner, len);
            tick();
            guint8 expected = (guint8)(rx + (len != 0));
            int exact = sends > before && sent_length == 40 &&
                read_le32(sent_frame+4) == v4_ctpp_channel_id &&
                sent_frame[8] == 0 &&
                r35_read_be16(sent_frame+10) == p128_attached_connection &&
                sent_frame[12] == tx && sent_frame[13] == expected &&
                r35_read_be16(sent_frame+14) == 0;
            printf("P134_CONTROL_ACK_EXACT=%d\n", exact);
            printf("P134_CONTROL_CURSOR_OK=%d\n", g_r35_session.call_ack == expected);
            printf("P134_CONTROL_OWNER_PRESERVED=%d\n", p128_reserved && p128_attached_generation == 1);
            return 0;
        }
        assert(!strcmp(argv[1], "p134-terminal") || !strcmp(argv[1], "p134-stale"));
        block_write = TRUE;
        command("attached-stop 1\n");
        assert(p128_attached_stopping && stops == 0);
        block_write = FALSE;
        assert(p12_flush_tx());
        assert(stops == 1);
        printf("P134_STOP_FLUSHED=%d\n", p128_attached_stop_flushed == 1);
        printf("P134_CLOSE_WAIT=%d\n", r42_media_stage == R42_MEDIA_CHANNEL_CLOSE_WAIT);
        guint8 stop_ack = (guint8)(p128_attached_sequence + 1u);
        peer_message(0x4300, 0, rx, stop_ack, NULL, 0);
        rtpc_response(4, ch+1);
        printf("P134_FOREIGN_CLOSE_REJECTED=%d\n", !p128_attached_close);
        rtpc_response(4, ch);
        printf("P134_SCOPED_CLOSE_ACCEPTED=%d\n", p128_attached_close);
        printf("P134_STOP_ACK_CLOSE_NO_RELEASE_RESERVED=%d\n", p128_reserved);
        printf("P134_CALL_STILL_READY=%d\n", r35_call_ready(&g_r35_session));
        if (!strcmp(argv[1], "p134-stale")) {
            const guint8 release[3] = {0, 0x0e, 0};
            peer_message(0x4300, R35_CTP_FLAG_DATA, (guint8)(rx-8u),
                stop_ack, release, sizeof(release));
            printf("P134_STALE_RELEASE_CLEARED_RESERVATION=%d\n", !p128_reserved);
            printf("P134_STALE_RELEASE_ENDED_CALL=%d\n", !r35_call_ready(&g_r35_session));
        } else {
            incoming_ring(0x4301, 0);
            incoming_capabilities(0x4301);
            printf("P134_SECOND_SIGNALING_ACK=%d\n", g_r54_peer_data_ack_flushed);
            printf("P134_SECOND_OWNER_ADMITTED=%d\n", p128_attached_generation == 2);
            printf("P134_OLD_RESERVATION_RETAINED=%d\n", p128_reserved && p128_attached_generation == 1);
        }
        return 0;
    }
'''
(d/"probe.c").write_text(s.replace(a,probe+a))
PY
# Only compile the research harness. Never compile/install the production
# binary again, execute the listener main, or mount any runtime directories.
docker run --rm --pull never --security-opt apparmor=unconfined --network none \
    -v "$WORK:/build" -v "$apkdir:/pkgs:ro" "$IMAGE" /bin/sh -euc '
    apk add --no-network --allow-untrusted /pkgs/*.apk >/dev/null
    cd /build
    cc -O2 -g -Wall -Wextra -Wl,--as-needed -o probe probe.c \
        $(pkg-config --cflags --libs nice glib-2.0 gio-2.0 gobject-2.0)
    for mode in p134-empty p134-connect p134-short p134-terminal p134-stale; do
        mkdir "/build/$mode"
        cd "/build/$mode"
        /build/probe "$mode" > stdout.log 2>&1 || exit 3
        printf "P134_CASE=%s\n" "$mode"
        grep "^P134_" stdout.log
    done
' > "$WORK/run.log" 2>&1 || fail HARNESS_EXECUTION
grep '^P134_' "$WORK/run.log" || fail NO_EVIDENCE
printf 'RESULT=OFFLINE_PROBE_COMPLETED_NOT_QUALIFICATION\nREPORT_SHA256=%s\n' "$(sha "$WORK/run.log")"
