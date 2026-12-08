#!/usr/bin/env bash
# Operator diagnostic: no Hermes workflow, HA or device commands.
set -euo pipefail
umask 077
if (( $# > 1 )); then
    echo 'Usage: bash run_protocol_lifecycle_checks.sh [local PCAP directory]' >&2
    exit 2
fi
PCAP_DIR=${1:-}
RUN_DIR=$(mktemp -d "${TMPDIR:-/tmp}/comelit-protocol-check.XXXXXXXX")
REPORT="$RUN_DIR/report.txt"
REF=87246659c7895d7e2d9e8625bd094da29638f4ae
BASE="https://raw.githubusercontent.com/alexsudakov/comelit/$REF/safety-poc/research/media/v1"
PARSER=protocol_lifecycle_check.py
FIXTURE=protocol_lifecycle_fixture.json.gz.b64

run_checks() (
    set -euo pipefail
    printf 'PROJECT=Comelit\nOPERATION=OFFLINE_PROTOCOL_EVIDENCE\nEVIDENCE_COMMIT=%s\nUTC=%s\n' "$REF" "$(date -u +%FT%TZ)"
    command -v python3 >/dev/null
    command -v sha256sum >/dev/null
    fetch() {
        # Optional local source for offline use. The identical hash is mandatory.
        if [[ -n ${COMELIT_EVIDENCE_LOCAL_DIR:-} ]]; then
            cp -- "$COMELIT_EVIDENCE_LOCAL_DIR/$1" "$RUN_DIR/$1"
        else
            curl --fail --silent --show-error --location --proto '=https' \
                --connect-timeout 15 --max-time 90 "$BASE/$1" -o "$RUN_DIR/$1"
        fi
        printf '%s  %s\n' "$2" "$RUN_DIR/$1" | sha256sum --check --status
        printf 'INPUT_INTEGRITY=PASS %s\n' "$1"
    }
    fetch "$PARSER" 1fd28fc14bfb39f11139dd8be653ed2e714d85b083e00528809fee5d2608d741
    if [[ -n $PCAP_DIR ]]; then
        python3 -I -B "$RUN_DIR/$PARSER" --pcap-dir "$PCAP_DIR"
    else
        fetch "$FIXTURE" 6cc836e2e82f4fbad527e6bbc907a1ea7c2c98f3543e0199dfc774531918662f
        python3 -I -B "$RUN_DIR/$PARSER" --fixture "$RUN_DIR/$FIXTURE"
    fi
)

set +e
run_checks 2>&1 | tee "$REPORT"
status=("${PIPESTATUS[@]}")
set -e
rc=${status[0]}
if (( status[1] != 0 )); then
    echo 'REPORT_WRITE=FAIL' >&2
    rc=2
fi
if ! grep -Eq '^RESULT=(PASS_OFFLINE_ONLY|FAIL|BLOCKED)( |$)' "$REPORT"; then
    printf 'RESULT=BLOCKED launcher or input-integrity failure\n' | tee -a "$REPORT"
    rc=2
fi
printf 'EXIT_CODE=%s\nREPORT=%s\n' "$rc" "$REPORT" | tee -a "$REPORT"
printf 'REPORT_SHA256=%s\n' "$(sha256sum "$REPORT" | cut -d' ' -f1)"
exit "$rc"
