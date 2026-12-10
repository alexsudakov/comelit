#!/usr/bin/env bash
set -euo pipefail
[[ $# == 3 ]] || { echo 'Usage: expected_version expected_native_sha256 expected_marker_mtime'; exit 2; }
PY=$(cat <<'PYCODE'
import datetime, hashlib, json, os, pathlib, stat, sys, tempfile, time

def need(ok, reason):
    if not ok:
        raise SystemExit('E5A_BLOCKED=' + reason)

version, digest, expected_mtime = sys.argv[1:]
p = pathlib.Path('/config/custom_components/comelit')
m = pathlib.Path('/config/.storage/comelit.media-reservation')
need(json.loads((p / 'manifest.json').read_text())['version'] == version, 'VERSION')
need(hashlib.sha256((p / 'native/comelit-v4').read_bytes()).hexdigest() == digest, 'NATIVE_HASH')

def marker():
    s = m.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_size == 0 and s.st_nlink == 1, 'MARKER_TYPE')
    t = datetime.datetime.fromtimestamp(s.st_mtime, datetime.timezone.utc).isoformat()
    need(t == expected_mtime, 'MARKER_MTIME')
    return s

def identity(s):
    return (s.st_dev, s.st_ino, s.st_mtime_ns, s.st_ctime_ns, s.st_size, s.st_nlink)

def helpers():
    v4, media = [], []
    for f in pathlib.Path('/proc').glob('[0-9]*/comm'):
        try:
            name = f.read_text().strip()
            if name not in ('comelit-v4', 'comelit-media'):
                continue
            ticks = int((f.parent / 'stat').read_text().rsplit(') ', 1)[1].split()[19])
            (v4 if name == 'comelit-v4' else media).append((int(f.parent.name), ticks))
        except (FileNotFoundError, ProcessLookupError):
            continue
    need(len(v4) == 1 and not media, 'HELPER_COUNT')
    return v4[0]

s = marker()
pid, ticks = helpers()
btime = int(next(l.split()[1] for l in pathlib.Path('/proc/stat').read_text().splitlines() if l.startswith('btime ')))
need(btime + ticks / os.sysconf('SC_CLK_TCK') > s.st_mtime + 2, 'PROCESS_NOT_NEWER_THAN_MARKER')
need(hashlib.sha256(pathlib.Path(f'/proc/{pid}/exe').read_bytes()).hexdigest() == digest, 'RUNNING_NATIVE_HASH')
time.sleep(2)
need(helpers() == (pid, ticks), 'PROCESS_DRIFT')
need(identity(marker()) == identity(s), 'MARKER_DRIFT')
print('E5A_LOCAL_GUARD=PASS', flush=True)
a = pathlib.Path(tempfile.mkdtemp(prefix='.p135-e5a-', dir='/config')) / 'reservation.previous'
need(identity(marker()) == identity(s), 'MARKER_DRIFT_BEFORE_ARCHIVE')
os.rename(m, a)
need((a.stat().st_dev, a.stat().st_ino) == (s.st_dev, s.st_ino), 'ARCHIVE_IDENTITY')
print('ARCHIVE=' + str(a), flush=True)
print('OLD_RESERVATION_ARCHIVED=YES', flush=True)
print('REMOTE_RELEASE=NOT_PROVEN', flush=True)
need(not os.path.lexists(m), 'RESERVATION_PRESENT_AFTER_ARCHIVE')
need(helpers() == (pid, ticks), 'PROCESS_DRIFT_AFTER_ARCHIVE')
print('E5A_ARCHIVE=PASS', flush=True)
PYCODE
)
qm guest exec 100 -- /bin/sh -c 'exec docker exec homeassistant python3 -c "$1" "$2" "$3" "$4"' sh "$PY" "$1" "$2" "$3"
