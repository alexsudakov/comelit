"use strict";

// One offline entry point for GitHub CI and project-specific Native VERIFY.
// Setup/download is an image-build or CI preparation step, NEVER a test step.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const { createHash } = require("node:crypto");
const { spawnSync } = require("node:child_process");

const root = path.resolve(__dirname, "../..");
const suites = [
  { name: "viewer.browser.cjs", marker: "viewer shadow layout and stalled-ICE fallback: PASS" },
  { name: "webcodecs.browser.cjs", marker: "webcodecs mock canary: PASS", layout: true },
];
const sha256 = value => createHash("sha256").update(value).digest("hex");

function inside(parent, child) {
  const relative = path.relative(parent, child);
  return relative !== "" && relative !== ".." &&
    !relative.startsWith(".." + path.sep) && !path.isAbsolute(relative);
}

function preflight() {
  const browserRoot = process.env.PLAYWRIGHT_BROWSERS_PATH;
  assert.ok(browserRoot && path.isAbsolute(browserRoot) &&
    fs.statSync(browserRoot, { throwIfNoEntry: false })?.isDirectory(), "PLAYWRIGHT_BROWSERS_PATH must be an existing absolute directory");
  const lockBytes = fs.readFileSync(path.join(root, "package-lock.json"));
  const lock = JSON.parse(lockBytes);
  const versions = {};
  const modulePaths = {};
  for (const name of ["playwright", "playwright-core"]) {
    const installedPath = require.resolve(name + "/package.json");
    modulePaths[name] = fs.realpathSync(installedPath);
    const installed = require(installedPath).version;
    const required = lock.packages?.["node_modules/" + name]?.version;
    assert.ok(required, "dependency must be pinned in package-lock.json: " + name);
    assert.equal(installed, required, name + " version differs from lock");
    versions[name] = installed;
  }
  // An immutable VERIFY image is prepared for one dependency lock. Do not
  // silently use a stale image after the consumer changes package-lock.json.
  const imageLock = process.env.COMELIT_VERIFY_BROWSER_LOCK;
  if (imageLock !== undefined) {
    assert.ok(path.isAbsolute(imageLock), "project image lock path must be absolute");
    assert.equal(sha256(fs.readFileSync(imageLock)), sha256(lockBytes),
      "candidate lock does not match the prebuilt VERIFY image; provision and qualify a new image");
    const modules = fs.realpathSync(path.join(path.dirname(imageLock), "node_modules"));
    for (const name of Object.keys(modulePaths)) {
      assert.ok(inside(modules, modulePaths[name]), name + " resolved outside the prebuilt image dependencies");
    }
  }
  assert.equal(versions.playwright, versions["playwright-core"], "Playwright packages must match");
  const metadata = JSON.parse(fs.readFileSync(
    path.join(path.dirname(modulePaths["playwright-core"]), "browsers.json"), "utf8"));
  const expected = metadata.browsers.find(b => b.name === "chromium")?.browserVersion;
  assert.match(expected || "", /^\d+\.\d+\.\d+\.\d+$/, "pinned Chromium version missing");
  const executable = require("playwright").chromium.executablePath();
  const actualPath = fs.realpathSync(executable);
  assert.ok(inside(fs.realpathSync(browserRoot), actualPath), "Chromium executable outside configured browser root");
  fs.accessSync(actualPath, fs.constants.X_OK);
  const probe = spawnSync(actualPath, ["--version"], { encoding: "utf8", timeout: 15000 });
  assert.equal(probe.status, 0, "Chromium version probe failed: " + (probe.error || probe.stderr || ""));
  const actual = (probe.stdout || "").match(/\b(\d+\.\d+\.\d+\.\d+)\b/)?.[1];
  assert.equal(actual, expected, "Chromium version differs from locked Playwright metadata");
  return { playwright: versions.playwright, chromium: actual, lock_sha256: sha256(lockBytes) };
}

function summarizeSuite(suite, result, duration) {
  const stdout = result.stdout || "";
  const lines = stdout.split(/\r?\n/);
  const completed = lines.some(line => line.trim() === suite.marker);
  let layoutChecks = 0;
  let layoutValid = true;
  for (const line of lines.filter(l => l.startsWith("layout "))) {
    layoutChecks += 1;
    try {
      const row = JSON.parse(line.slice(line.indexOf(": {") + 2));
      if (!Array.isArray(row.failures) || row.failures.length) layoutValid = false;
    } catch (_) {
      layoutValid = false;
    }
  }
  let reason = null;
  if (result.error || result.signal || result.status !== 0) {
    reason = result.error?.code || result.signal || "nonzero-exit";
  } else if (!completed) {
    reason = "missing-completion-marker";
  } else if (!layoutValid || (suite.layout && layoutChecks === 0)) {
    reason = "layout-evidence-missing-or-failed";
  }
  return {
    suite: suite.name, status: reason === null ? "PASS" : "FAIL",
    exit_code: result.status, duration_ms: duration, completion_marker: completed,
    layout_checks: layoutChecks, reason,
    ...(reason ? { diagnostic: ((result.stderr || "").slice(-1200) + "\n" + stdout.slice(-600)) } : {}),
  };
}

function main() {
  // Isolate incidental browser profile/config writes from a logged-in user's
  // desktop and from the read-only container root. No browser setup in VERIFY.
  process.env.PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD = "1";
  let temporary;
  let dependencies;
  const results = [];
  try {
    temporary = fs.mkdtempSync(path.join(os.tmpdir(), "comelit-browser-"));
    process.env.HOME = temporary;
    process.env.XDG_CONFIG_HOME = path.join(temporary, "config");
    process.env.XDG_CACHE_HOME = path.join(temporary, "cache");
    process.env.XDG_RUNTIME_DIR = path.join(temporary, "runtime");
    for (const dir of ["config", "cache", "runtime"]) fs.mkdirSync(path.join(temporary, dir), { mode: 0o700 });
    dependencies = preflight();
    console.log("BROWSER_DEPENDENCIES=" + JSON.stringify(dependencies));
    for (const suite of suites) {
      const start = Date.now();
      const child = spawnSync(process.execPath, [path.join(__dirname, suite.name)], {
        cwd: root, env: process.env, encoding: "utf8",
        maxBuffer: 16 * 1024 * 1024, timeout: 180000,
      });
      if (child.stdout) process.stdout.write(child.stdout);
      if (child.stderr) process.stderr.write(child.stderr);
      results.push(summarizeSuite(suite, child, Date.now() - start));
    }
    const passed = results.length === suites.length && results.every(row => row.status === "PASS");
    console.log("BROWSER_VERIFY_SUMMARY=" + JSON.stringify({
      status: passed ? "PASS" : "FAIL", ...dependencies, suites: results,
    }));
    return passed ? 0 : 1;
  } catch (error) {
    console.error("BROWSER_VERIFY_SUMMARY=" + JSON.stringify({
      status: "BLOCKED", reason: error.message, suites: results,
    }));
    return 2;
  } finally {
    if (temporary) fs.rmSync(temporary, { recursive: true, force: true });
  }
}

if (require.main === module) process.exitCode = main();
module.exports = { suites, summarizeSuite };
