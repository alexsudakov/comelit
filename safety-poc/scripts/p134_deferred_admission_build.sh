#!/usr/bin/env bash
# P134 local-only candidate build, packaging and diagnostics on CT122.
# No HA, live protocol, push, PR, role invocation, deployment or Codex.
set -Eeuo pipefail
umask 077
export LC_ALL=C GIT_NO_REPLACE_OBJECTS=1 GIT_OPTIONAL_LOCKS=0
REPO=/home/hermes/tmp/comelit-p133
BRANCH=candidate/p134-deferred-admission-20261210
BASE=a7b6c698932dd2efdd45e888d23ecb7d83faed39
CANDIDATE=f404e2001964890ad1b4d26c6bde311f126866d3
TREE=6f807ca6e4bdbef28f83134a0296b7e25a95d9d1
MEDIA=safety-poc/research/media/v1
CHECK_IMAGE=sha256:27dfc103472981531d590a4e830acf804d4cd7afbba7d14b05f4c35ac783c242
export APK_CLOSURE=/home/hermes/musl-apk-closure-p80
export APK_SHA256SUMS="$APK_CLOSURE/MANIFEST.sha256"
trap 'rc=$?; printf "HA_CHANGED=NO\nLIVE_PROTOCOL_IO=NONE\nPUSH=NO\nDEPLOYMENT=NONE\nEXIT_CODE=%s\n" "$rc"' EXIT
fail() { printf 'RESULT=BLOCKED_%s\n' "$1"; exit 2; }
sha() { sha256sum -- "$1" | cut -d' ' -f1; }
g() { git -C "$REPO" "$@"; }
[[ "$(id -un)" == hermes ]] || fail EXECUTION_USER
[[ ! -e /home/hermes/.hermes/ESTOP ]] || fail ESTOP
[[ -d "$REPO" ]] || fail REPO
WORK=$(mktemp -d /var/tmp/p134-b35.XXXXXX)
LOG="$WORK/build.log"
printf 'WORK=%s\nCANDIDATE=%s\nTREE=%s\n' "$WORK" "$CANDIDATE" "$TREE"
g fetch --no-tags --no-recurse-submodules origin "refs/heads/$BRANCH" >"$WORK/fetch.log" 2>&1 || fail FETCH
[[ "$(g rev-parse FETCH_HEAD)" == "$CANDIDATE" ]] || fail HEAD
[[ "$(g rev-parse "$CANDIDATE^")" == "$BASE" ]] || fail PARENT
[[ "$(g rev-parse "$CANDIDATE^{tree}")" == "$TREE" ]] || fail TREE
[[ "$(g diff --name-only --no-renames "$BASE" "$CANDIDATE")" == $'safety-poc/research/media/v1/entrance_p128_preview.c\nsafety-poc/research/media/v1/entrance_p128_unified_transport_transform.py\nsafety-poc/tests/native/p128_unified_transport_harness.c' ]] || fail DIFF_SCOPE
[[ "$(sha "$APK_SHA256SUMS")" == 6da07d55894e45dab3be425b90761ea88c121dbfe89871743ef16212b3c85cc1 ]] || fail APK_MANIFEST
[[ "$(docker --host unix:///var/run/docker.sock image inspect --format '{{.Id}}' "$CHECK_IMAGE" 2>/dev/null)" == "$CHECK_IMAGE" ]] || fail PYTHON_IMAGE
mkdir "$WORK/src"
g archive "$CANDIDATE" | tar -x -C "$WORK/src"
export RUN_ROOT="$WORK/build"
BUILDER="$WORK/src/$MEDIA/build_p128_unified_transport.sh"
bash -n "$BUILDER" || fail BUILD_SCRIPT_SYNTAX
printf 'CANDIDATE_IDENTITY=PASS\nAPK_MANIFEST=PASS\nBUILD_SCRIPT_SYNTAX=PASS\n'
rc=0
bash "$BUILDER" --verify-harness >"$LOG" 2>&1 || rc=$?
printf 'BUILD_EXIT_CODE=%s\nBUILD_LOG=%s\nBUILD_LOG_SHA256=%s\n' "$rc" "$LOG" "$(sha "$LOG")"
if [[ "$rc" != 0 ]]; then
    printf 'RESULT=NATIVE_BUILD_OR_HARNESS_FAIL\n'
    grep -E '^P134_NATIVE_[A-Z_]+=PASS$|error:|Error:|Traceback|Assertion|assertion|Aborted|GATE=FAIL' "$LOG" | tail -n 25 || true
    exit "$rc"
