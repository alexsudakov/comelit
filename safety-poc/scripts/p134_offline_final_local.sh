#!/usr/bin/env bash
# Direct CT122 local diagnostics. No native rebuild, HA, publication or roles.
set -Eeuo pipefail
umask 077
export LC_ALL=C GIT_NO_REPLACE_OBJECTS=1
PREV=/var/tmp/p134-offline.9KpCHp
REPO=/home/hermes/tmp/comelit-p133
BRANCH=candidate/p134-offline-provenance-20261210
CANDIDATE=b104a4baef885fda9b813c3a0eeaada10d4ff409
TREE=6aa41e4be12dc94adf48193ce4a671ab38016391
PARENT=a0fcb1066a6d34657de5baa57d00d975fabd562b
BASE=4933c98ab4f4ff5c0f176ccddc187680678b728f
PREVIOUS_TREE=3488676ceec5545af0762f4f109a34fdc51ed90e
IMAGE=sha256:27dfc103472981531d590a4e830acf804d4cd7afbba7d14b05f4c35ac783c242
NATIVE=a855f84841507795d2dcd90106ac169ac42db83122b4a7d98c9e1d823172703a
INFO=safety-poc/research/media/v1/P134_BUILD_INFO.txt
fail() { printf 'RESULT=BLOCKED_%s\n' "$1"; exit 2; }
sha() { sha256sum -- "$1" | cut -d' ' -f1; }
d() { docker --host unix:///var/run/docker.sock "$@"; }
[[ "$(id -un)" == hermes ]] || fail EXECUTION_USER
[[ ! -e /home/hermes/.hermes/ESTOP ]] || fail ESTOP
[[ "$(sha "$PREV/offline.log")" == 8d275b0c2b5f590604863d47799010e51fbe6184776aa181a24a4142d4470f51 ]] || fail PRIOR_LOG
[[ "$(d image inspect --format '{{.Id}}' "$IMAGE")" == "$IMAGE" ]] || fail IMAGE
WORK=$(mktemp -d /var/tmp/p134-local-final.XXXXXX)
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
    printf 'NATIVE_REBUILT=NO\nHA_CHANGED=NO\nLIVE_PROTOCOL_IO=NONE\nPUSH=NO\nOFFICIAL_VERIFY=NOT_RUN\nCRITIC=NOT_RUN\nEXIT_CODE=%s\n' "$rc"
}
trap cleanup EXIT
trap 'printf "ERROR_LINE=%s\n" "$LINENO"' ERR
printf 'WORK=%s\nCANDIDATE=%s\n' "$WORK" "$CANDIDATE"
git -C "$REPO" fetch --no-tags --no-recurse-submodules origin "refs/heads/$BRANCH"
[[ "$(git -C "$REPO" rev-parse FETCH_HEAD)" == "$CANDIDATE" ]] || fail HEAD
[[ "$(git -C "$REPO" rev-parse "$CANDIDATE^")" == "$PARENT" ]] || fail PARENT
[[ "$(git -C "$REPO" rev-parse "$CANDIDATE^{tree}")" == "$TREE" ]] || fail TREE
TEST_LIST=$(printf '%s\n' \
    safety-poc/tests/test_issue319_media_owner_call_adapter.py \
    safety-poc/tests/test_p116_observability_success_path.py \
    safety-poc/tests/test_p116_r60_post_call_fast_recovery.py)
