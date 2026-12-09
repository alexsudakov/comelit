#!/usr/bin/env bash
# P134 local native checks, one operator-authorized run as hermes on CT122.
# No HA access, no listener bootstrap, no deployment, no agent.
set -Eeuo pipefail
umask 077
export LC_ALL=C
trap 'rc=$?; printf "EXIT_CODE=%s\n" "$rc"' EXIT
REPO=/home/hermes/tmp/comelit-p133
BRANCH=candidate/p134-lifecycle-evidence-20261210
BASE=64993dcabebda84bf741cd7c4a7de9bc3701aa80
CANDIDATE=71fb28e6f35f8fffeeaa9ec5b9642131a11506a0
TREE=c96b0cb98057e6df3238ef0d9981b6a0c7e04fda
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
g archive "$CANDIDATE" | tar -x -C "$WORK/src"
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
printf 'NATIVE_REPORT_SHA256=%s\n' "$(sha "$LOG")"
# Historical pinned local standard VERIFY image ID, used only for isolated
# developer diagnostics. No official VERIFY verdict is produced.
CHECK_IMAGE=sha256:27dfc103472981531d590a4e830acf804d4cd7afbba7d14b05f4c35ac783c242
[[ "$(docker image inspect --format '{{.Id}}' "$CHECK_IMAGE" 2>/dev/null)" == "$CHECK_IMAGE" ]] || fail LOCAL_PYTHON_IMAGE
printf 'PYTHON_CHECK_IMAGE=%s\n' "$CHECK_IMAGE"
PYLOG="$WORK/miniapp.log"
if docker run --rm --pull never --network none \
    --cap-drop ALL --security-opt no-new-privileges \
    -v "$WORK/src:/candidate:ro" -w /candidate \
    -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPYCACHEPREFIX=/tmp/pycache \
    "$CHECK_IMAGE" /bin/sh -euc '
        python3.12 -m pytest -q -p no:cacheprovider tests/miniapp
        python3.12 -m compileall -q custom_components/comelit tests/miniapp
        printf "PYTHON_COMPILE=PASS\n"
    ' >"$PYLOG" 2>&1; then
    grep -E '^=+ .*passed.* =+$|^[0-9]+ passed|^PYTHON_COMPILE=PASS$' "$PYLOG" | tail -n 8 || true
    printf 'MINIAPP_TESTS=PASS\n'
else
    rc=$?
    printf 'MINIAPP_TESTS=FAIL\nPYTHON_EXIT_CODE=%s\n' "$rc"
    grep -E '^(FAILED |ERROR |[0-9]+ failed|=+ .*failed.* =+$|E +[A-Za-z]+Error:)' "$PYLOG" |
        sed -E 's/ - .*$//;s/^E +([A-Za-z]+Error):.*$/\1/' | tail -n 25 || true
    printf 'PYTHON_LOG=%s\nPYTHON_REPORT_SHA256=%s\n' "$PYLOG" "$(sha "$PYLOG")"
    exit "$rc"
fi
printf 'PYTHON_REPORT_SHA256=%s\n' "$(sha "$PYLOG")"
printf 'RESULT=LOCAL_NATIVE_AND_MINIAPP_CHECKS_PASS\nHA_CHANGED=NO\nLIVE_PROTOCOL_IO=NONE\nDEPLOYMENT=NONE\n'
