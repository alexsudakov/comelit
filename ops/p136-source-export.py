#!/usr/bin/env python3
"""One-shot encrypted source transport, NOT candidate publication or qualification."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile

SRC = Path("/var/tmp/comelit-p135-local-20261210/p135-qualification.w3k7bmyl/src")
BASE = "4933c98ab4f4ff5c0f176ccddc187680678b728f"
CANDIDATE = "07bf3b97e4a78a67533d0500e8fba005f5e5f846"
TREE = "6573c7d4abebfc94d7cb7249e612fe979712dc23"
URL = "https://github.com/alexsudakov/comelit.git"
REF = "refs/heads/ops/p136-source-transport-20261212"
DEST = "ops/p136-encrypted-source/"
C = "custom_components/comelit/"
D = "safety-poc/research/media/v1/"
FILES = (
    C + "__init__.py",
    C + "attached_media.py",
    C + "camera.py",
    C + "media_session.py",
    C + "media_transport.py",
    C + "runtime.py",
    C + "miniapp/controller.py",
    C + "miniapp/views.py",
    C + "miniapp/webcodecs.py",
    C + "frontend/miniapp/webcodecs.js",
    C + "manifest.json",
    D + "entrance_p128_preview.c",
    D + "entrance_p128_unified_transport_transform.py",
    "safety-poc/tests/native/p128_unified_transport_harness.c",
    "safety-poc/tests/native/whole_tu_stub_include/glib.h",
    "safety-poc/tests/test_call_state_sensor.py",
    "safety-poc/tests/test_issue319_media_owner_call_adapter.py",
    "safety-poc/tests/test_p116_r60_post_call_fast_recovery.py",
    "safety-poc/tests/test_runtime_reliability_hardening.py",
    "tests/miniapp/test_controller_runtime.py",
    "tests/miniapp/test_issue319_call_handoff_reason.py",
    "tests/miniapp/test_issue319_media_owner_emit.py",
    "tests/miniapp/test_issue319_offline_qualification.py",
    "tests/miniapp/test_issue360_webcodecs_cancel_runtime.py",
    "tests/miniapp/test_optionf_pr1a_shadow_containment.py",
    "tests/miniapp/test_runtime_r67_observability.py",
    "tests/miniapp/test_webcodecs_source_lifecycle.py",
    "docs/codex-completion/PROJECT_SPEC.md",
    "docs/codex-completion/ACCEPTANCE.md",
    ".github/workflows/comelit-candidate-package.yml",
)
ENV = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
           GIT_TERMINAL_PROMPT="0", LC_ALL="C", GIT_AUTHOR_NAME="Comelit operator",
           GIT_AUTHOR_EMAIL="local-operator@invalid", GIT_COMMITTER_NAME="Comelit operator",
           GIT_COMMITTER_EMAIL="local-operator@invalid")
# Do not inherit trace settings that can expose authentication details.
for k in list(ENV):
    if k.startswith("GIT_TRACE") or k in ("GIT_CURL_VERBOSE", "P136_TRANSFER_KEY"):
        ENV.pop(k, None)

def need(ok, reason):
    if not ok:
        raise SystemExit("EXPORT_BLOCKED=" + reason)

def run(args, data=None, env=ENV, stage="COMMAND", seconds=120):
    try:
        p = subprocess.run(args, input=data, capture_output=True, env=env, timeout=seconds)
    except (OSError, subprocess.TimeoutExpired):
        raise SystemExit("EXPORT_BLOCKED=" + stage + "_UNAVAILABLE_OR_TIMEOUT") from None
    need(p.returncode == 0, stage + "_RC_" + str(p.returncode))
    return p.stdout

def git(root, *args, data=None, stage="GIT", env=ENV):
    return run(["git", "-C", str(root), *args], data, env, stage)

def val(root, *args, **kw):
    return git(root, *args, **kw).decode().strip()

def main():
    need(os.getuid() != 0 and Path.home() == Path("/home/hermes"), "WRONG_OPERATOR")
    need(len(sys.argv) == 2 and re.fullmatch(r"[a-f0-9]{40}", sys.argv[1]), "EXPECTED_HEAD")
    expected = sys.argv[1]
    key = os.environ.pop("P136_TRANSFER_KEY", "")
    need(re.fullmatch(r"[a-f0-9]{64}", key), "TRANSFER_KEY")
    master = bytes.fromhex(key)
    enc_key = hmac.new(master, b"p136-source-encryption", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"p136-source-authentication", hashlib.sha256).digest()
    need(SRC.is_dir() and SRC.resolve() == SRC, "SOURCE_PATH")
    need(val(SRC, "rev-parse", "HEAD") == CANDIDATE, "CANDIDATE")
    need(val(SRC, "rev-parse", "HEAD^{tree}") == TREE, "TREE")
    need(not val(SRC, "status", "--porcelain", "--untracked-files=all"), "DIRTY_SOURCE")
    git(SRC, "merge-base", "--is-ancestor", BASE, CANDIDATE)
    # Only the named tracked source/test/docs files, never any runtime file,
    # credentials, build output, native binary, capture, log, or evidence.
    changed = set(val(SRC, "diff", "--name-only", BASE, CANDIDATE).splitlines())
    need(set(FILES) <= changed, "ALLOWLIST_DRIFT")
    # Conservative rejection of obvious embedded real credentials.
    secret_pat = re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|"
                            rb"gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|"
                            rb"eyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}")
    payloads = {}
    manifest = []
    for path in FILES:
        blob = val(SRC, "rev-parse", CANDIDATE + ":" + path)
        plain = git(SRC, "show", CANDIDATE + ":" + path)
        need(b"\0" not in plain and len(plain) <= 500000, "NON_TEXT_OR_TOO_LARGE")
        try:
            plain.decode("utf-8")
        except UnicodeDecodeError:
            raise SystemExit("EXPORT_BLOCKED=NON_UTF8") from None
        need(not secret_pat.search(plain), "SUSPECT_CREDENTIAL_IN_SOURCE")
        digest = hashlib.sha256(plain).hexdigest()
        iv = b"\0" * 8 + secrets.token_bytes(8)
        cipher = run(["openssl", "enc", "-chacha20", "-nosalt", "-K", enc_key.hex(),
                      "-iv", iv.hex()], data=plain, stage="ENCRYPT")
        need(len(cipher) == len(plain), "ENCRYPT_LENGTH")
        mac = hmac.new(mac_key, b"p136-transfer-v1\0" + path.encode() + b"\0" +
                       iv + cipher, hashlib.sha256).hexdigest()
        target = DEST + path + ".json"
        payloads[target] = json.dumps({
            "format": "p136-transfer-v1", "path": path, "blob": blob,
            "sha256": digest, "iv": iv.hex(),
            "ciphertext": base64.b64encode(cipher).decode("ascii"),
            "hmac_sha256": mac,
        }, separators=(",", ":")).encode() + b"\n"
        manifest.append({"path": path, "blob": blob, "bytes": len(plain),
                         "sha256": digest, "record": target})
    index_path = DEST + "index.json"
    payloads[index_path] = json.dumps({
        "format": "p136-transfer-v1", "base": BASE, "candidate": CANDIDATE,
        "tree": TREE, "files": manifest,
    }, indent=2).encode() + b"\n"
    print("SOURCE_IDENTITY=PASS", flush=True)
    print("ENCRYPTED_FILES=" + str(len(manifest)), flush=True)
    print("PLAINTEXT_PUBLICATION=NO", flush=True)
    # The transport commit is based only on the separate ops branch.
    # No candidate ref or history is uploaded. All Git writes are temporary.
    with tempfile.TemporaryDirectory(prefix="p136-source-transfer.") as tmp:
        root = Path(tmp)
        git(root, "init", "-q")
        obj = Path(val(SRC, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
        need(obj.is_dir(), "SOURCE_OBJECTS")
        alt_env = dict(ENV, GIT_ALTERNATE_OBJECT_DIRECTORIES=str(obj))
        git(root, "fetch", "--no-tags", "--depth=1", URL, REF,
            stage="FETCH_TRANSPORT", env=alt_env)
        need(val(root, "rev-parse", "FETCH_HEAD", env=alt_env) == expected, "BRANCH_HEAD_DRIFT")
        git(root, "read-tree", expected, env=alt_env)
        for path, contents in payloads.items():
            probe = subprocess.run(["git", "-C", str(root), "cat-file", "-e",
                                    expected + ":" + path], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, env=alt_env)
            need(probe.returncode != 0, "EXPORT_PATH_EXISTS")
            blob = val(root, "hash-object", "-w", "--stdin", data=contents, env=alt_env)
            git(root, "update-index", "--add", "--cacheinfo", "100644," + blob + "," + path,
                env=alt_env)
        tree = val(root, "write-tree", env=alt_env)
        commit = val(root, "commit-tree", tree, "-p", expected, "-m",
                     "ops: encrypted source transport only (not candidate publication)",
                     env=alt_env)
        need(set(val(root, "diff-tree", "--no-commit-id", "--name-only", "-r",
                     expected, commit, env=alt_env).splitlines()) == set(payloads),
             "TRANSPORT_DIFF")
        need(val(root, "rev-parse", commit + "^", env=alt_env) == expected, "TRANSPORT_PARENT")
        # Use existing Git credentials only; never obtain/print a token.
        # No force, no second attempt, no pushes to main or candidate refs.
        print("TRANSPORT_COMMIT=" + commit, flush=True)
        git(root, "-c", "push.followTags=false", "push", "--porcelain", URL, commit + ":" + REF,
            stage="PUSH_TRANSPORT", env=alt_env)
        remote = val(root, "ls-remote", "--heads", URL, REF, env=alt_env, stage="READBACK")
        need(remote == commit + "\t" + REF, "REMOTE_READBACK")
    need(val(SRC, "rev-parse", "HEAD") == CANDIDATE and
         val(SRC, "rev-parse", "HEAD^{tree}") == TREE and
         not val(SRC, "status", "--porcelain", "--untracked-files=all"), "SOURCE_DRIFT")
    print("EXPORT=PASS")
    print("SOURCE_CHANGED=NO")
    print("HA_CHANGED=NO")
    print("CANDIDATE_PUBLISHED=NO")
    print("TRANSPORT_REF=" + REF)

if __name__ == "__main__":
    main()