[[ "$(git -C "$REPO" diff --name-only "$PARENT" "$CANDIDATE")" == "$TEST_LIST" ]] || fail TEST_SCOPE
# Standard Git checkout permissions for tracked executables. WORK remains 0700.
(
    umask 022
    git clone --shared --no-checkout -- "$REPO" "$WORK/src"
    git -C "$WORK/src" checkout --detach "$CANDIDATE"
)
g() { git -C "$WORK/src" "$@"; }
ALT=$(cat "$WORK/src/.git/objects/info/alternates")
[[ "$ALT" == "$(git -C "$REPO" rev-parse --path-format=absolute --git-path objects)" && -d "$ALT" ]] || fail ALTERNATE
g diff --quiet "$BASE" "$CANDIDATE" -- .dev/hermes-dev.yaml safety-poc/scripts/dev_v2_offline_safety.sh || fail BASE_POLICY
copy_exact() {
    local mode="$1" blob="$2" path="$3"
    [[ "$(g hash-object --no-filters "$PREV/src/$path")" == "$blob" ]] || fail PACKAGE_BLOB
    install -m "$mode" "$PREV/src/$path" "$WORK/src/$path"
    g add -- "$path"
    [[ "$(g rev-parse ":$path")" == "$blob" ]] || fail PACKAGE_INDEX
}
copy_exact 644 2373c36ca69987fc3c1d861f13e95c6217d4e35d .github/workflows/comelit-candidate-package.yml
copy_exact 644 d96c45d86f1b108f1b68d5003a846b3eb622902e custom_components/comelit/manifest.json
copy_exact 755 433eaa173f618a52d5e2be5148af56137cc69d79 custom_components/comelit/native/comelit-v4
copy_exact 644 95c3b5635bf1ceb33d3042b2c47f6a5e5ec57beb "$INFO"
[[ "$(g diff --cached --name-only "$CANDIDATE")" == $'.github/workflows/comelit-candidate-package.yml\ncustom_components/comelit/manifest.json\ncustom_components/comelit/native/comelit-v4\nsafety-poc/research/media/v1/P134_BUILD_INFO.txt' ]] || fail PACKAGE_SCOPE
g diff --quiet
g diff --cached --check
[[ -z "$(g ls-files --others --exclude-standard)" ]] || fail UNTRACKED
PACKAGED_TREE=$(g write-tree)
(
    export GIT_INDEX_FILE="$WORK/prior.index"
    g read-tree "$PACKAGED_TREE"
    while IFS= read -r path; do
        g update-index --cacheinfo "100644,$(g rev-parse "$PARENT:$path"),$path"
    done <<< "$TEST_LIST"
    [[ "$(g write-tree)" == "$PREVIOUS_TREE" ]]
) || fail PREVIOUS_TREE_RECONSTRUCTION
for file in comelit-media comelit-v4; do
    [[ "$(stat -c %a "$WORK/src/custom_components/comelit/native/$file")" == 755 ]] || fail NATIVE_MODE
done
[[ "$(sha "$WORK/src/custom_components/comelit/native/comelit-v4")" == "$NATIVE" ]] || fail NATIVE_SHA
[[ "$(sha "$WORK/src/custom_components/comelit/native/comelit-media")" == b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab ]] || fail MEDIA_SHA
printf 'PACKAGE_TREE_IDENTITY=PASS\nPACKAGED_TREE=%s\nNATIVE_MODE=PASS\n' "$PACKAGED_TREE"
printf 'OFFLINE_SAFETY=STARTED\n'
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
        python3.12 -c "import os,tempfile,subprocess; from pathlib import Path; p=Path(tempfile.mkdtemp()) / \"exec-check\"; p.write_text(\"#!/bin/sh\nexit 0\n\"); p.chmod(0o700); assert os.access(p,os.X_OK); subprocess.run([str(p)],check=True); print(\"TMP_EXEC=PASS\")"
        git cat-file -e dcb85f8ff28e218f4dc81af0da4d6d5302d43cee^{commit}
        printf "GIT_HISTORY=PASS\n"
        timeout --kill-after=15s 900s sh safety-poc/scripts/dev_v2_offline_safety.sh
        printf "OFFLINE_SAFETY=PASS\n"
    ' 2>&1 | tee "$LOG" | awk '/^(TMP_EXEC=|GIT_HISTORY=|OFFLINE_SAFETY=|Ran [0-9]+ tests|OK|FAILED|FAIL:|ERROR:)/ {print; fflush()}' || rc=$?
printf 'CHECK_EXIT_CODE=%s\nCHECK_LOG=%s\nCHECK_LOG_SHA256=%s\n' "$rc" "$LOG" "$(sha "$LOG")"
if [[ "$rc" != 0 ]]; then
    printf 'RESULT=LOCAL_OFFLINE_FAIL_OR_TIMEOUT\n'
    tail -n 50 "$LOG"
else
    grep -Fxq 'OFFLINE_SAFETY=PASS' "$LOG" || fail PASS_MARKER
    printf 'RESULT=LOCAL_OFFLINE_PASS\n'
fi
printf 'PACKAGED_TREE=%s\nCHECKOUT=%s/src\n' "$PACKAGED_TREE" "$WORK"
exit "$rc"
