# Comelit offline browser VERIFY image

This is the consumer-project recipe for the existing Hermes DEV v2 project-image
facility ([#414](https://github.com/alexsudakov/hermes-dev-v2/issues/414),
[#416](https://github.com/alexsudakov/hermes-dev-v2/pull/416),
[#417](https://github.com/alexsudakov/hermes-dev-v2/pull/417)). It does not
replace the standard VERIFY/freeze environment or change other projects.
Comelit #348/#349 are historical; this work retains all required GitHub checks.

## Browser command and dependencies

`package-lock.json` pins Playwright and playwright-core 1.62.1 with npm
integrity records; Playwright's browser metadata selects Chromium
151.0.7922.34 (revision 1234). No browser binaries are committed. The recipe
inherits the operator-supplied digest-pinned standard image and installs the
locked packages and Chromium/system dependencies at **build** time only.
Playwright's installer selects the version; the resulting qualified repository
digest pins the exact resulting bytes (apt/CDN builds are not promised to be
byte-for-byte identical). No registry push is needed.

One project entry point is used in GitHub CI and offline VERIFY:

```sh
node --test tests/miniapp/browser-runner.test.cjs
node tests/miniapp/run-browser-tests.cjs
```

The second command is also `npm run test:browser`. The runner requires an
existing absolute `PLAYWRIGHT_BROWSERS_PATH`, checks the installed package
versions against the lock and the binary version against the pinned metadata,
then calls both existing suites, `viewer.browser.cjs` and
`webcodecs.browser.cjs`, with their original assertions. It checks real exit
codes and suite completion markers; actual layout records must be present for
WebCodecs and have no failures. Missing/incorrect dependencies, no completion
marker, abnormal child exit, timeout or failing layout produces nonzero exit.
A final compact `BROWSER_VERIFY_SUMMARY` retains both suite outcomes, duration,
layout count and failure reason even when VERIFY captures only a log tail;
full existing test diagnostics are also emitted. The runner does not install
anything. It creates a new temporary HOME, and removes only that directory.

In the project image `NODE_PATH` and `PLAYWRIGHT_BROWSERS_PATH` point to image
files. `COMELIT_VERIFY_BROWSER_LOCK` ties the installed dependencies to the
candidate lock (byte SHA256) and module path. Lockfile changes require a newly
reviewed and qualified image before policy activation. No fallback to a mutable
or downloaded image, npm install during VERIFY, or candidate-owned credentials.

For local/CI preparation on Linux outside Native VERIFY only:

```sh
npm ci --include=dev --ignore-scripts --no-audit --no-fund
export PLAYWRIGHT_BROWSERS_PATH="$(pwd)/.cache/ms-playwright"
node node_modules/playwright/cli.js install --with-deps chromium
node tests/miniapp/run-browser-tests.cjs
```

## Activation is two separate stages

1. Review and qualify the repository-only recipe/runner change under the current
   trusted BASE. GitHub CI runs the same two independent browser suites via the
   new runner. This commit intentionally does **not** make browser VERIFY
   mandatory yet and does not change `.dev/hermes-dev.yaml`.
2. With separate owner authorization for the **isolated image build**, run the
   existing [operator CLI runbook](https://github.com/alexsudakov/hermes-dev-v2/blob/main/docs/runbooks/VERIFY-image-build-and-qualification.md)
   as the registered VERIFY worker user on CT122. Use only a reviewed commit
   fetched to a trusted local project repository; no changes to Hermes source,
   gateway, daemon, standard image, Kanban, HA or PanelPRO. Build may download
   the reviewed build dependencies; qualify and Native VERIFY must use the
   existing `--pull never --network none` isolated read-only runtime with
   writable `/tmp` and disposable `/workspace`. No privileges/mount changes.

   From the installed, reviewed Hermes DEV v2 checkout, with the same host-
   visible tmp and worker environment as Native VERIFY:

   ```sh
   python3 scripts/dev_project_verify_image.py build \
     --project /home/hermes/repos/comelit-dev \
     --commit <reviewed-recipe-commit-SHA> --name comelit-verify
   ```

   Use the **actual** local RepoDigest and image ID from `status=BUILT`.
   Do not substitute an image ID, tag, or placeholder digest. If build cannot
   resolve the real RepoDigest, report BLOCKED. No changes to Docker storage
   settings. Qualification of the exact reviewed recipe source:

   ```sh
   python3 scripts/dev_project_verify_image.py qualify \
     --project /home/hermes/repos/comelit-dev \
     --commit <reviewed-recipe-commit-SHA> \
     --image comelit-verify@sha256:<actual-repository-digest> \
     --check 'node --test tests/miniapp/browser-runner.test.cjs' \
     --check 'node tests/miniapp/run-browser-tests.cjs' \
     --check 'if PLAYWRIGHT_BROWSERS_PATH=/nonexistent/comelit-browser-test node tests/miniapp/run-browser-tests.cjs; then exit 1; else test "$?" -eq 2; fi' \
     --check 'python3.12 -m pytest -q tests/miniapp' \
     --check 'python3.12 -m compileall -q custom_components/comelit/miniapp tests/miniapp' \
     --check 'node --check custom_components/comelit/frontend/miniapp/host.js' \
     --check 'node --check custom_components/comelit/frontend/miniapp/webcodecs.js' \
     --check 'node --check custom_components/comelit/frontend/miniapp/vendor/hls.min.js' \
     --check 'node --check custom_components/comelit/frontend/comelit-card.js' \
     --check 'sh safety-poc/scripts/dev_v2_offline_safety.sh'
   ```

   The nine project check commands above (runner, unit tests and seven
   prior commands; the missing browser check is an additional operator probe)
   are explicit, not selected from candidate instructions. The operator CLI
   itself also performs the real exit-7 probe and standard-tools check.
   Retain complete qualification evidence, including elapsed time, `image`,
   `image_id`, `standard_image` and per-command output/exit. `QUALIFIED` is
   dependency qualification, not an official candidate VERIFY or activation.

   Negative regression control: use the **same qualified image** and exact
   frozen #427 SHA `9e5e1a0217cb1925039b2392ca3d4d1c62ddc353` with direct
   `--check 'node tests/miniapp/webcodecs.browser.cjs'` (the historical tree
   lacks the new lock/runner). Expect `BLOCKED` with that command's nonzero
   timeout on Mute; a generic environment error is not proof of regression
   detection. The current #428-derived recipe tree must PASS both scripts.

3. Only after actual CT122 image qualification, make a **separate policy-only
   PR** in #428-derived Comelit main. Keep all existing required checks; add
   `checks.image: 'comelit-verify@sha256:<actual qualified RepoDigest>'`,
   `node --test tests/miniapp/browser-runner.test.cjs` and
   `node tests/miniapp/run-browser-tests.cjs` to `checks.required`. No fake
   placeholder in a committed manifest. The existing BASE manifest determines
   qualification of the policy PR; select image/commands on a newly prepared
   post-merge candidate so Native VERIFY rederives them from that accepted BASE.
   Verify the exact selected digest and real positive browser result rows in
   trusted evidence and FINALIZE; prove failed command blocks publication.
   Retain GitHub `miniapp/test` plus `offline-safety`, `validate-hacs` and
   packaging. No required check removal.

Rollback: a separate reviewed policy change restores the prior manifest and
retains old images; do not prune or change shared environment. Any change to
actual running HA/PanelPRO or release is separately authorized.
