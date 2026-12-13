#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
export LC_ALL=C GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null GIT_TERMINAL_PROMPT=0
export GIT_LFS_SKIP_SMUDGE=1
repo=https://github.com/alexsudakov/comelit.git
candidate=df0c4f6b4a5b8c5dc652c04f9cb59cf39d34626f
tree=459da67cf871734af0c34b026b60c2cb82a0246d
branch=dev/p136-d1-d2-corrective-20261213
closure=/home/hermes/musl-apk-closure-p80
manifest=$closure/MANIFEST.sha256
manifest_sha=6da07d55894e45dab3be425b90761ea88c121dbfe89871743ef16212b3c85cc1
image=sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b
recipe=safety-poc/research/media/v1/build_p128_unified_transport.sh
recipe_sha=07def1217507051878ece3d62b8923057ce2ec55332ff18a89ed14da78f583a4
stage=preflight
work=none
trap 'rc=$?; if (( rc )); then printf "P136_BUILD=FAIL\nSTAGE=%s\nEXIT_CODE=%s\nWORK_DIR=%s\n" "$stage" "$rc" "$work"; fi; printf "HERMES_INVOCATIONS=0\nHA_MUTATION=NO\nNEW_PHYSICAL_TESTS=0\nP137=NOT_STARTED\n"' EXIT
for tool in git python3 docker readelf sha256sum cmp timeout awk sed sort paste diff realpath; do
    command -v "$tool" >/dev/null || { printf 'MISSING_TOOL=%s\n' "$tool"; exit 2; }
done
[[ "$(uname -m)" == x86_64 ]]
[[ -f "$manifest" ]]
printf '%s  %s\n' "$manifest_sha" "$manifest" | sha256sum --strict -c -
[[ "$(docker image inspect --format '{{.Id}}' "$image")" == "$image" ]]
printf 'BUILD_INPUTS=PASS\n'
work=$(mktemp -d /var/tmp/comelit-p136-d1d2.XXXXXXXX)
printf 'WORK_DIR=%s\n' "$work"
stage=fetch
git init -q "$work/source"
git -C "$work/source" remote add origin "$repo"
timeout 180 git -C "$work/source" fetch --depth=1 --no-tags origin "refs/heads/$branch"
[[ "$(git -C "$work/source" rev-parse FETCH_HEAD)" == "$candidate" ]]
git -C "$work/source" -c core.hooksPath=/dev/null checkout --detach "$candidate"
cd "$work/source"
stage=identity
[[ "$(git rev-parse HEAD)" == "$candidate" ]]
[[ "$(git rev-parse 'HEAD^{tree}')" == "$tree" ]]
[[ -z "$(git status --porcelain --untracked-files=all)" ]]
printf '%s  %s\n' "$recipe_sha" "$recipe" | sha256sum --strict -c -
printf 'CANDIDATE=%s\nTREE=%s\nIDENTITY=PASS\n' "$candidate" "$tree"
stage=build_and_harness
if timeout 1200 env APK_CLOSURE="$closure" APK_SHA256SUMS="$manifest" RUN_ROOT="$work/build" bash "$recipe" --verify-harness >"$work/build.log" 2>&1; then
    printf 'BUILD_RECIPE=PASS\n'
else
    rc=$?
    grep -E 'error:|Assertion.*failed|[A-Za-z0-9_]+=FAIL' "$work/build.log" | tail -n 25 || true
    exit "$rc"
fi
stage=readback
cat "$work/build/P128_BUILD_INFO.txt"
for marker in P136_NATIVE_EXPLICIT_EXIT P136_NATIVE_EXIT_TIMEOUT_MEDIA_ONLY P136_NATIVE_EXIT_PEER_CROSSING P136_NATIVE_EXIT_REPLACEMENT; do
    grep -Fxq "$marker=PASS" "$work/build.log"
    printf '%s=PASS\n' "$marker"
done
[[ -z "$(git status --porcelain --untracked-files=all)" ]]
printf 'P136_BUILD=PASS\nCOMPILED_HARNESS=PASS\nPACKAGED_BINARY_CHANGED=NO\nINDEPENDENT_VERIFY=NOT_RUN\n'
