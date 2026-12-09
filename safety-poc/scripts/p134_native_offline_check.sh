#!/usr/bin/env bash
# P134 local native checks, one operator-authorized run as hermes on CT122.
# No HA access, no listener bootstrap, no deployment, no agent.
set -Eeuo pipefail
umask 077
export LC_ALL=C
trap 'rc=$?; printf "EXIT_CODE=%s\n" "$rc"' EXIT
REPO=/home/hermes/tmp/comelit-p133
BRANCH=candidate/p134-attached-signaling-source-20261210
BASE=1d281a65b8dfb7c207e9a0ffd1bde9566b8d72a6
CANDIDATE=64993dcabebda84bf741cd7c4a7de9bc3701aa80
TREE=a265ad2a7efbf90afebf1c3b720c1fb585b2d95d
export APK_CLOSURE=/home/hermes/musl-apk-closure-p80
export APK_SHA256SUMS="$APK_CLOSURE/MANIFEST.sha256"
fail() { printf 'RESULT=BLOCKED_%s\n' "$1"; exit 2; }
sha() { sha256sum -- "$1" | cut -d' ' -f1; }
g() { git -C "$REPO" "$@"; }
[[ "$(id -un)" == hermes ]] || fail EXECUTION_USER
[[ ! -e /home/hermes/.hermes/ESTOP ]] || fail ESTOP
[[ -d "$REPO" ]] || fail REPO
WORK=$(mktemp -d /var/tmp/p134-candidate.XXXXXX)
LOG="$WORK/build.log"
printf 'WORK=%s\nEXECUTION_USER=hermes\n' "$WORK"
g fetch --no-tags --no-recurse-submodules origin "refs/heads/$BRANCH" >"$WORK/fetch.log" 2>&1 || fail FETCH
[[ "$(g rev-parse FETCH_HEAD)" == "$CANDIDATE" ]] || fail HEAD
[[ "$(g rev-parse "$CANDIDATE^")" == "$BASE" ]] || fail PARENT
[[ "$(g rev-parse "$CANDIDATE^{tree}")" == "$TREE" ]] || fail TREE
printf 'CANDIDATE_IDENTITY=PASS\nCANDIDATE=%s\nTREE=%s\n' "$CANDIDATE" "$TREE"
[[ "$(sha "$APK_SHA256SUMS")" == 6da07d55894e45dab3be425b90761ea88c121dbfe89871743ef16212b3c85cc1 ]] || fail APK_MANIFEST
printf 'APK_MANIFEST=PASS\n'
mkdir "$WORK/src"
MEDIA=safety-poc/research/media/v1
mapfile -t INPUTS < <(g ls-tree -r --name-only "$CANDIDATE" "$MEDIA" |
    grep -E '\.py$|/entrance_p128_preview\.c$|/build_p128_unified_transport\.sh$')
g archive "$CANDIDATE" "${INPUTS[@]}" \
    safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c \
    safety-poc/tests/native/p128_unified_transport_harness.c |
    tar -x -C "$WORK/src"
export RUN_ROOT="$WORK/build"
BUILDER="$WORK/src/$MEDIA/build_p128_unified_transport.sh"
bash -n "$BUILDER" || fail BUILD_SCRIPT_SYNTAX
printf 'BUILD_SCRIPT_SYNTAX=PASS\n'
if bash "$BUILDER" --verify-harness >"$LOG" 2>&1; then
    printf 'NATIVE_BUILD=PASS\nDETERMINISTIC_BUILD_AB=PASS\nNATIVE_HARNESS=PASS\n'
    grep '^P134_NATIVE_' "$LOG" || true
    cat "$RUN_ROOT/P128_BUILD_INFO.txt"
    printf 'RESULT=LOCAL_NATIVE_CHECKS_PASS\n'
else
    rc=$?
    printf 'RESULT=NATIVE_BUILD_OR_HARNESS_FAIL\nBUILD_EXIT_CODE=%s\n' "$rc"
    grep -E 'error:|Error:|Traceback|Assertion|assertion|Aborted|GATE=FAIL' "$LOG" | tail -n 40 || true
    printf 'LOG=%s\nREPORT_SHA256=%s\n' "$LOG" "$(sha "$LOG")"
    exit "$rc"
fi
printf 'REPORT_SHA256=%s\nHA_CHANGED=NO\nLIVE_PROTOCOL_IO=NONE\nDEPLOYMENT=NONE\n' "$(sha "$LOG")"