fi
for key in CONTROL_REGRESSION DEFERRED_WITHDRAWAL PARTIAL_STOP_REPLACEMENT; do
    grep -Fxq "P134_NATIVE_$key=PASS" "$LOG" || fail NATIVE_REGRESSION_MARKER
done
NATIVE_SHA=$(sha "$RUN_ROOT/a/comelit-v4")
[[ "$NATIVE_SHA" == "$(sha "$RUN_ROOT/b/comelit-v4")" ]] || fail NATIVE_AB
INFO="$RUN_ROOT/P128_BUILD_INFO.txt"
grep -Fxq "native_binary_sha256=$NATIVE_SHA" "$INFO" || fail BUILD_INFO
grep -Fxq "build_b_sha256=$NATIVE_SHA" "$INFO" || fail BUILD_INFO_B
grep -Fxq "preview_source_sha256=$(sha "$WORK/src/$MEDIA/entrance_p128_preview.c")" "$INFO" || fail PREVIEW_SOURCE
grep -Fxq "transform_sha256=$(sha "$WORK/src/$MEDIA/entrance_p128_unified_transport_transform.py")" "$INFO" || fail TRANSFORM_SOURCE
grep -Fxq "harness_source_sha256=$(sha "$WORK/src/safety-poc/tests/native/p128_unified_transport_harness.c")" "$INFO" || fail HARNESS_SOURCE
printf 'NATIVE_BUILD=PASS\nDETERMINISTIC_BUILD_AB=PASS\nNATIVE_HARNESS=PASS\n'
grep -E '^P134_NATIVE_[A-Z_]+=PASS$' "$LOG"
cat "$INFO"
# Prepare a local-only b35 tree from actual build bytes. Never edit the original
# checkout. Do not copy hashes from a previous native build.
install -m 755 "$RUN_ROOT/a/comelit-v4" "$WORK/src/custom_components/comelit/native/comelit-v4"
install -m 644 "$INFO" "$WORK/src/$MEDIA/P134_BUILD_INFO.txt"
python3 - "$WORK/src" "$NATIVE_SHA" <<'PY'
import hashlib, json, re, sys
from pathlib import Path
root = Path(sys.argv[1])
digest = sys.argv[2]
assert re.fullmatch(r"[0-9a-f]{64}", digest)
binary = root / "custom_components/comelit/native/comelit-v4"
assert hashlib.sha256(binary.read_bytes()).hexdigest() == digest
manifest = root / "custom_components/comelit/manifest.json"
text = manifest.read_text(encoding="utf-8")
assert json.loads(text)["version"] == "1.7.32b34"
old = '"version": "1.7.32b34"'
assert text.count(old) == 1
manifest.write_text(text.replace(old, '"version": "1.7.32b35"'), encoding="utf-8")
workflow = root / ".github/workflows/comelit-candidate-package.yml"
text = workflow.read_text(encoding="utf-8")
old = "325b20947dcb7d8eccb1f399ddfd976f240c6009e3eb9bd2e08f7c073519efb5"
assert text.count(old) == 1
text = text.replace(old, digest)
workflow.write_text(text, encoding="utf-8")
# Execute the existing workflow's exact inline packaging code after updating
# its single native pin. Do not implement an alternate ZIP recipe.
parts = text.split("          python3 - <<'PY'\n")
assert len(parts) == 2
body, tail = parts[1].split("\n          PY\n", 1)
lines = body.splitlines()
assert all(not line or line.startswith("          ") for line in lines)
code = "\n".join(line[10:] for line in lines) + "\n"
compile(code, "<package-workflow>", "exec")
(root.parent / "package_workflow.py").write_text(code, encoding="utf-8")
PY
# Compute the exact local tree using isolated Git objects and index.
# The historical repository is an alternate object source, never the write target.
ALT=$(g rev-parse --path-format=absolute --git-path objects)
mkdir -p "$WORK/objects/info" "$WORK/objects/pack"
(
    export GIT_OBJECT_DIRECTORY="$WORK/objects"
    export GIT_ALTERNATE_OBJECT_DIRECTORIES="$ALT"
    export GIT_INDEX_FILE="$WORK/package.index"
    g read-tree "$CANDIDATE"
    add_path() {
        local mode="$1" path="$2" oid
        oid=$(g hash-object -w --no-filters "$WORK/src/$path")
        g update-index --add --cacheinfo "$mode,$oid,$path"
        printf '%s %s %s\n' "$mode" "$oid" "$path"
    }
    add_path 100644 .github/workflows/comelit-candidate-package.yml
    add_path 100644 custom_components/comelit/manifest.json
    add_path 100755 custom_components/comelit/native/comelit-v4
    add_path 100644 "$MEDIA/P134_BUILD_INFO.txt"
    [[ "$(g diff --cached --name-only --no-renames "$CANDIDATE" --)" == $'.github/workflows/comelit-candidate-package.yml\ncustom_components/comelit/manifest.json\ncustom_components/comelit/native/comelit-v4\nsafety-poc/research/media/v1/P134_BUILD_INFO.txt' ]] || fail PACKAGE_DIFF_SCOPE
    g diff --cached --check "$CANDIDATE" --
    g write-tree >"$WORK/package.tree"
) >"$WORK/package-tree.log" 2>&1 || fail PACKAGE_TREE
PACKAGE_TREE=$(cat "$WORK/package.tree")
[[ "$PACKAGE_TREE" =~ ^[0-9a-f]{40}$ ]] || fail PACKAGE_TREE_FORMAT
printf 'PACKAGE_TREE=%s\nPACKAGE_TREE_LOG=%s\nPACKAGE_TREE_LOG_SHA256=%s\n' "$PACKAGE_TREE" "$WORK/package-tree.log" "$(sha "$WORK/package-tree.log")"
cat "$WORK/package-tree.log"
# Run the pinned existing package workflow code against this local tree.
rc=0
(cd "$WORK/src" && python3 "$WORK/package_workflow.py") >"$WORK/package.log" 2>&1 || rc=$?
printf 'PACKAGE_EXIT_CODE=%s\nPACKAGE_LOG=%s\nPACKAGE_LOG_SHA256=%s\n' "$rc" "$WORK/package.log" "$(sha "$WORK/package.log")"
if [[ "$rc" != 0 ]]; then
    printf 'RESULT=LOCAL_PACKAGE_FAIL\n'
    tail -n 12 "$WORK/package.log"
    exit "$rc"
