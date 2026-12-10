#!/usr/bin/env bash
# One-shot local offline-safety diagnostic; no rebuild, publication or HA.
set -Eeuo pipefail
umask 077
export LC_ALL=C GIT_NO_REPLACE_OBJECTS=1
OLD=/var/tmp/p134-b35.9Z0QAX
REPO=/home/hermes/tmp/comelit-p133
BRANCH=candidate/p134-offline-wait-20261210
CANDIDATE=a0fcb1066a6d34657de5baa57d00d975fabd562b
PARENT=f404e2001964890ad1b4d26c6bde311f126866d3
TREE=5e716ed71a7f362489dac04295f8eb59d155c718
BASE=4933c98ab4f4ff5c0f176ccddc187680678b728f
PREVIOUS_TREE=793ee0501bb1a75659b0367c1c6eeefab9e02dea
NATIVE=a855f84841507795d2dcd90106ac169ac42db83122b4a7d98c9e1d823172703a
IMAGE=sha256:27dfc103472981531d590a4e830acf804d4cd7afbba7d14b05f4c35ac783c242
TEST=safety-poc/tests/test_p117_camera_e2e_latency_timeline.py
INFO=safety-poc/research/media/v1/P134_BUILD_INFO.txt
fail() { printf 'RESULT=BLOCKED_%s\n' "$1"; exit 2; }
sha() { sha256sum -- "$1" | cut -d' ' -f1; }
d() { docker --host unix:///var/run/docker.sock "$@"; }
[[ "$(id -un)" == hermes ]] || fail EXECUTION_USER
[[ ! -e /home/hermes/.hermes/ESTOP ]] || fail ESTOP
[[ -d "$OLD" && -d "$REPO" ]] || fail SOURCE
[[ "$(d image inspect --format '{{.Id}}' "$IMAGE")" == "$IMAGE" ]] || fail IMAGE
WORK=$(mktemp -d /var/tmp/p134-offline.XXXXXX)
LOG="$WORK/offline.log"
cleanup() {
    local rc=$?
    if [[ -s "$WORK/container.cid" ]]; then
        local cid
        cid=$(cat "$WORK/container.cid")
        if [[ "$cid" =~ ^[0-9a-f]{64}$ ]] &&
            [[ "$(d inspect --format '{{.Id}}|{{.Image}}|{{range .Mounts}}{{if eq .Destination "/candidate"}}{{.Source}}{{end}}{{end}}' "$cid" 2>/dev/null || true)" == "$cid|$IMAGE|$WORK/src" ]]; then
            d rm -f "$cid" >/dev/null || true
        fi
    fi
    printf 'HA_CHANGED=NO\nLIVE_PROTOCOL_IO=NONE\nPUSH=NO\nDEPLOYMENT=NONE\nEXIT_CODE=%s\n' "$rc"
}
trap cleanup EXIT
printf 'WORK=%s\nCANDIDATE=%s\n' "$WORK" "$CANDIDATE"

# Retain previous artifacts, verify exact saved identities.
[[ "$(sha "$OLD/build.log")" == 4fbddf41fb76716f8895f19cb7b04991c76376ecbcf45c09c3ce61201fb31d52 ]] || fail OLD_BUILD_LOG
[[ "$(sha "$OLD/checks.log")" == 65f8118a640fa0f3b474f59024e9db03323292b909229eedd0c0df8318dd058b ]] || fail OLD_CHECK_LOG
[[ "$(cat "$OLD/package.tree")" == "$PREVIOUS_TREE" ]] || fail OLD_TREE
for bin in "$OLD/build/a/comelit-v4" "$OLD/build/b/comelit-v4" "$OLD/src/custom_components/comelit/native/comelit-v4"; do
    [[ "$(sha "$bin")" == "$NATIVE" ]] || fail NATIVE_IDENTITY
done
[[ "$(sha "$OLD/src/dist/comelit-1.7.32b35-HA-install.zip")" == d8637f77768b8da4fe3d9030c4348d7a991853867adc4baa1111ca1cba230c22 ]] || fail ZIP_IDENTITY
[[ "$(sha "$OLD/build/P128_BUILD_INFO.txt")" == "$(sha "$OLD/src/$INFO")" ]] || fail BUILD_INFO_IDENTITY
grep -Fxq "native_binary_sha256=$NATIVE" "$OLD/src/$INFO" || fail BUILD_INFO_NATIVE
grep -Fxq "build_b_sha256=$NATIVE" "$OLD/src/$INFO" || fail BUILD_INFO_AB
# Read exact actual needed values; compare against unchanged build recipe.
NEEDED=$(sed -n 's/^needed=//p' "$OLD/src/$INFO")
ACTUAL=$(readelf -d "$OLD/build/a/comelit-v4" | sed -n 's/.*Shared library: \[\(.*\)\]/\1/p' | sort | paste -sd, -)
[[ "$NEEDED" == "$ACTUAL" ]] || fail NEEDED
printf 'RETAINED_NATIVE_AND_ZIP=PASS\nNEEDED=%s\n' "$NEEDED"

git -C "$REPO" fetch --no-tags --no-recurse-submodules origin "refs/heads/$BRANCH" >"$WORK/fetch.log" 2>&1 || fail FETCH
[[ "$(git -C "$REPO" rev-parse FETCH_HEAD)" == "$CANDIDATE" ]] || fail HEAD
[[ "$(git -C "$REPO" rev-parse "$CANDIDATE^{tree}")" == "$TREE" ]] || fail TREE
[[ "$(git -C "$REPO" rev-parse "$CANDIDATE^")" == "$PARENT" ]] || fail PARENT
[[ "$(git -C "$REPO" diff --name-only "$PARENT" "$CANDIDATE")" == "$TEST" ]] || fail SCOPE

# Isolated actual Git checkout, not git archive; preserve historical proof inputs.
git clone --shared --no-checkout -- "$REPO" "$WORK/src" >"$WORK/clone.log" 2>&1 || fail CLONE
g() { git -C "$WORK/src" "$@"; }
g checkout --detach "$CANDIDATE" >"$WORK/checkout.log" 2>&1 || fail CHECKOUT
ALT=$(cat "$WORK/src/.git/objects/info/alternates")
[[ "$ALT" == /* && "$ALT" != *$'\n'* && -d "$ALT" ]] || fail GIT_ALTERNATE
[[ "$ALT" == "$(git -C "$REPO" rev-parse --path-format=absolute --git-path objects)" ]] || fail GIT_ALTERNATE_IDENTITY
g cat-file -e dcb85f8ff28e218f4dc81af0da4d6d5302d43cee^{commit} || fail HISTORICAL_GIT
g diff --exit-code "$BASE" "$CANDIDATE" -- .dev/hermes-dev.yaml safety-poc/scripts/dev_v2_offline_safety.sh || fail BASE_POLICY_DRIFT

copy_exact() {
    local mode="$1" blob="$2" path="$3"
    [[ "$(g hash-object --no-filters "$OLD/src/$path")" == "$blob" ]] || fail PACKAGE_BLOB
    install -m "$mode" "$OLD/src/$path" "$WORK/src/$path"
    g add -- "$path"
    [[ "$(g rev-parse ":$path")" == "$blob" ]] || fail PACKAGE_INDEX
}
copy_exact 644 2373c36ca69987fc3c1d861f13e95c6217d4e35d .github/workflows/comelit-candidate-package.yml
copy_exact 644 d96c45d86f1b108f1b68d5003a846b3eb622902e custom_components/comelit/manifest.json
copy_exact 755 433eaa173f618a52d5e2be5148af56137cc69d79 custom_components/comelit/native/comelit-v4
copy_exact 644 95c3b5635bf1ceb33d3042b2c47f6a5e5ec57beb "$INFO"
[[ "$(g diff --cached --name-only "$CANDIDATE")" == $'.github/workflows/comelit-candidate-package.yml\ncustom_components/comelit/manifest.json\ncustom_components/comelit/native/comelit-v4\nsafety-poc/research/media/v1/P134_BUILD_INFO.txt' ]] || fail PACKAGE_SCOPE
g diff --cached --check
PACKAGED_TREE=$(g write-tree)
printf 'PACKAGED_TREE=%s\n' "$PACKAGED_TREE"
# Reconstruct prior package tree with only P117 test reverted in a spare index.
(
    export GIT_INDEX_FILE="$WORK/prior.index"
    g read-tree "$PACKAGED_TREE"
    g update-index --cacheinfo "100644,$(g rev-parse "$PARENT:$TEST"),$TEST"
    [[ "$(g write-tree)" == "$PREVIOUS_TREE" ]]
) || fail PREVIOUS_TREE_RECONSTRUCTION
g diff --exit-code
printf 'PACKAGE_TREE_IDENTITY=PASS\nSOURCE_ONLY_TEST_DELTA=PASS\n'

# Bind read-only historical objects at the same absolute alternate path.
# /tmp must be executable: existing tests create temporary native fixtures.
# Explicit preflight also verifies Git history is visible inside the container.
rc=0
timeout --kill-after=20s 960s docker --host unix:///var/run/docker.sock run --rm --pull never --init \
    --cidfile "$WORK/container.cid" --network none --cap-drop ALL \
    --security-opt no-new-privileges --security-opt apparmor=unconfined \
    --user "$(id -u):$(id -g)" --read-only \
    --tmpfs /tmp:rw,exec,nosuid,nodev,size=1g \
    --pids-limit 512 --cpus 1.0 --memory 5g --shm-size 1g \
    -v "$WORK/src:/candidate:ro" -v "$ALT:$ALT:ro" -w /candidate \
    -e HOME=/tmp/home -e XDG_CONFIG_HOME=/tmp/home/xdg \
    -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPYCACHEPREFIX=/tmp/pycache \
    -e PYTHONUNBUFFERED=1 -e PYTHONFAULTHANDLER=1 \
    --entrypoint /bin/sh "$IMAGE" -euc '
        mkdir -p "$HOME" "$XDG_CONFIG_HOME"
        awk '\''$2=="/tmp" {print "TMP_MOUNT=" $4}'\'' /proc/mounts
        python3.12 -c "import os,tempfile,subprocess; from pathlib import Path; p=Path(tempfile.mkdtemp()) / \"exec-check\"; p.write_text(\"#!/bin/sh\nexit 0\n\"); p.chmod(0o700); assert os.access(p,os.X_OK); subprocess.run([str(p)],check=True); print(\"TMP_EXEC=PASS\")"
        git cat-file -e dcb85f8ff28e218f4dc81af0da4d6d5302d43cee^{commit}
        git show dcb85f8ff28e218f4dc81af0da4d6d5302d43cee:safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c >/dev/null
        printf "GIT_HISTORY=PASS\n"
        command -v timeout >/dev/null
        timeout --kill-after=15s 900s sh safety-poc/scripts/dev_v2_offline_safety.sh
        printf "OFFLINE_SAFETY=PASS\n"
    ' >"$LOG" 2>&1 || rc=$?
printf 'CHECK_EXIT_CODE=%s\nCHECK_LOG=%s\nCHECK_LOG_SHA256=%s\n' "$rc" "$LOG" "$(sha "$LOG")"
grep -E '^(TMP_MOUNT=|TMP_EXEC=|GIT_HISTORY=|OFFLINE_SAFETY=|Ran [0-9]+ tests|OK|FAILED|FAIL:|ERROR:)' "$LOG" | tail -n 25 || true
if [[ "$rc" != 0 ]]; then
    printf 'RESULT=LOCAL_OFFLINE_FAIL_OR_TIMEOUT\n'
    tail -n 35 "$LOG"
else
    printf 'RESULT=LOCAL_OFFLINE_PASS\n'
fi
printf 'PACKAGED_TREE=%s\nNATIVE_REBUILT=NO\nOFFICIAL_VERIFY=NOT_RUN\nCRITIC=NOT_RUN\n' "$PACKAGED_TREE"
exit "$rc"
