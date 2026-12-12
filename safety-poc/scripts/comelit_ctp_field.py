#!/usr/bin/env python3
"""Proxmox operator runner for a pinned, offline-qualified Comelit candidate."""
import argparse
import base64
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile

B31 = '87f650fa0f01865ba8d728b2a01dedfe224879eefc20f8d2bc3d67b3bb6dbf91'
VERSION = '1.7.32b33'
ARCHIVE = f'comelit-{VERSION}-HA-install.zip'
ROOT = '/mnt/data/supervisor/homeassistant'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def guest(vmid, shell, *args):
    command = ['qm', 'guest', 'exec', str(vmid), '--timeout', '25', '--',
               '/bin/sh', '-c', shell, 'comelit-field', *args]
    result = subprocess.run(command, capture_output=True, timeout=35, check=True)
    reply = json.loads(result.stdout)
    if (not reply.get('exited') or reply.get('exitcode') != 0
            or reply.get('out-truncated') or reply.get('err-truncated')):
        raise RuntimeError('HA_GUEST_OPERATION_FAILED')
    return reply.get('out-data', '').strip()


def pull(ctid, checkout, relative, local):
    subprocess.run(['pct', 'pull', str(ctid), f'{checkout}/{relative}', str(local)],
                   capture_output=True, timeout=45, check=True)


def candidate_tar(archive, native_sha):
    result = io.BytesIO()
    prefix = 'custom_components/comelit/'
    helper = prefix + 'native/comelit-v4'
    with zipfile.ZipFile(archive) as source, tarfile.open(fileobj=result, mode='w:gz') as target:
        names = source.namelist()
        if source.testzip() is not None or len(names) != len(set(names)):
            raise ValueError('PACKAGE_ARCHIVE_INVALID')
        if json.loads(source.read(prefix + 'manifest.json'))['version'] != VERSION:
            raise ValueError('PACKAGE_VERSION_MISMATCH')
        if digest(source.read(helper)) != native_sha:
            raise ValueError('PACKAGE_NATIVE_SHA_MISMATCH')
        for entry in source.infolist():
            name = PurePosixPath(entry.filename)
            if (not entry.filename.startswith(prefix) or '..' in name.parts
                    or entry.is_dir() or (entry.external_attr >> 28) != 8):
                raise ValueError('PACKAGE_ENTRY_INVALID')
            content = source.read(entry)
            member = tarfile.TarInfo(str(name.relative_to('custom_components')))
            member.mode = 0o755 if name.name in {'comelit-v4', 'comelit-media'} else 0o644
            member.size = len(content)
            target.addfile(member, io.BytesIO(content))
    return result.getvalue()


INSTALL_GUARD = (
    'set -eu; cfg=$1; '
    'test "$(docker inspect --format "{{.State.Running}}" homeassistant)" = false; '
    'marker="$cfg/.storage/comelit.media-reservation"; '
    'test ! -e "$marker" && test ! -L "$marker"; '
)


def install(args, work, native_sha, log):
    log('INSTALL_PREFLIGHT_REQUIRES_CORE_STOPPED_AND_RESERVATION_ABSENT')
    guest(args.vmid, INSTALL_GUARD + ':', ROOT)
    local = work / ARCHIVE
    pull(args.ctid, args.checkout, 'dist/' + ARCHIVE, local)
    if digest(local.read_bytes()) != args.package_sha256:
        raise ValueError('PACKAGE_SHA_MISMATCH')
    data = candidate_tar(local, native_sha)
    stage = guest(args.vmid, INSTALL_GUARD +
                  'mktemp -d "$cfg/custom_components/.comelit-b33.XXXXXX"', ROOT)
    if not re.fullmatch(re.escape(ROOT) + r'/custom_components/\.comelit-b33\.[A-Za-z0-9]+', stage):
        raise ValueError('INVALID_GUEST_STAGING_DIR')
    log('STAGING_DIR=' + stage)
    for offset in range(0, len(data), 45_000):
        chunk = base64.b64encode(data[offset:offset + 45_000]).decode('ascii')
        guest(args.vmid, 'set -eu; printf %s "$2" | base64 -d >> "$1/payload.tgz"', stage, chunk)
    swap = INSTALL_GUARD + (
        'stage=$2; target="$cfg/custom_components/comelit"; backup="$stage/previous"; '
        'test "$(sha256sum "$stage/payload.tgz" | cut -d " " -f 1)" = "$3"; '
        'tar -xzf "$stage/payload.tgz" -C "$stage"; '
        'test "$(sha256sum "$stage/comelit/native/comelit-v4" | cut -d " " -f 1)" = "$4"; '
        'test -d "$target" && test ! -L "$target" && test ! -e "$backup"; '
        'mv "$target" "$backup"; '
        'if ! mv "$stage/comelit" "$target"; then mv "$backup" "$target"; exit 1; fi; '
        'printf "INSTALL_PASS\\nBACKUP=%s\\nCORE_START_REQUIRED=true\\n" "$backup"'
    )
    log(guest(args.vmid, swap, ROOT, stage, digest(data), native_sha))
    return 0


def run(args, work, log):
    info = work / 'BUILD_INFO.txt'
    pull(args.ctid, args.checkout, 'safety-poc/research/media/v1/P132_BUILD_INFO.txt', info)
    pins = dict(line.split('=', 1) for line in info.read_text().splitlines())
    native_sha = pins['native_binary_sha256']
    if not re.fullmatch(r'[0-9a-f]{64}', native_sha) or native_sha != pins['build_b_sha256']:
        raise ValueError('NATIVE_BUILD_PIN_INVALID')
    if args.mode == 'install':
        return install(args, work, native_sha, log)
    script = work / 'observer.py'
    pull(args.ctid, args.checkout, 'safety-poc/scripts/comelit_live_check.py', script)
    version, expected = (('1.7.32b31', B31) if args.mode == 'baseline'
                         else (VERSION, native_sha))
    command = [sys.executable, '-u', str(script), '--vmid', str(args.vmid),
               '--expect-version', version, '--expect-sha256', expected]
    command += (['--preflight'] if args.mode in {'baseline', 'preflight'}
                else ['--scenario', args.mode])
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True) as process:
        for line in process.stdout:
            log(line.rstrip('\n'))
        return process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['baseline', 'preflight', 'install', 'preview', 'repeat', 'handoff'])
    parser.add_argument('--checkout', required=True)
    parser.add_argument('--ctid', type=int, default=122)
    parser.add_argument('--vmid', type=int, default=100)
    parser.add_argument('--package-sha256')
    args = parser.parse_args()
    if args.mode == 'install' and not re.fullmatch(r'[0-9a-f]{64}', args.package_sha256 or ''):
        parser.error('install requires the exact package SHA256')
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir='/var/tmp',
                                     prefix='comelit-field-', suffix='.log', delete=False) as report:
        def log(line):
            print(line, flush=True)
            print(line, file=report, flush=True)
        try:
            with tempfile.TemporaryDirectory(prefix='comelit-field-') as workspace:
                rc = run(args, Path(workspace), log)
        except KeyboardInterrupt:
            log('RESULT=INTERRUPTED')
            rc = 130
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            reason = str(exc) if re.fullmatch(r'[A-Z_]+', str(exc)) else type(exc).__name__
            log('RESULT=BLOCKED reason=' + reason)
            rc = 2
        log(f'EXIT_CODE={rc}')
    path = Path(report.name)
    print(f'REPORT={path} SHA256={digest(path.read_bytes())}', flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
