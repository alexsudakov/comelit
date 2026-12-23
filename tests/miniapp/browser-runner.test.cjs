"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { spawnSync } = require("node:child_process");
const path = require("node:path");
const { suites, summarizeSuite } = require("./run-browser-tests.cjs");

const [viewer, webcodecs] = suites;
function result(stdout, status = 0, extra = {}) {
  return { stdout, status, signal: null, stderr: "", ...extra };
}

test("both suites require their own positive completion marker", () => {
  assert.equal(summarizeSuite(viewer, result(viewer.marker), 10).status, "PASS");
  assert.equal(summarizeSuite(viewer, result(webcodecs.marker), 10).reason, "missing-completion-marker");
  assert.equal(summarizeSuite(viewer, result(""), 10).status, "FAIL");
});

test("nonzero, signal, and subprocess errors fail closed even after PASS output", () => {
  assert.equal(summarizeSuite(viewer, result(viewer.marker, 1), 10).reason, "nonzero-exit");
  assert.equal(summarizeSuite(viewer, result(viewer.marker, null, { signal: "SIGTERM" }), 10).status, "FAIL");
  assert.equal(summarizeSuite(viewer, result(viewer.marker, null, { error: { code: "ETIMEDOUT" } }), 10).status, "FAIL");
});

test("WebCodecs also requires valid successful rendered-layout evidence", () => {
  const good = 'layout 480x431: {"failures":[]}\n' + webcodecs.marker;
  const row = summarizeSuite(webcodecs, result(good), 10);
  assert.equal(row.status, "PASS");
  assert.equal(row.layout_checks, 1);
  assert.equal(summarizeSuite(webcodecs, result(webcodecs.marker), 10).reason, "layout-evidence-missing-or-failed");
  assert.equal(summarizeSuite(webcodecs, result('layout broken: {"failures":["overlap"]}\n' + webcodecs.marker), 10).status, "FAIL");
  assert.equal(summarizeSuite(webcodecs, result('layout broken: {\n' + webcodecs.marker), 10).status, "FAIL");
});

test("missing prebuilt browser directory is BLOCKED before launching suites", () => {
  const child = spawnSync(process.execPath, [path.join(__dirname, "run-browser-tests.cjs")], {
    env: { ...process.env, PLAYWRIGHT_BROWSERS_PATH: "/nonexistent/comelit-browser-test" },
    encoding: "utf8", timeout: 10000,
  });
  assert.equal(child.status, 2);
  assert.match(child.stderr, /BROWSER_VERIFY_SUMMARY=.*"status":"BLOCKED"/);
  assert.match(child.stderr, /PLAYWRIGHT_BROWSERS_PATH/);
  assert.doesNotMatch(child.stdout, /BROWSER_DEPENDENCIES=/);
});
