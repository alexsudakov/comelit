#!/usr/bin/env python3
"""Read existing frozen captures only; no HA, device or Hermes operations."""
import hashlib
import json
import os
import subprocess
import sys
import urllib.request

REF = '87246659c7895d7e2d9e8625bd094da29638f4ae'
PARSER_SHA256 = '1fd28fc14bfb39f11139dd8be653ed2e714d85b083e00528809fee5d2608d741'
URL = ('https://raw.githubusercontent.com/alexsudakov/comelit/' + REF
       + '/safety-poc/research/media/v1/protocol_lifecycle_check.py')
ANCHOR = 'ev.append([o,round(t*1000),i,d,f,s,a,n,op,act,mid,alias(role,src),alias(role,dst),c>>15])'
PATCH = ANCHOR[:-2] + ',body[2] if op==14 and n==3 else None])'
TARGETS = ('S19B', 'N04B', 'N04C')
CT_ROOTS = ['/home/hermes/tmp/comelit-ctp-codex.0Gfamq/dist',
            '/home/hermes/evidence', '/home/hermes/tmp',
            '/home/hermes/artifacts/comelit', '/tmp', '/var/tmp']
HOST_ROOTS = ['/root', '/tmp', '/var/tmp']
WORKER = r'''
import os, stat, hashlib, json
ns = {'__name__': 'pinned_offline_parser'}
exec(compile(PARSER, '<pinned-parser>', 'exec'), ns)
expected = {h: pair for h, pair in ns['CORPUS'].items() if pair[0] in TARGETS}
found = {}
seen = set()
dirs_seen = candidates = bytes_read = 0
limited = False
for base in ROOTS:
    if not os.path.isdir(base) or os.path.islink(base):
        continue
    for root, dirs, names in os.walk(base, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d not in
                         ('node_modules', '__pycache__', 'venv', 'site-packages', 'credentials', 'secrets'))
        dirs_seen += 1
        if dirs_seen > 4000:
            limited = True
            break
        for name in sorted(names):
            if not name.lower().endswith(('.pcap', '.cap', '.pcapng')):
                continue
            path = os.path.join(root, name)
            try:
                st = os.lstat(path)
                if not stat.S_ISREG(st.st_mode) or not 24 <= st.st_size <= 64 * 1024 * 1024:
                    continue
                identity = (st.st_dev, st.st_ino)
                if identity in seen:
                    continue
                seen.add(identity)
                if candidates >= 400 or bytes_read + st.st_size > 256 * 1024 * 1024:
                    limited = True
                    break
                candidates += 1
                with open(path, 'rb') as handle:
                    blob = handle.read(64 * 1024 * 1024 + 1)
                bytes_read += len(blob)
                if len(blob) != st.st_size:
                    continue
                digest = hashlib.sha256(blob).hexdigest()
            except OSError:
                continue
            if digest not in expected:
                continue
            label, count = expected[digest]
            if label in found:
                continue
            try:
                parsed = ns['capture'](blob, label, count)
                rows = []
                incoming = 0
                for lane in parsed['lanes']:
                    for call in lane['calls']:
                        events = call['events']
                        invites = [e for e in events if e[8] == 1 and e[7] == 40]
                        if not invites or invites[0][3] != 1:
                            continue
                        incoming += 1
                        for e in events:
                            if e[0] <= invites[0][0] or e[3] != 0 or e[8] != 14:
                                continue
                            ack = ns['match_ack'](events, e, 1)
                            rows.append({'relative_ms': e[1] - invites[0][1],
                                         'flags': e[4], 'length': e[7], 'reason': e[14],
                                         'matched_ack': ack is not None,
                                         'ack_ms': None if ack is None else ack[1] - e[1]})
                found[label] = {'status': 'PASS', 'incoming_contexts': incoming,
                                'client_release': rows}
            except Exception as exc:
                found[label] = {'status': 'ERROR', 'type': type(exc).__name__}
        if limited or len(found) == len(expected):
            break
    if limited or len(found) == len(expected):
        break
print(json.dumps({'captures': found, 'limited': limited, 'candidates': candidates}, separators=(',', ':')))
'''


def worker_program(parser, roots):
    if parser.count(ANCHOR) != 1:
        raise ValueError('parser_anchor')
    patched = parser.replace(ANCHOR, PATCH)
    compile(patched, '<pinned-parser>', 'exec')
    program = ('PARSER = ' + repr(patched) + '\nROOTS = ' + repr(roots)
               + '\nTARGETS = ' + repr(TARGETS) + '\n' + WORKER)
    compile(program, '<worker>', 'exec')
    return program


def main():
    if os.geteuid() != 0 or not os.path.exists('/usr/sbin/pct'):
        raise RuntimeError('proxmox_root_required')
    with urllib.request.urlopen(URL, timeout=30) as response:
        raw = response.read(1024 * 1024 + 1)
    if hashlib.sha256(raw).hexdigest() != PARSER_SHA256:
        raise RuntimeError('parser_integrity')
    parser = raw.decode('utf-8')
    combined = {}
    for label, command, roots in (
        ('CT122', ['pct', 'exec', '122', '--', 'python3', '-I', '-B', '-'], CT_ROOTS),
        ('HOST', [sys.executable, '-I', '-B', '-'], HOST_ROOTS),
    ):
        try:
            result = subprocess.run(command, input=worker_program(parser, roots),
                                    text=True, capture_output=True, timeout=120)
            if result.returncode or len(result.stdout) > 20000:
                raise RuntimeError('worker_failed')
            data = json.loads(result.stdout)
            for k, v in data['captures'].items():
                if k in TARGETS and (k not in combined or combined[k]['status'] != 'PASS'):
                    combined[k] = v
            print(label + '=' + json.dumps(data, sort_keys=True), flush=True)
        except Exception as exc:
            print(label + '_ERROR=' + type(exc).__name__, flush=True)
        if all(combined.get(k, {}).get('status') == 'PASS' for k in TARGETS):
            break
    missing = [k for k in TARGETS if combined.get(k, {}).get('status') != 'PASS']
    print('MISSING=' + json.dumps(missing))
    print('NEW_PHYSICAL_TESTS=0\nHA_MUTATION=NO\nHERMES_INVOCATIONS=0')
    print('RESULT=' + ('PARTIAL' if missing else 'RAW_EVIDENCE_PARSED'))
    return 2 if missing else 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:
        print('ERROR=' + type(exc).__name__)
        raise SystemExit(2)
