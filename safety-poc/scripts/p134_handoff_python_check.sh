#!/usr/bin/env bash
# One-shot local Mini App diagnostics; reuse verified native artifacts.
# No HA access, no agent, no rebuild, no official VERIFY verdict.
set -Eeuo pipefail
umask 077
export LC_ALL=C
export GIT_NO_REPLACE_OBJECTS=1
export GIT_OPTIONAL_LOCKS=0
REPO=/home/hermes/tmp/comelit-p133
CANDIDATE=a7b6c698932dd2efdd45e888d23ecb7d83faed39
TREE=84a447ea0f294ead3b97cca7d3213c4bd80280d0
PARENT=71fb28e6f35f8fffeeaa9ec5b9642131a11506a0
PREVIOUS=/var/tmp/p134-candidate.pYJO8e
NATIVE_SHA=cc816d221e90832127103b32c17c085384e90fd579283868088d8e6aa9fedbcd
REPORT_SHA=d558d50ace9efb15e49ba1c6ab4286bb2fab2aa49ee39247feb8d6f589d8e7b3
IMAGE=sha256:27dfc103472981531d590a4e830acf804d4cd7afbba7d14b05f4c35ac783c242
trap 'rc=$?; printf "EXIT_CODE=%s\n" "$rc"' EXIT
fail() { printf 'RESULT=BLOCKED_%s\n' "$1"; exit 2; }
sha() { sha256sum -- "$1" | cut -d' ' -f1; }
g() { git -C "$REPO" "$@"; }
[[ "$(id -un)" == hermes ]] || fail EXECUTION_USER
[[ ! -e /home/hermes/.hermes/ESTOP ]] || fail ESTOP
g fetch --no-tags --no-recurse-submodules origin refs/heads/candidate/p134-handoff-contract-20261210 > /dev/null 2>&1 || fail FETCH
[[ "$(g rev-parse FETCH_HEAD)" == "$CANDIDATE" ]] || fail HEAD
[[ "$(g rev-parse "$CANDIDATE^{tree}")" == "$TREE" ]] || fail TREE
[[ "$(g rev-parse "$CANDIDATE^")" == "$PARENT" ]] || fail PARENT
# Only these two Python files changed from the native-tested parent.
[[ "$(g diff --name-only --no-renames "$PARENT" "$CANDIDATE")" == $'custom_components/comelit/miniapp/views.py\ntests/miniapp/test_controller_runtime.py' ]] || fail NATIVE_INPUT_SCOPE
[[ "$(sha "$PREVIOUS/build.log")" == "$REPORT_SHA" ]] || fail NATIVE_REPORT
[[ "$(sha "$PREVIOUS/build/a/comelit-v4")" == "$NATIVE_SHA" ]] || fail NATIVE_A
[[ "$(sha "$PREVIOUS/build/b/comelit-v4")" == "$NATIVE_SHA" ]] || fail NATIVE_B
grep -Fxq "native_binary_sha256=$NATIVE_SHA" "$PREVIOUS/build/P128_BUILD_INFO.txt" || fail BUILD_INFO
grep -Fxq "build_b_sha256=$NATIVE_SHA" "$PREVIOUS/build/P128_BUILD_INFO.txt" || fail BUILD_INFO_B
[[ "$(docker --host unix:///var/run/docker.sock image inspect --format '{{.Id}}' "$IMAGE" 2>/dev/null)" == "$IMAGE" ]] || fail PYTHON_IMAGE
WORK=$(mktemp -d /var/tmp/p134-miniapp.XXXXXX)
LOG="$WORK/miniapp.log"
mkdir "$WORK/src"
g archive "$CANDIDATE" | tar -x -C "$WORK/src"
# Match the isolation options of the standard CT122 VERIFY runtime; this is
# a local diagnostic, not registration or invocation of the official lane.
rc=0
docker --host unix:///var/run/docker.sock run --rm --pull never --init \
    --network none --cap-drop ALL \
    --security-opt no-new-privileges --security-opt apparmor=unconfined \
    --user "$(id -u):$(id -g)" --read-only \
    --tmpfs /tmp:rw,nosuid,nodev,size=1g \
    --pids-limit 512 --cpus 1.0 --memory 5g --shm-size 1g \
    -v "$WORK/src:/candidate:ro" -w /candidate \
    -e HOME=/tmp/home -e XDG_CONFIG_HOME=/tmp/home/xdg \
    -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPYCACHEPREFIX=/tmp/pycache \
    --entrypoint /bin/sh "$IMAGE" -euc '
        mkdir -p "$HOME" "$XDG_CONFIG_HOME"
        printf "PYTHON_CONTAINER_STARTED=YES\n"
        python3.12 -m pytest -q -p no:cacheprovider tests/miniapp
        printf "MINIAPP_TESTS=PASS\n"
        python3.12 -m compileall -q custom_components/comelit tests/miniapp
        printf "PYTHON_COMPILE=PASS\n"
    ' >"$LOG" 2>&1 || rc=$?
# Put the outcome and artifact location first: native Cron truncates a
# failed run in Telegram, but retains the full stdout and exit status.
if [[ "$rc" == 0 ]]; then
    printf 'RESULT=LOCAL_MINIAPP_CHECKS_PASS\n'
elif grep -Fxq 'PYTHON_CONTAINER_STARTED=YES' "$LOG"; then
    printf 'RESULT=LOCAL_MINIAPP_CHECKS_FAIL\n'
else
    printf 'RESULT=PYTHON_CONTAINER_START_FAIL\n'
fi
printf 'CHECK_EXIT_CODE=%s\nLOG=%s\n' "$rc" "$LOG"
printf 'CANDIDATE=%s\nTREE=%s\n' "$CANDIDATE" "$TREE"
printf 'NATIVE_EVIDENCE_REUSED=PASS\nNATIVE_REBUILD=NO\n'
printf 'PYTHON_CHECK_IMAGE=%s\n' "$IMAGE"
# Only closed marker vocabulary and bounded numeric summaries leave the log.
grep -E '^(PYTHON_CONTAINER_STARTED=YES|MINIAPP_TESTS=PASS|PYTHON_COMPILE=PASS)$' "$LOG" || true
python3 - "$LOG" <<'PY'
import re,sys
from pathlib import Path
lines=Path(sys.argv[1]).read_text(errors="replace").splitlines()
for line in lines:
    if re.fullmatch(r"[= ]*[0-9]+ (?:passed|failed|skipped|errors?|warnings?)(?:, [0-9]+ (?:passed|failed|skipped|errors?|warnings?))* in [0-9.]+s(?: \([0-9:]+\))?[= ]*",line):
        print(line.strip("= "))
failures=[]
for line in lines:
    m=re.match(r"^(FAILED|ERROR) (tests/miniapp/[A-Za-z0-9_./]+\.py)(?:::[A-Za-z0-9_]+)?",line)
    if m:
        item=m.group(0)
        if item not in failures:
            failures.append(item)
for item in failures[:20]:
    print(item)
if len(failures)>20:
    print("ADDITIONAL_FAILURES="+str(len(failures)-20))
PY
printf 'PYTHON_REPORT_SHA256=%s\nHA_CHANGED=NO\nLIVE_PROTOCOL_IO=NONE\nDEPLOYMENT=NONE\n' "$(sha "$LOG")"
exit "$rc"
