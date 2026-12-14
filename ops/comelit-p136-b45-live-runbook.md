# P136 b45 — read-only live observers (Hermes node)

Scope: one physical Test B and one combined Test C / D1 / D2b invocation on the
installed `1.7.32b45` (TREE `088918656d22647b743c8fcd2427153fde382453`).

Transport: `~/bin/ssh-ha` (SSH add-on) -> `sudo -n docker exec -i homeassistant
python3` with the SSH add-on's ambient Supervisor token on stdin; HA read API
through `http://supervisor/core` (Supervisor Core API proxy). No PVE `qm`/`pct`
or CT122 long-lived token is used; no HA token is printed.

Scripts (branch `ops/p136-b45-install-20261214`):

- `ops/comelit-p136-b45-live-preflight.py` — fresh read-only preflight (`--post`
  for postflight, `--since <epoch>` for window event counts). Verifies
  version, 74-file tree vs `088918656d...`, native hashes, running helper,
  idle/ready/no-owner/no-reservation, rotation margin, recorder activity,
  Hermes board/publication/ESTOP, CT120 helpers, one-shot markers, Telegram.
- `ops/comelit-p136-b45-test-b-live.py` — Test B runner. Observer body is the
  exact pinned `ops/comelit-p136-b45-test-b.py` `BODY_B` (blob
  `60dcd38911d5f4040b7bbe004d8d32e754abeb16`) on the pinned prefix from
  `ops/comelit_live_test_a.py` (blob `44ba75b53a9c0bc6beb6251c41f36aebac615ef8`)
  and pinned RUNTIME from `ops/comelit-p136-b45-install.py` (blob
  `04263bf4f2b7c2c756ded403c93d11c54c10b5e1`). The only adaptation is
  `BASE = "http://supervisor/core"` (Supervisor proxy). `--selfcheck` validates
  pins, nested syntax, runtime identity/idle and recorder schema without
  creating the marker or inviting the Ring.
- `ops/comelit-p136-b45-test-cd-live.py` — combined C/D1/D2b observer.
  Streams `state.jsonl` ticks (~0.7 s), filtered `logs.txt` (docker UTC
  timestamps), `media_check.json` (recording decode via PyAV inside HA
  container), `meta.json`. `--selfcheck` runs a 2 s read-only baseline capture.
- `ops/comelit-p136-b45-evidence-eval.py` — offline evaluator for the captured
  artifacts (`--kind test-b|cd`). No HA access.

One-shot markers: `~/.hermes/p136-b45-live/markers/test-b-armed` and
`cd-armed`, mode 0600, `O_EXCL`, created only by the live path. They are never
removed by these scripts. `OBSERVER_INTEGRITY` is proven by `--selfcheck` and
the pinned blob checks.

Live sequence (after explicit owner "Готов"):

1. `python3 ops/comelit-p136-b45-live-preflight.py` -> require PASS.
2. Test B: start `comelit-p136-b45-test-b-live.py` in background; wait for
   `TEST_B_ARMED=YES`; send the exact one-ring instruction; wait for the
   observer result; verify Telegram delivery with the owner; run evaluator.
3. Fresh preflight; start `comelit-p136-b45-test-cd-live.py` in background;
   wait for `OBSERVER_READY`; coordinate: preview open -> moving video confirm
   -> one physical Ring (preview open) -> attached viewer initial join ->
   ordinary viewer close -> repeated join -> built-in Mini App "Закрыть" once.
4. Postflight: `comelit-p136-b45-live-preflight.py --post --since <start>`;
   evaluator; final report. No automatic retry.
