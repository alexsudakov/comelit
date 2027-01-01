#!/usr/bin/env bash
# Host build recipe. The optional harness run is intended for VERIFY.
set -Eeuo pipefail
umask 077
export LC_ALL=C

media="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd -- "$media/../../../.." && pwd)"
source="$repo/safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c"
transform="$media/entrance_p128_unified_transport_transform.py"
harness="$repo/safety-poc/tests/native/p128_unified_transport_harness.c"
base_sha=5827d9fd043b85fc0c59a31661a1a125c6b239771e2a70c3e5afdd95f1a03c73
r68_sha=566ff0e554f3f2b1c7b2c89bfc1b7b3cdbb0d40a0c1eeba79500ad6f20cba420
image=sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b
interpreter=/lib/ld-musl-x86_64.so.1
needed=libc.musl-x86_64.so.1,libglib-2.0.so.0,libgobject-2.0.so.0,libnice.so.10
: "${APK_CLOSURE:?Set APK_CLOSURE to the pinned offline musl APK directory}"
: "${APK_SHA256SUMS:?Set APK_SHA256SUMS to its trusted SHA256 manifest}"
: "${RUN_ROOT:?Set RUN_ROOT to a fresh host build output directory}"
[[ $# == 0 || ($# == 1 && "$1" == --verify-harness) ]]

sha() { sha256sum "$1" | awk '{print $1}'; }
[[ "$(sha "$source")" == "$base_sha" ]]
[[ "$(docker image inspect --format '{{.Id}}' "$image")" == "$image" ]]
apk_dir="$(cd -- "$APK_CLOSURE" && pwd)"
apk_manifest="$(realpath -- "$APK_SHA256SUMS")"
(
    cd -- "$apk_dir"
    sha256sum --strict -c "$apk_manifest"
    diff <(printf '%s\n' *.apk | sort) \
        <(awk '{sub(/^\*/, "", $2); sub(/^\.\//, "", $2); print $2}' "$apk_manifest" | sort)
)

mkdir -- "$RUN_ROOT"
run_root="$(cd -- "$RUN_ROOT" && pwd)"
for slot in a b; do
    mkdir "$run_root/$slot"
    PYTHONDONTWRITEBYTECODE=1 python3 "$transform" \
        --source "$source" --output "$run_root/$slot/comelit-v4.c"
    cp -- "$harness" "$run_root/$slot/"
    docker run --rm --pull never --security-opt apparmor=unconfined --network none \
        -v "$run_root/$slot:/build" -v "$apk_dir:/pkgs:ro" \
        "$image" /bin/sh -euc '
            apk add --no-network --allow-untrusted /pkgs/*.apk >/dev/null
            cd /build
            export LC_ALL=C
            libs="$(pkg-config --cflags --libs nice glib-2.0 gio-2.0 gobject-2.0)"
            cc -O2 -g -Wall -Wextra -Wl,--as-needed -o comelit-v4 comelit-v4.c $libs
            cc -O2 -g -Wall -Wextra -Wl,--as-needed -o p128-harness p128_unified_transport_harness.c $libs
            cc --version > compiler.txt
        '
    binary="$run_root/$slot/comelit-v4"
    [[ "$(readelf -l "$binary" | sed -n 's@.*Requesting program interpreter: \(.*\)]@\1@p')" == "$interpreter" ]]
    [[ "$(readelf -d "$binary" | sed -n 's/.*Shared library: \[\(.*\)\]/\1/p' | sort | paste -sd, -)" == "$needed" ]]
    versions="$(readelf --version-info "$binary")"
    [[ "$versions" != *GLIBC_* ]]
done
cmp "$run_root/a/comelit-v4.c" "$run_root/b/comelit-v4.c"
cmp "$run_root/a/comelit-v4" "$run_root/b/comelit-v4"
cmp "$run_root/a/p128-harness" "$run_root/b/p128-harness"

cat > "$run_root/P128_BUILD_INFO.txt" <<INFO
phase=P128_UNIFIED_NATIVE_TRANSPORT_STAGE_2_AND_3
builder_sha256=$(sha "${BASH_SOURCE[0]}")
base_source_sha256=$base_sha
r68_source_sha256=$r68_sha
r68_transform_sha256=$(sha "$media/entrance_p116_r68_ringid_probe_transform.py")
preview_source_sha256=$(sha "$media/entrance_p128_preview.c")
transform_sha256=$(sha "$transform")
harness_source_sha256=$(sha "$harness")
alpine_image_id=$image
apk_manifest_sha256=$(sha "$apk_manifest")
compiler=$(head -n 1 "$run_root/a/compiler.txt")
generated_source_sha256=$(sha "$run_root/a/comelit-v4.c")
native_binary_sha256=$(sha "$run_root/a/comelit-v4")
build_b_sha256=$(sha "$run_root/b/comelit-v4")
harness_sha256=$(sha "$run_root/a/p128-harness")
interpreter=$interpreter
needed=$needed
INFO

if [[ $# == 1 ]]; then
    docker run --rm --pull never --security-opt apparmor=unconfined --network none \
        -v "$run_root/a:/build:ro" -v "$apk_dir:/pkgs:ro" \
        "$image" /bin/sh -euc '
            apk add --no-network --allow-untrusted /pkgs/*.apk >/dev/null
            cd "$(mktemp -d)"
            /build/p128-harness attached
            /build/p128-harness
            /build/p128-harness reconnect
            mkdir normal-close
            cd normal-close
            /build/p128-harness normal-close
            mkdir ../rotation
            cd ../rotation
            /build/p128-harness rotation
            mkdir ../preview-door
            cd ../preview-door
            /build/p128-harness preview-door
            cd ..
            for mode in p470-no-response p470-mismatch p470-blocked p470-partial \
                p470-caps p470-rtpc p470-ring p470-door p470-rx p470-marker \
                p470-audio p470-postopen p470-media-blocked p470-media-partial; do
                mkdir "$mode"
                (cd "$mode"; /build/p128-harness "$mode")
            done
        '
fi
