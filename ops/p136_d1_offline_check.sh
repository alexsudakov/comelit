#!/usr/bin/env bash
# Independent repository-only test. No Hermes agent, live HA, or device access.
set -euo pipefail
umask 077
CANDIDATE=1c2226b6528350ad8c6d2eb9307cd2a21bf4a114
TREE=62add87f9c364138864886c11b506c5907f26d9b
BASE=b3ffbf61f2d1b42e8cf6f5041c940ed85afbe8d5
# Existing operator test image, not an asserted Comelit native VERIFY receipt.
IMAGE=${P136_IMAGE_ID:-sha256:27dfc103472981531d590a4e830acf804d4cd7afbba7d14b05f4c35ac783c242}
[[ $EUID -eq 0 && -x /usr/sbin/pct ]] || { echo PROXMOX_ROOT_REQUIRED; exit 2; }
[[ $IMAGE =~ ^sha256:[0-9a-f]{64}$ ]] || { echo INVALID_IMAGE_ID; exit 2; }
pct exec 122 -- bash -s -- "$CANDIDATE" "$TREE" "$BASE" "$IMAGE" <<'CT'
set -euo pipefail
umask 077
candidate=$1 tree=$2 base=$3 image=$4
work=$(mktemp -d /var/tmp/comelit-p136-d1.XXXXXXXX)
mkdir "$work/home" "$work/source"
src=$work/source
export HOME="$work/home" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0
export GIT_CONFIG_COUNT=0
unset GIT_CONFIG_PARAMETERS GIT_DIR GIT_WORK_TREE GIT_SSH_COMMAND || true
printf 'WORK=%s\nCANDIDATE=%s\nTREE=%s\n' "$work" "$candidate" "$tree"
git -C "$src" init -q
git -C "$src" -c credential.helper= fetch --quiet --depth=1 --no-tags https://github.com/alexsudakov/comelit.git "$candidate" "$base"
git -C "$src" -c advice.detachedHead=false checkout -q --detach "$candidate"
[[ $(git -C "$src" rev-parse HEAD) == "$candidate" ]]
[[ $(git -C "$src" rev-parse 'HEAD^{tree}') == "$tree" ]]
git -C "$src" diff --check "$base" "$candidate"
echo CANDIDATE_IDENTITY=PASS
if ! command -v docker >/dev/null || ! docker image inspect "$image" >/dev/null 2>&1; then
  echo OFFLINE_ENVIRONMENT=BLOCKED_PINNED_IMAGE_MISSING
  if command -v docker >/dev/null; then docker image ls --no-trunc --format '{{.ID}}' | sort -u; fi
  echo HERMES_INVOCATIONS=0
  echo HA_MUTATION=NO
  exit 2
fi
[[ $(docker image inspect --format '{{.Id}}' "$image") == "$image" ]]
# Only this fresh repository is mounted. No host configuration, sockets, secrets,
# media, HA or existing checkouts. The image is never pulled.
echo "INDEPENDENT_OFFLINE_IMAGE=$image"
set +e
timeout 1200 docker run --rm --pull never --network none --read-only \
  --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,exec,nosuid,nodev,size=2g \
  -e HOME=/tmp -e PYTHONPYCACHEPREFIX=/tmp/pycache -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$src:/repo:ro" -w /repo --entrypoint /bin/sh "$image" -ec '
    python3.12 --version
    python3.12 -m pytest -q -p no:cacheprovider tests/miniapp
    python3.12 -m compileall -q custom_components/comelit/miniapp tests/miniapp
    node --check custom_components/comelit/frontend/miniapp/host.js
    node --check custom_components/comelit/frontend/miniapp/webcodecs.js
    node --check custom_components/comelit/frontend/miniapp/vendor/hls.min.js
    node --check custom_components/comelit/frontend/comelit-card.js
  ' >"$work/test.log" 2>&1
rc=$?
set -e
cat "$work/test.log"
[[ $(git -C "$src" rev-parse 'HEAD^{tree}') == "$tree" ]]
[[ -z $(git -C "$src" status --porcelain --untracked-files=all) ]]
echo "TEST_LOG=$work/test.log"
sha256sum "$work/test.log"
echo "OFFLINE_EXIT_CODE=$rc"
echo HERMES_INVOCATIONS=0
echo HA_MUTATION=NO
echo NATIVE_VERIFY_RECEIPT=NONE
echo INDEPENDENT_CRITIC=NOT_RUN
exit "$rc"
CT