fi
cat "$WORK/package.log"
# Local diagnostics, not the protected VERIFY role. Re-run the base-owned
# suite on the new packaged tree; the previous Mini App PASS was a different tree.
PYLOG="$WORK/checks.log"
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
    -e 'PYTEST_ADDOPTS=-p no:cacheprovider' \
    --entrypoint /bin/sh "$CHECK_IMAGE" -euc '
        mkdir -p "$HOME" "$XDG_CONFIG_HOME"
        printf "CHECK_CONTAINER_STARTED=YES\n"
        python3.12 -m pytest -q tests/miniapp
        printf "MINIAPP_TESTS=PASS\n"
        python3.12 -m compileall -q custom_components/comelit/miniapp tests/miniapp
        printf "PYTHON_COMPILE=PASS\n"
        node --check custom_components/comelit/frontend/miniapp/host.js
        node --check custom_components/comelit/frontend/miniapp/webcodecs.js
        node --check custom_components/comelit/frontend/miniapp/vendor/hls.min.js
        node --check custom_components/comelit/frontend/comelit-card.js
        printf "JS_SYNTAX=PASS\n"
        sh safety-poc/scripts/dev_v2_offline_safety.sh
        printf "OFFLINE_SAFETY=PASS\n"
    ' >"$PYLOG" 2>&1 || rc=$?
if [[ "$rc" == 0 ]]; then
    printf 'RESULT=LOCAL_B35_CHECKS_PASS\n'
else
    printf 'RESULT=LOCAL_B35_CHECKS_FAIL\n'
fi
printf 'CHECK_EXIT_CODE=%s\nCHECK_LOG=%s\nCHECK_LOG_SHA256=%s\nPACKAGE_TREE=%s\nNATIVE_SHA256=%s\n' "$rc" "$PYLOG" "$(sha "$PYLOG")" "$PACKAGE_TREE" "$NATIVE_SHA"
grep -E '^(CHECK_CONTAINER_STARTED=YES|MINIAPP_TESTS=PASS|PYTHON_COMPILE=PASS|JS_SYNTAX=PASS|OFFLINE_SAFETY=PASS|[0-9]+ passed|Ran [0-9]+ tests|OK \(skipped=[0-9]+\)|FAILED \(|FAILED tests/miniapp/|ERROR tests/miniapp/)' "$PYLOG" | tail -n 20 || true
printf 'OFFICIAL_VERIFY=NOT_RUN\nCRITIC=NOT_RUN\nBROWSER_CHECKS=NOT_RUN\nPHYSICAL_ACCEPTANCE=NOT_RUN\n'
exit "$rc"
