#!/usr/bin/env python3
"""P135 E5A: bounded, read-only observation of two owner-operated previews."""
import datetime
import json
import subprocess
import time

GUEST = """import json, pathlib
p = pathlib.Path('/config/.storage/comelit.media-reservation')
try:
    st = p.stat()
    marker = [st.st_ino, st.st_mtime_ns]
except FileNotFoundError:
    marker = None
procs = []
for f in pathlib.Path('/proc').glob('[0-9]*/comm'):
    try:
        n = f.read_text().strip()
        if n in ('comelit-v4', 'comelit-media'):
            ticks = (f.parent / 'stat').read_text().rsplit(') ', 1)[1].split()[19]
            procs.append([n, int(f.parent.name), ticks])
    except FileNotFoundError:
        pass
print(json.dumps({'marker': marker, 'procs': sorted(procs)}))
"""

def out(*args):
    print(datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'), *args, flush=True)

def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)

def sample():
    p = subprocess.run(
        ['qm', 'guest', 'exec', '100', '--', 'docker', 'exec',
         'homeassistant', 'python3', '-c', GUEST],
        capture_output=True, text=True, timeout=15, check=True)
    j = json.loads(p.stdout)
    need(j.get('exited') == 1 and j.get('exitcode') == 0
         and not j.get('out-truncated') and not j.get('err-truncated'), 'QGA_RESULT')
    return json.loads(j['out-data'])

def wait_for(predicate, seconds, sample_checked, label):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        v = sample_checked()
        if predicate(v):
            return v
        time.sleep(2)
    raise RuntimeError(label)

def main():
    first = sample()
    base = first['procs']
    need(len(base) == 1 and base[0][0] == 'comelit-v4', 'BASE_HELPERS')
    need(first['marker'] is None, 'BASE_RESERVATION_PRESENT')
    def checked():
        v = sample()
        need(v['procs'] == base, 'HELPER_IDENTITY_CHANGED')
        return v['marker']
    need(checked() is None, 'BASE_RESERVATION_DRIFT')
    out('BASELINE=PASS')
    previous = None
    for attempt in (1, 2):
        need(checked() is None, 'RESERVATION_BEFORE_OPEN')
        out(f'OPEN_{attempt}: open Entrance camera in Telegram Mini App now; do not ring')
        marker = wait_for(lambda m: m is not None, 45, checked, 'OPEN_NOT_OBSERVED')
        need(marker != previous, 'RESERVATION_REUSED')
        out(f'OPEN_{attempt}_RESERVATION=OBSERVED', marker)
        end = time.monotonic() + 40
        while time.monotonic() < end:
            need(checked() == marker, 'RESERVATION_CHANGED_DURING_VIEW')
            time.sleep(2)
        out(f'CLOSE_{attempt}: close the viewer now')
        def closing():
            m = checked()
            need(m is None or m == marker, 'RESERVATION_REPLACED')
            return m
        wait_for(lambda m: m is None, 45, closing, 'CLOSE_NOT_OBSERVED')
        out(f'CLOSE_{attempt}_RESERVATION=ABSENT')
        previous = marker
        time.sleep(3)
    need(checked() is None, 'FINAL_RESERVATION')
    out('E5A_LOCAL_OBSERVATION=PASS')
    out('VISUAL_VIDEO=OWNER_CONFIRMATION_REQUIRED')
    out('REMOTE_RELEASE=NOT_PROVEN_BY_OBSERVER')

if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        out('E5A_OBSERVATION=ABORTED; close viewer, do not retry')
        raise SystemExit(130)
    except Exception as e:
        out('E5A_OBSERVATION=BLOCKED', type(e).__name__,
            str(e) if isinstance(e, RuntimeError) else 'readback failed')
        out('Close viewer if open; do not retry')
        raise SystemExit(1)
