const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

const cardPath = path.resolve(
  __dirname,
  "../../custom_components/comelit/frontend/comelit-card.js",
);
const viewerPath = path.resolve(
  __dirname,
  "../../custom_components/comelit/frontend/miniapp/webcodecs.js",
);

const hostPath = path.resolve(
  __dirname,
  "../../custom_components/comelit/frontend/miniapp/host.js",
);

const panelViewports = [[480, 431], [480, 432], [480, 479], [480, 480]];
const otherViewports = [[320, 568], [360, 800], [390, 844], [800, 480],
  [768, 1024], [1024, 768], [1920, 1080]];

async function checkLayout(page, label, fullScreen = false) {
  const result = await page.evaluate(fullScreen => {
    window.scrollTo(0, 0);
    const root = document.documentElement;
    const shell = document.querySelector(".miniapp-shell") || document.body;
    const card = document.querySelector("comelit-card");
    const cardRoot = card.shadowRoot;
    const viewerRoot = (card._intercomViewerElement || card._viewerElement)?.shadowRoot;
    const surface = cardRoot.querySelector("ha-card");
    const surfaceBounds = surface.getBoundingClientRect();
    const visible = element => element.getClientRects().length > 0;
    const roots = [shell, cardRoot, viewerRoot].filter(Boolean);
    const buttons = roots.flatMap(node => [...node.querySelectorAll("button")]).filter(visible);
    const failures = [];
    if (!cardRoot.querySelector('[data-tab-panel="intercom"]').hidden) {
      for (const selector of surface.classList.contains("wall-call") ? ["[data-door-action]"] : ["[data-intercom-select]", "[data-door-action]"]) {
        if (cardRoot.querySelectorAll(selector).length !== 2 ||
            buttons.filter(button => button.matches(selector)).length !== 2) {
          failures.push(`Both ${selector} buttons must be visible`);
        }
      }
    }
    const statuses = [
      ...cardRoot.querySelectorAll(".call-banner, .panel-status, .runtime-status, " +
        ".action-message, .intercom-feed.notice, .wall-message [role=status]"),
      ...(viewerRoot?.querySelectorAll(".embedded-status, .embedded-status [role='status']") || []),
      ...shell.querySelectorAll("#panelMuteStatus, #startupStatus"),
    ].filter(element => visible(element) && element.textContent.trim());
    const canvas = viewerRoot?.querySelector("canvas");
    const elements = [...buttons, ...statuses, ...(canvas && visible(canvas) ? [canvas] : [])];
    const bounds = elements.map(element => {
      const {x, y, width, height, right, bottom} = element.getBoundingClientRect();
      const name = element.textContent.trim().replace(/\s+/g, " ") || element.tagName;
      const {left, right: edge} = element.getRootNode() === document
        ? {left: 0, right: root.clientWidth} : surfaceBounds;
      if (x < left - 0.5 || right > edge + 0.5 ||
          (fullScreen && (y < -0.5 || bottom > root.clientHeight + 0.5))) {
        failures.push(`${name} clipped at ${x},${y} (${width} × ${height})`);
      }
      if (element.scrollWidth > element.clientWidth && element.clientWidth > 0) {
        failures.push(`${name} has horizontal overflow`);
      }
      return {x, y, width, height, right, bottom, name};
    });
    buttons.forEach((element, index) => {
      const {x, y, width, height, name} = bounds[index];
      if (width < 44 || height < 44) failures.push(`${name} target is ${width} × ${height}`);
      if (!fullScreen) return;
      const centerX = x + width / 2;
      const centerY = y + height / 2;
      for (const [px, py] of [[x + 2, centerY], [x + width - 2, centerY],
        [centerX, y + 2], [centerX, y + height - 2], [centerX, centerY]]) {
        let hit = document.elementFromPoint(px, py);
        while (hit?.shadowRoot) {
          const inner = hit.shadowRoot.elementFromPoint(px, py);
          if (inner === hit) break;
          hit = inner;
        }
        if (!element.contains(hit)) failures.push(`${name} is covered at ${px},${py}`);
      }
    });
    statuses.forEach(element => {
      const style = getComputedStyle(element);
      if (parseFloat(style.fontSize) < 13 || style.visibility !== "visible" ||
          (element.clientHeight > 0 && element.scrollHeight > element.clientHeight)) {
        failures.push(`Unreadable status ${element.textContent.trim()}`);
      }
    });
    bounds.forEach((a, index) => {
      for (let other = index + 1; other < bounds.length; other += 1) {
        const b = bounds[other];
        if (elements[index].contains(elements[other]) ||
            elements[other].contains(elements[index])) continue;
        if (Math.min(a.right, b.right) - Math.max(a.x, b.x) > 0.5 &&
            Math.min(a.bottom, b.bottom) - Math.max(a.y, b.y) > 0.5) {
          failures.push(`${a.name} overlaps ${b.name}`);
        }
      }
    });
    for (const node of new Set([root, document.scrollingElement, shell, surface])) {
      if (node.scrollWidth > node.clientWidth ||
          (fullScreen && node.scrollHeight > node.clientHeight)) {
        failures.push(`${node.tagName} scrolls: ${node.scrollWidth} × ${node.scrollHeight} in ` +
          `${node.clientWidth} × ${node.clientHeight}`);
      }
    }
    if (canvas && (getComputedStyle(canvas).objectFit !== "contain" ||
                   (!surface.classList.contains("wall-call") && (canvas.width !== 640 || canvas.height !== 360)))) {
      failures.push("Canvas must contain the full 640 × 360 frame");
    }
    return {
      failures, bounds,
      viewport: [root.clientWidth, root.clientHeight],
      scroll: [root.scrollWidth, root.scrollHeight],
    };
  }, fullScreen);
  assert.ok(result.bounds.length > 0, label);
  assert.deepEqual(result.failures, [], `${label}: ${JSON.stringify(result)}`);
  console.log(`layout ${label}: ${JSON.stringify(result)}`);
}

async function main() {
  await require("./panel-mic-pacing.cjs")();
  const browser = await chromium.launch({
    headless: true,
    executablePath: chromium.executablePath(),
    args: ["--disable-crash-reporter"],
  });
  const logs = [];
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 780 } });
    page.on("console", (message) => {
      if (message.type() === "log") {
        logs.push(message.text());
      }
    });
    const debugUrl = "https://legacy.fixture/api/comelit/miniapp?webcodecs_debug=1";
    await page.route(debugUrl, route => route.fulfill({status:200, contentType:"text/html", body:"<!doctype html>"}));
    await page.goto(debugUrl);
    await page.setContent("<comelit-card id=\"card\"></comelit-card>");
    await page.evaluate(() => {
      window.__webcodecs = {
        sockets: [],
        chunks: [],
        supportChecks: [],
        drawCount: 0,
        closedFrames: 0,
        parkCalls: [],
        unexpectedRequests: [],
        unexpectedPlayers: [],
      };

      window.fetch = async (url, options = {}) => {
        const [endpoint, query] = url.split("?");
        if (endpoint === "/api/comelit/miniapp/entrance/park") {
          window.__webcodecs.parkCalls.push({
            url,
            method: options.method,
            marker: options.headers?.["X-Comelit-MiniApp-Request"],
          });
          if (query) {
            await new Promise(resolve => { window.__webcodecs.resolvePark = resolve; });
          }
          return { ok: true, status: 200, json: async () => ({parked: true, timeout_seconds: 60}) };
        }
        window.__webcodecs.unexpectedRequests.push(String(url));
        throw new Error("unexpected fetch: " + url);
      };

      for (const name of ["MediaSource", "RTCPeerConnection", "Hls"]) {
        window[name] = class {
          constructor() {
            window.__webcodecs.unexpectedPlayers.push(name);
            throw new Error("unexpected player");
          }
        };
      }
      CanvasRenderingContext2D.prototype.drawImage = function () {
        window.__webcodecs.drawCount += 1;
      };

      window.VideoDecoder = class {
        static async isConfigSupported(config) {
          window.__webcodecs.supportChecks.push(config);
          if (window.__webcodecs.deferSupport) {
            await new Promise(resolve => { window.__webcodecs.resolveSupport = resolve; });
          }
          return { supported: true, config };
        }
        constructor(init) {
          this.init = init;
          this.decodeQueueSize = 0;
          this.state = "unconfigured";
        }
        configure(config) {
          this.config = config;
          this.state = "configured";
        }
        decode(chunk) {
          window.__webcodecs.chunks.push({
            type: chunk.type,
            timestamp: chunk.timestamp,
            byteLength: chunk.data.byteLength,
          });
          this.decodeQueueSize += 1;
          setTimeout(() => {
            this.decodeQueueSize -= 1;
            this.init.output({
              timestamp: chunk.timestamp,
              codedWidth: 640,
              codedHeight: 258,
              visibleRect: { width: 640, height: 258 },
              displayWidth: 640,
              displayHeight: 360,
              close() {
                window.__webcodecs.closedFrames += 1;
              },
            });
          }, chunk.timestamp === -1 ? (window.__webcodecs.seedDelay || 0) : 0);
        }
        async flush() {}
        close() {
          this.state = "closed";
        }
      };

      window.EncodedVideoChunk = class {
        constructor(init) {
          this.type = init.type;
          this.timestamp = init.timestamp;
          this.data = init.data;
        }
      };

      window.WebSocket = class {
        static OPEN = 1;
        static CLOSING = 2;
        static CLOSED = 3;
        constructor(url) {
          this.url = url;
          this.readyState = 0;
          this.sent = [];
          window.__webcodecs.sockets.push(this);
          setTimeout(() => {
            this.readyState = WebSocket.OPEN;
            this.onopen?.();
          }, 0);
        }
        send(data) {
          this.sent.push(data);
        }
        close() {
          this.readyState = WebSocket.CLOSED;
          this.onclose?.();
        }
        emitText(payload) {
          this.onmessage?.({ data: JSON.stringify(payload) });
        }
        emitBinary(buffer) {
          this.onmessage?.({ data: buffer });
        }
      };

      window.__frame = () => {
        const payload = new Uint8Array([0, 0, 0, 1, 0x65, 0x88]);
        const buffer = new ArrayBuffer(36 + payload.length);
        const view = new DataView(buffer);
        view.setUint8(0, 2);
        view.setUint8(1, 1 | 4);
        view.setUint16(2, 0, false);
        view.setUint32(4, 1, false);
        view.setUint32(8, 0, false);
        view.setUint32(12, 33333, false);
        view.setUint32(16, 0, false);
        view.setUint32(20, 0, false);
        view.setUint32(24, 0, false);
        view.setUint32(28, 0, false);
        view.setUint32(32, payload.length, false);
        new Uint8Array(buffer, 36).set(payload);
        return buffer;
      };
    });
    await page.addScriptTag({ path: viewerPath });
    await page.addScriptTag({ path: cardPath });

    await page.evaluate(() => {
      const card = document.getElementById("card");
      card.setConfig({
        default_tab: "intercom",
        webcodecs: { enabled: true },
        surveillance: { include: ["camera.fixture_parking_c", "camera.fixture_courtyard_main"] },
      });
      card.hass = {
        comelitMiniApp: true,
        states: {
          "camera.fixture_parking_c": {
            state: "idle",
            attributes: { friendly_name: "Parking fixture C" },
          },
          "camera.fixture_courtyard_main": {
            state: "idle",
            attributes: { friendly_name: "Courtyard fixture" },
          },
          "sensor.comelit_call_state": {
            state: "idle",
            attributes: {media_attached: false},
          },
          "sensor.comelit_listener_status": {
            state: "ready",
            attributes: {preview_transport_ready: true},
          },
          "camera.comelit_entrance": {
            state: "idle",
            // The integration publishes the media-manager state on every write;
            // the card's reopen gate is fail-closed, so an idle channel must be
            // explicit here.
            attributes: {
              friendly_name: "Comelit — Камера подъезда",
              media_active: false,
              media_phase: "inactive",
            },
          },
        },
        callWS: async (message) => {
          if (message?.type === "config/entity_registry/list") {
            return [
              {
                entity_id: "sensor.comelit_listener_status",
                platform: "comelit",
                unique_id: "comelit_listener_status",
                labels: [],
              },
              {
                entity_id: "sensor.comelit_call_state",
                platform: "comelit",
                unique_id: "comelit_call_state",
                labels: [],
              },
              {
                entity_id: "camera.comelit_entrance",
                platform: "comelit",
                unique_id: "comelit_entrance_camera",
                labels: [],
                name: null,
                original_name: "Comelit — Камера подъезда",
              },
            ];
          }
          return [];
        },
        callService: async () => {},
      };
    });

    await page.waitForFunction(() => document.getElementById("card")._registryLoaded === true);
    const tabCount = await page.evaluate(() => {
      const card = document.getElementById("card");
      return card.shadowRoot.querySelectorAll("[data-tab]").length;
    });
    assert.equal(tabCount, 3);
    assert.equal(await page.evaluate(() => window.__webcodecs.sockets.length), 0);

    await page.evaluate(() => {
      const card = document.getElementById("card");
      card.shadowRoot.querySelector('[data-tab="webcodecs"]').click();
    });
    assert.equal(await page.evaluate(() => window.__webcodecs.sockets.length), 0);
    const entranceOption = await page.evaluate(() => {
      const card = document.getElementById("card");
      const viewer = card.shadowRoot.querySelector("miniapp-webcodecs-viewer");
      return [...viewer.shadowRoot.querySelectorAll("[data-camera] option")]
        .some((option) => option.value === "camera.comelit_entrance");
    });
    assert.equal(entranceOption, false);

    const refreshRegression = await page.evaluate(() => {
      const card = document.getElementById("card");
      const viewer = card.shadowRoot.querySelector("miniapp-webcodecs-viewer");
      const root = viewer.shadowRoot;
      const select = root.querySelector("[data-camera]");
      const result = root.querySelector("[data-result]");
      const canvas = root.querySelector("[data-canvas]");
      window.__webcodecs.uiCanvas = canvas;
      window.__webcodecs.uiResult = result;
      select.value = "camera.fixture_courtyard_main";
      select.dispatchEvent(new Event("change", { bubbles: true }));
      result.textContent = Array.from({ length: 80 }, (_, index) => `line-${index}`).join("\n");
      result.scrollTop = 120;
      const beforeScroll = result.scrollTop;
      const baseHass = card._hass;
      for (let index = 0; index < 10; index += 1) {
        card.hass = {
          ...baseHass,
          states: { ...baseHass.states },
        };
      }
      const sameSelect = root.querySelector("[data-camera]") === select;
      const sameResult = root.querySelector("[data-result]") === result;
      const sameCanvas = root.querySelector("[data-canvas]") === canvas;
      const selected = root.querySelector("[data-camera]").value;
      const afterScroll = root.querySelector("[data-result]").scrollTop;
      select.value = "camera.fixture_parking_c";
      select.dispatchEvent(new Event("change", { bubbles: true }));
      return { sameSelect, sameResult, sameCanvas, selected, beforeScroll, afterScroll };
    });
    assert.equal(refreshRegression.sameSelect, true);
    assert.equal(refreshRegression.sameResult, true);
    assert.equal(refreshRegression.sameCanvas, true);
    assert.equal(refreshRegression.selected, "camera.fixture_courtyard_main");
    assert.equal(refreshRegression.afterScroll, refreshRegression.beforeScroll);

    await page.evaluate(() => {
      const card = document.getElementById("card");
      card.shadowRoot.querySelector("miniapp-webcodecs-viewer")
        .shadowRoot.querySelector("[data-start]").click();
    });
    await page.waitForFunction(() => window.__webcodecs.sockets.length === 1);
    await page.waitForFunction(() => window.__webcodecs.sockets[0].sent.length === 1);
    const sent = await page.evaluate(() => window.__webcodecs.sockets[0].sent[0]);
    assert.equal(sent, JSON.stringify({ type: "webcodecs", value: "h264" }));

    await page.evaluate(() => {
      const socket = window.__webcodecs.sockets[0];
      socket.emitText({ type: "source_open", server_elapsed_ms: 120 });
      socket.emitText({ type: "source_packet", server_elapsed_ms: 145 });
      socket.emitText({
        type: "hello",
        protocol: 2,
        entity_id: "camera.fixture_parking_c",
        codec: "avc1.640029",
        max_unit_bytes: 1048576,
        session_max_seconds: 120,
        zero_transcode: true,
        source_kind: "ordinary_rtsp",
        comelit_entrance_open: false,
        comelit_media_started: false,
      });
      socket.emitBinary(window.__frame());
    });
    await page.waitForFunction(() => window.__webcodecs.drawCount === 1);
    await page.evaluate(() => {
      const card = document.getElementById("card");
      card.shadowRoot.querySelector("miniapp-webcodecs-viewer")
        .shadowRoot.querySelector("[data-stop]").click();
    });
    await page.waitForFunction(() => window.__webcodecs.closedFrames === 1);
    await page.waitForFunction(() => {
      const card = document.getElementById("card");
      return card.shadowRoot.querySelector("miniapp-webcodecs-viewer")
        .shadowRoot.querySelector("[data-result]").textContent.includes("RESULT=PASS");
    });

    const postRunRefresh = await page.evaluate(() => {
      const card = document.getElementById("card");
      const root = card.shadowRoot.querySelector("miniapp-webcodecs-viewer").shadowRoot;
      const result = root.querySelector("[data-result]");
      result.scrollTop = 60;
      const beforeScroll = result.scrollTop;
      const baseHass = card._hass;
      for (let index = 0; index < 10; index += 1) {
        card.hass = {
          ...baseHass,
          states: { ...baseHass.states },
        };
      }
      return {
        sameCanvas: root.querySelector("[data-canvas]") === window.__webcodecs.uiCanvas,
        sameResult: root.querySelector("[data-result]") === window.__webcodecs.uiResult,
        beforeScroll,
        afterScroll: root.querySelector("[data-result]").scrollTop,
      };
    });
    assert.equal(postRunRefresh.sameCanvas, true);
    assert.equal(postRunRefresh.sameResult, true);
    assert.equal(postRunRefresh.afterScroll, postRunRefresh.beforeScroll);

    const state = await page.evaluate(() => ({
      supportChecks: window.__webcodecs.supportChecks,
      chunks: window.__webcodecs.chunks,
      drawCount: window.__webcodecs.drawCount,
      result: document.getElementById("card").shadowRoot
        .querySelector("miniapp-webcodecs-viewer").shadowRoot
        .querySelector("[data-result]").textContent,
    }));
    assert.deepEqual(state.supportChecks[0], {
      codec: "avc1.640029",
      optimizeForLatency: true,
    });
    assert.deepEqual(state.chunks[0], {
      type: "key",
      timestamp: 33333,
      byteLength: 6,
    });
    assert.equal(state.drawCount, 1);
    for (const key of [
      "=== COMELIT MINIAPP WEBCODECS LIVE CANARY ===",
      "RESULT=PASS",
      "FUNCTIONAL_PASS=true",
      "TRANSPORT_BACKLOG_OBSERVED=unknown",
      "ENTITY_ID=camera.fixture_parking_c",
      "ZERO_TRANSCODE=true",
      "SOURCE_KIND=ordinary_rtsp",
      "SOURCE_OPEN_MS=",
      "FIRST_SOURCE_PACKET_MS=",
      "SOURCE_STARTUP_MS=",
      "SOURCE_PACKET_TO_BINARY_MS=",
      "BINARY_TO_DECODE_MS=",
      "SOURCE_PTS_DRIFT_MS=",
      "SERVER_QUEUE_DRIFT_MS=",
      "TRANSPORT_DRIFT_MS=",
      "DECODE_P50_MS=",
      "FIRST_DECODED_FRAME_MS=",
      "RECEIVE_TO_DRAW_P50_MS=",
      "COMELIT_MEDIA_STARTED=false",
      "DOOR_ACTIONS=0",
      "GATE_ACTIONS=0",
    ]) {
      assert.ok(state.result.includes(key), key + "\n" + state.result);
    }
    assert.ok(logs.includes(state.result));

    await page.evaluate(() => {
      const card = document.getElementById("card");
      card.setConfig({
        default_tab: "intercom",
        surveillance: { include: ["camera.fixture_parking_c"] },
      });
    });
    const defaultTabs = await page.evaluate(() => {
      const card = document.getElementById("card");
      return {
        tabs: [...card.shadowRoot.querySelectorAll("[data-tab]")]
          .map((button) => button.textContent.trim()),
        hasPanel: Boolean(card.shadowRoot.querySelector("miniapp-webcodecs-viewer")),
      };
    });
    assert.deepEqual(defaultTabs, {
      tabs: ["Домофон", "Видеонаблюдение"],
      hasPanel: false,
    });

    // Entrance is available from the standard tab independently of diagnostics
    // and the legacy intercom_primary configuration key.
    await page.evaluate(() => {
      window.__webcodecs.legacyMounts = 0;
      window.loadCardHelpers = async () => ({
        createCardElement: async (config) => {
          window.__webcodecs.legacyMounts += 1;
          const node = document.createElement("div");
          node.dataset.legacyViewer = config.entity;
          return node;
        },
      });

      const card = document.getElementById("card");
      card.setConfig({
        default_tab: "intercom",
        webcodecs: {
          enabled: false,
          intercom_primary: false,
          surveillance_primary: true,
        },
        surveillance: { include: ["camera.fixture_parking_c", "camera.fixture_courtyard_main"] },
      });
      card.shadowRoot.querySelector("[data-intercom-camera-toggle]").click();
    });

    await page.waitForFunction(() => window.__webcodecs.sockets.length === 2);
    await page.waitForFunction(() => window.__webcodecs.sockets[1].sent.length === 1);
    const productionSurface = await page.evaluate(() => {
      const card = document.getElementById("card");
      const viewer = card.shadowRoot.querySelector("#intercom-viewer miniapp-webcodecs-viewer");
      return {
        tabs: [...card.shadowRoot.querySelectorAll("[data-tab]")]
          .map((button) => button.textContent.trim()),
        embedded: Boolean(viewer),
        hasStart: Boolean(viewer?.shadowRoot.querySelector("[data-start]")),
        hasResult: Boolean(viewer?.shadowRoot.querySelector("[data-result]")),
      };
    });
    assert.deepEqual(productionSurface, {
      tabs: ["Домофон", "Видеонаблюдение"],
      embedded: true,
      hasStart: false,
      hasResult: false,
    });

    await page.evaluate(() => {
      const socket = window.__webcodecs.sockets[1];
      socket.emitText({ type: "intercom_media_ready", server_elapsed_ms: 3900 });
      socket.emitText({ type: "source_open", server_elapsed_ms: 3950 });
      socket.emitText({ type: "source_packet", server_elapsed_ms: 3970 });
      socket.emitText({
        type: "hello",
        protocol: 2,
        entity_id: "camera.comelit_entrance",
        codec: "avc1.42C01E",
        max_unit_bytes: 1048576,
        session_max_seconds: 600,
        zero_transcode: true,
        source_kind: "comelit_entrance_rtp",
        comelit_entrance_open: true,
        comelit_media_started: true,
      });
      socket.emitBinary(window.__frame());
    });
    await page.waitForFunction(() => window.__webcodecs.drawCount === 2);

    const preservedViewer = await page.evaluate(() => {
      const card = document.getElementById("card");
      const before = card.shadowRoot.querySelector(
        "#intercom-viewer miniapp-webcodecs-viewer",
      );
      window.__webcodecs.productionViewer = before;
      card._render();
      const after = card.shadowRoot.querySelector(
        "#intercom-viewer miniapp-webcodecs-viewer",
      );
      return {
        sameNode: before === after,
        connected: Boolean(after?.isConnected),
        sockets: window.__webcodecs.sockets.length,
      };
    });
    assert.deepEqual(preservedViewer, {
      sameNode: true,
      connected: true,
      sockets: 2,
    });

    await page.evaluate(() => {
      window.__webcodecs.sockets[1].emitText({
        type: "error",
        code: "source_open_failed",
      });
    });
    await page.waitForFunction(() => !document.getElementById("card")._intercomViewerOpen);
    assert.deepEqual(await page.evaluate(() => ({
      mounts: window.__webcodecs.legacyMounts,
      closed: window.__webcodecs.sockets[1].readyState === WebSocket.CLOSED,
    })), {mounts: 0, closed: true});

    await page.evaluate(() => {
      const card = document.getElementById("card");
      card.hass = {...card._hass, states: {...card._hass.states,
        "sensor.comelit_call_state": {
          state: "ringing",
          attributes: {panel: "entrance", event_id: "attached-browser-test", media_attached: true},
        },
      }};
      card.shadowRoot.querySelector("[data-intercom-camera-toggle]").click();
    });
    await page.waitForFunction(() => window.__webcodecs.sockets.length === 3);
    await page.waitForFunction(() => window.__webcodecs.sockets[2].sent.length === 1);
    await page.evaluate(() => {
      const socket = window.__webcodecs.sockets[2];
      socket.emitText({ type: "intercom_media_ready", server_elapsed_ms: 100 });
      socket.emitText({ type: "source_open", server_elapsed_ms: 130 });
      socket.emitText({ type: "source_packet", server_elapsed_ms: 150 });
      socket.emitText({
        type: "hello",
        protocol: 2,
        entity_id: "camera.comelit_entrance",
        codec: "avc1.42C01E",
        max_unit_bytes: 1048576,
        session_max_seconds: 600,
        zero_transcode: true,
        source_kind: "comelit_attached_miniapp_rtp",
        comelit_entrance_open: true,
        comelit_media_started: true,
        attached_webcodecs: true,
      });
      socket.emitBinary(window.__frame());
    });
    await page.waitForFunction(() => window.__webcodecs.drawCount === 3);
    await page.evaluate(() => {
      window.__webcodecs.sockets[2].emitText({
        type: "error",
        code: "attached_webcodecs_transport_closed",
      });
    });
    await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 0)));
    const attachedCloseTerminal = await page.evaluate(() => {
      const card = document.getElementById("card");
      const socket = window.__webcodecs.sockets[2];
      return {
        mounts: window.__webcodecs.legacyMounts,
        closed: socket.readyState === WebSocket.CLOSED,
        eventId: JSON.parse(socket.sent[0]).event_id,
        viewerConnected: Boolean(card._intercomViewerElement?.isConnected),
      };
    });
    assert.deepEqual(attachedCloseTerminal, {
      mounts: 0, closed: true, eventId: "attached-browser-test", viewerConnected: false,
    });

    await page.evaluate(() => {
      const card = document.getElementById("card");
      window.__webcodecs.savedVideoDecoder = window.VideoDecoder;
      delete window.VideoDecoder;
      card.shadowRoot.querySelector("[data-intercom-camera-toggle]").click();
    });
    await page.waitForFunction(() => !document.getElementById("card")._intercomViewerOpen);
    assert.deepEqual(await page.evaluate(() => ({
      sockets: window.__webcodecs.sockets.length,
      legacy: window.__webcodecs.legacyMounts,
      requests: window.__webcodecs.unexpectedRequests,
      players: window.__webcodecs.unexpectedPlayers,
    })), {sockets: 3, legacy: 0, requests: [], players: []});

    // An ordinary preview can park during explicit tab navigation.
    await page.evaluate(() => {
      window.VideoDecoder = window.__webcodecs.savedVideoDecoder;
      const card = document.getElementById("card");
      card.hass = {...card._hass, states: {...card._hass.states,
        "sensor.comelit_call_state": {state: "idle", attributes: {media_attached: false}},
      }};
      card.shadowRoot.querySelector("[data-intercom-camera-toggle]").click();
    });
    await page.waitForFunction(() => window.__webcodecs.sockets.length === 4);
    await page.waitForFunction(() => window.__webcodecs.sockets[3].sent.length === 1);
    await page.evaluate(() => {
      const socket = window.__webcodecs.sockets[3];
      socket.emitText({ type: "intercom_media_ready", server_elapsed_ms: 180 });
      socket.emitText({ type: "source_open", server_elapsed_ms: 200 });
      socket.emitText({ type: "source_packet", server_elapsed_ms: 220 });
      socket.emitText({
        type: "hello",
        protocol: 2,
        entity_id: "camera.comelit_entrance",
        codec: "avc1.42C01E",
        max_unit_bytes: 1048576,
        session_max_seconds: 600,
        zero_transcode: true,
        source_kind: "comelit_entrance_rtp",
        comelit_entrance_open: true,
        comelit_media_started: true,
      });
      socket.emitBinary(window.__frame());
    });
    await page.waitForFunction(() => window.__webcodecs.drawCount === 4);

    // Production ordinary surveillance path: the normal two-tab surface uses
    // the already live-validated WebCodecs transport first. Terminal failures
    // fall back to the existing picture-entity MSE -> WebRTC -> HLS chain.
    const surveillanceSocketBase = await page.evaluate(() => {
      window.__webcodecs.legacyMounts = 0;
      window.__webcodecs.surveillanceSocketBase =
        window.__webcodecs.sockets.length;
      const card = document.getElementById("card");
      card.shadowRoot.querySelector('[data-tab="surveillance"]').click();
      return window.__webcodecs.surveillanceSocketBase;
    });
    assert.equal(surveillanceSocketBase, 4);
    await page.waitForFunction(() => window.__webcodecs.parkCalls.length === 1);
    await page.waitForFunction(
      (index) => window.__webcodecs.sockets[index].readyState === WebSocket.CLOSED,
      3,
    );
    assert.deepEqual(
      await page.evaluate(() => window.__webcodecs.parkCalls[0]),
      {
        url: "/api/comelit/miniapp/entrance/park",
        method: "POST",
        marker: "1",
      },
    );

    const surveillanceMount = await page.evaluate(() => {
      const card = document.getElementById("card");
      const viewer = card.shadowRoot.querySelector(
        "#viewer miniapp-webcodecs-viewer",
      );
      return {
        primary: card._webcodecsSurveillancePrimary(),
        selected: card._selectedCamera,
        viewer: Boolean(viewer),
        connected: Boolean(viewer?.isConnected),
        embedded: viewer?._embedded === true,
        autoStart: viewer?._autoStart === true,
        autoStartConsumed: viewer?._autoStartConsumed === true,
      };
    });
    assert.deepEqual(surveillanceMount, {
      primary: true,
      selected: "camera.fixture_courtyard_main",
      viewer: true,
      connected: true,
      embedded: true,
      autoStart: true,
      autoStartConsumed: true,
    });
    await page.waitForFunction(
      (base) => window.__webcodecs.sockets.length > base,
      surveillanceSocketBase,
    );
    const surveillanceSocketUrls = await page.evaluate(
      (base) => window.__webcodecs.sockets.slice(base).map((socket) => socket.url),
      surveillanceSocketBase,
    );
    assert.equal(
      surveillanceSocketUrls.length,
      1,
      "ordinary surveillance must create exactly one WebCodecs socket: " +
        JSON.stringify(surveillanceSocketUrls),
    );
    await page.waitForFunction(
      (index) => window.__webcodecs.sockets[index].sent.length === 1,
      surveillanceSocketBase,
    );
    const surveillanceSurface = await page.evaluate(() => {
      const card = document.getElementById("card");
      const viewer = card.shadowRoot.querySelector("#viewer miniapp-webcodecs-viewer");
      return {
        tabs: [...card.shadowRoot.querySelectorAll("[data-tab]")]
          .map((button) => button.textContent.trim()),
        selected: card._selectedCamera,
        embedded: Boolean(viewer),
        hasStart: Boolean(viewer?.shadowRoot.querySelector("[data-start]")),
        hasResult: Boolean(viewer?.shadowRoot.querySelector("[data-result]")),
      };
    });
    assert.deepEqual(surveillanceSurface, {
      tabs: ["Домофон", "Видеонаблюдение"],
      selected: "camera.fixture_courtyard_main",
      embedded: true,
      hasStart: false,
      hasResult: false,
    });

    await page.evaluate((index) => {
      const socket = window.__webcodecs.sockets[index];
      socket.emitText({ type: "source_open", server_elapsed_ms: 4700 });
      socket.emitText({ type: "source_packet", server_elapsed_ms: 4720 });
      socket.emitText({
        type: "hello",
        protocol: 2,
        entity_id: "camera.fixture_courtyard_main",
        codec: "avc1.42C02A",
        max_unit_bytes: 1048576,
        session_max_seconds: 600,
        zero_transcode: true,
        source_kind: "ordinary_rtsp",
        comelit_entrance_open: false,
        comelit_media_started: false,
      });
      socket.emitBinary(window.__frame());
    }, surveillanceSocketBase);
    await page.waitForFunction(() => window.__webcodecs.drawCount === 5);
    assert.equal(
      await page.evaluate(() => window.__webcodecs.legacyMounts),
      0,
      "successful ordinary WebCodecs playback must not mount legacy",
    );

    const preservedSurveillanceViewer = await page.evaluate(() => {
      const card = document.getElementById("card");
      const before = card.shadowRoot.querySelector(
        "#viewer miniapp-webcodecs-viewer",
      );
      card._render();
      const after = card.shadowRoot.querySelector(
        "#viewer miniapp-webcodecs-viewer",
      );
      return {
        sameNode: before === after,
        connected: Boolean(after?.isConnected),
        sockets: window.__webcodecs.sockets.length,
      };
    });
    assert.deepEqual(preservedSurveillanceViewer, {
      sameNode: true,
      connected: true,
      sockets: surveillanceSocketBase + 1,
    });

    await page.evaluate((index) => {
      window.__webcodecs.sockets[index].emitText({
        type: "error",
        code: "source_open_failed",
      });
    }, surveillanceSocketBase);
    await page.waitForFunction(() => window.__webcodecs.legacyMounts === 1);
    const surveillanceFallback = await page.evaluate(() => {
      const card = document.getElementById("card");
      return card.shadowRoot.querySelector("#viewer [data-legacy-viewer]")
        ?.dataset.legacyViewer;
    });
    assert.equal(surveillanceFallback, "camera.fixture_courtyard_main");

    // Re-entering Surveillance is an explicit user navigation and retries the
    // primary transport once. Ordinary duration_limit then falls back, while
    // Entrance keeps its no-auto-restart ceiling semantics.
    await page.evaluate(() => {
      const card = document.getElementById("card");
      card.shadowRoot.querySelector('[data-tab="intercom"]').click();
      card.shadowRoot.querySelector('[data-tab="surveillance"]').click();
    });
    await page.waitForFunction(
      (base) => window.__webcodecs.sockets.length > base + 1,
      surveillanceSocketBase,
    );
    assert.equal(
      await page.evaluate(() => window.__webcodecs.sockets.length),
      surveillanceSocketBase + 2,
    );
    await page.evaluate((index) => {
      window.__webcodecs.sockets[index].emitText({
        type: "eos",
        reason: "duration_limit",
      });
    }, surveillanceSocketBase + 1);
    await page.waitForFunction(() => window.__webcodecs.legacyMounts === 2);

    // Ordinary WebCodecs capability absence is terminal for the primary path
    // and must fall back without constructing a WSS session.
    const socketsBeforeUnsupported = await page.evaluate(
      () => window.__webcodecs.sockets.length,
    );
    await page.evaluate(() => {
      window.__webcodecs.savedVideoDecoder = window.VideoDecoder;
      delete window.VideoDecoder;
      const card = document.getElementById("card");
      card.shadowRoot.querySelector('[data-tab="intercom"]').click();
      card.shadowRoot.querySelector('[data-tab="surveillance"]').click();
    });
    await page.waitForFunction(() => window.__webcodecs.legacyMounts === 3);
    assert.equal(
      await page.evaluate(() => window.__webcodecs.sockets.length),
      socketsBeforeUnsupported,
      "unsupported WebCodecs must fall back before opening WSS",
    );
    assert.equal(
      await page.evaluate(() => {
        const card = document.getElementById("card");
        return card.shadowRoot.querySelector("#viewer [data-legacy-viewer]")
          ?.dataset.legacyViewer;
      }),
      "camera.fixture_courtyard_main",
    );

    // Start a fresh primary viewer, switch cameras, then inject a late event
    // from the disconnected old socket. Generation guards must ignore it.
    await page.evaluate(() => {
      window.VideoDecoder = window.__webcodecs.savedVideoDecoder;
      const card = document.getElementById("card");
      card.shadowRoot.querySelector('[data-tab="intercom"]').click();
      card.shadowRoot.querySelector('[data-tab="surveillance"]').click();
    });
    await page.waitForFunction(
      (base) => window.__webcodecs.sockets.length === base + 1,
      socketsBeforeUnsupported,
    );
    const staleDvorSocketIndex = socketsBeforeUnsupported;
    await page.waitForFunction(
      (index) => window.__webcodecs.sockets[index].sent.length === 1,
      staleDvorSocketIndex,
    );

    await page.evaluate(() => {
      const card = document.getElementById("card");
      card.shadowRoot.querySelector(
        '[data-camera="camera.fixture_parking_c"]',
      ).click();
    });
    await page.waitForFunction(
      (base) => window.__webcodecs.sockets.length === base + 2,
      socketsBeforeUnsupported,
    );
    const parkingSocketIndex = socketsBeforeUnsupported + 1;
    const switchedState = await page.evaluate((oldIndex) => {
      const card = document.getElementById("card");
      return {
        selected: card._selectedCamera,
        oldSocketClosed:
          window.__webcodecs.sockets[oldIndex].readyState === WebSocket.CLOSED,
        webcodecsMounted: Boolean(
          card.shadowRoot.querySelector("#viewer miniapp-webcodecs-viewer"),
        ),
      };
    }, staleDvorSocketIndex);
    assert.deepEqual(switchedState, {
      selected: "camera.fixture_parking_c",
      oldSocketClosed: true,
      webcodecsMounted: true,
    });

    await page.evaluate((oldIndex) => {
      window.__webcodecs.sockets[oldIndex].emitText({
        type: "error",
        code: "source_open_failed",
      });
    }, staleDvorSocketIndex);
    await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 0)));
    assert.equal(
      await page.evaluate(() => window.__webcodecs.legacyMounts),
      3,
      "stale callback after camera switch must not start legacy fallback",
    );

    // Leaving Surveillance disconnects the active ordinary viewer. A late
    // callback from that closed socket must likewise be ignored.
    await page.evaluate(() => {
      document.getElementById("card").shadowRoot
        .querySelector('[data-tab="intercom"]').click();
    });
    assert.equal(
      await page.evaluate((index) =>
        window.__webcodecs.sockets[index].readyState === WebSocket.CLOSED
      , parkingSocketIndex),
      true,
      "leaving Surveillance must close the active WebCodecs socket",
    );
    await page.evaluate((index) => {
      window.__webcodecs.sockets[index].emitText({
        type: "error",
        code: "source_open_failed",
      });
    }, parkingSocketIndex);
    await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 0)));
    assert.deepEqual(
      await page.evaluate(() => {
        const card = document.getElementById("card");
        return {
          legacyMounts: window.__webcodecs.legacyMounts,
          viewerReleased: card._viewerElement === undefined,
        };
      }),
      {
        legacyMounts: 3,
        viewerReleased: true,
      },
    );

    // An ordinary camera that is already unavailable must retain the legacy
    // picture-entity behavior so a later HA state recovery can be reflected
    // without requiring the user to switch cameras or reopen the card.
    const socketsBeforeUnavailable = await page.evaluate(
      () => window.__webcodecs.sockets.length,
    );
    await page.evaluate(() => {
      const card = document.getElementById("card");
      const baseHass = card._hass;
      card.hass = {
        ...baseHass,
        states: {
          ...baseHass.states,
          "camera.fixture_parking_c": {
            ...baseHass.states["camera.fixture_parking_c"],
            state: "unavailable",
          },
        },
      };
      card.shadowRoot.querySelector('[data-tab="surveillance"]').click();
    });
    await page.waitForFunction(() => window.__webcodecs.legacyMounts === 4);
    assert.equal(
      await page.evaluate(() => window.__webcodecs.sockets.length),
      socketsBeforeUnavailable,
      "unavailable ordinary camera must not open WebCodecs WSS",
    );
    assert.equal(
      await page.evaluate(() => {
        const card = document.getElementById("card");
        return card.shadowRoot.querySelector("#viewer [data-legacy-viewer]")
          ?.dataset.legacyViewer;
      }),
      "camera.fixture_parking_c",
    );


    // P136: a real shared-card state update closes the old viewer on a new
    // Ring, never mounts a fallback automatically, and permits exactly one
    // explicit attached join. Repeated state updates preserve that viewer.
    const beforeRing = await page.evaluate(() => {
      const card = document.getElementById("card");
      card.setConfig({
        default_tab: "intercom",
        webcodecs: {intercom_primary: true, surveillance_primary: true},
        surveillance: {include: ["camera.fixture_parking_c", "camera.fixture_courtyard_main"]},
      });
      const base = window.__webcodecs.sockets.length;
      card.shadowRoot.querySelector("[data-intercom-camera-toggle]").click();
      return base;
    });
    await page.waitForFunction(base => window.__webcodecs.sockets.length === base + 1, beforeRing);
    await page.waitForFunction(base => window.__webcodecs.sockets[base].sent.length === 1, beforeRing);
    const handoff = await page.evaluate(base => {
      const card = document.getElementById("card");
      const oldViewer = card._intercomViewerElement;
      const legacy = window.__webcodecs.legacyMounts;
      const update = (attached) => {
        card.hass = {...card._hass, states: {...card._hass.states,
          "sensor.comelit_call_state": {
            state: "ringing", attributes: {
              panel: "entrance", event_id: "p136-synthetic-ring",
              media_attached: attached,
            },
          },
        }};
      };
      update(false);
      const waiting = card.shadowRoot.querySelector("[data-intercom-camera-toggle]").disabled;
      // Simulate a delayed event from the already-disconnected old viewer.
      oldViewer.dispatchEvent(new CustomEvent("comelit-webcodecs-terminal", {
        detail: {reason: "source_open_failed"},
      }));
      update(true);
      const button = card.shadowRoot.querySelector("[data-intercom-camera-toggle]");
      const result = {
        waiting,
        open: card._intercomViewerOpen,
        oldClosed: window.__webcodecs.sockets[base].readyState === WebSocket.CLOSED,
        buttonEnabled: !button.disabled,
        buttonText: button.textContent.trim(),
        sockets: window.__webcodecs.sockets.length,
        legacyUnchanged: window.__webcodecs.legacyMounts === legacy,
      };
      button.click();
      window.__p136RepeatState = () => update(true);
      return result;
    }, beforeRing);
    assert.deepEqual(handoff, {
      waiting: true, open: false, oldClosed: true, buttonEnabled: true,
      buttonText: "Показать камеру", sockets: beforeRing + 1, legacyUnchanged: true,
    });
    await page.waitForFunction(base => window.__webcodecs.sockets.length === base + 2, beforeRing);
    await page.waitForFunction(base => window.__webcodecs.sockets[base + 1].sent.length === 1, beforeRing);
    assert.equal(await page.evaluate(() => {
      const card = document.getElementById("card");
      const viewer = card._intercomViewerElement;
      window.__p136RepeatState();
      return card._intercomViewerOpen && viewer === card._intercomViewerElement && viewer.isConnected;
    }), true);
    assert.equal(await page.evaluate(() => window.__webcodecs.sockets.length), beforeRing + 2);
    await page.evaluate(() => {
      document.getElementById("card").shadowRoot.querySelector("[data-intercom-camera-toggle]").click();
    });
    await page.waitForFunction(base => window.__webcodecs.sockets[base + 1].readyState === WebSocket.CLOSED, beforeRing);
    console.log("P136_RING_EXPLICIT_REOPEN_BROWSER=PASS");

    // Ordinary close is viewer-only. Only the dedicated Mini App action
    // sends app_exit, and duplicate clicks share one result.
    // The Ring is still active after hiding the viewer. Do not silently
    // close Telegram or acquire a replacement viewer to end it.
    assert.equal(await page.evaluate(async () => {
      const card = document.getElementById("card");
      return await card.requestMiniAppExit();
    }), false);
    assert.equal(await page.evaluate(() => window.__webcodecs.parkCalls.length), 1);
    await page.evaluate(() => document.getElementById("card").shadowRoot
      .querySelector("[data-intercom-camera-toggle]").click());
    await page.waitForFunction(base => window.__webcodecs.sockets.length === base + 3, beforeRing);
    await page.waitForFunction(base => window.__webcodecs.sockets[base + 2].sent.length === 1, beforeRing);
    const pendingPark = await page.evaluate(index => {
      const card = document.getElementById("card");
      const viewer = card._intercomViewerElement;
      const socket = window.__webcodecs.sockets[index];
      card.shadowRoot.querySelector('[data-tab="surveillance"]').click();
      window.__p136RepeatState();
      card._render();
      return {
        activeTab: card._activeTab,
        blocked: viewer._presentationBlocked,
        connected: viewer.isConnected && viewer.liveSocket === socket,
        commands: socket.sent.map(raw => JSON.parse(raw).type),
        request: window.__webcodecs.parkCalls[1],
      };
    }, beforeRing + 2);
    assert.deepEqual(pendingPark, {
      activeTab: "surveillance",
      blocked: true,
      connected: true,
      commands: ["webcodecs"],
      request: {
        url: "/api/comelit/miniapp/entrance/park?event_id=p136-synthetic-ring",
        method: "POST",
        marker: "1",
      },
    });
    await page.evaluate(() => window.__webcodecs.resolvePark());
    await page.waitForFunction(index => window.__webcodecs.sockets[index].readyState === WebSocket.CLOSED, beforeRing + 2);
    const exitSocketIndex = await page.evaluate(() => {
      const card = document.getElementById("card");
      card.shadowRoot.querySelector('[data-tab="intercom"]').click();
      const index = window.__webcodecs.sockets.length;
      card.shadowRoot.querySelector("[data-intercom-camera-toggle]").click();
      return index;
    });
    await page.waitForFunction(index => window.__webcodecs.sockets[index]?.sent.length === 1, exitSocketIndex);
    const exitResult = await page.evaluate(async index => {
      const card = document.getElementById("card");
      const viewer = card._intercomViewerElement;
      const originalEvent = viewer.eventId;
      viewer.eventId = "different-ring";
      if (await card.requestMiniAppExit() !== false) throw new Error("stale viewer");
      viewer.eventId = originalEvent;
      const socket = window.__webcodecs.sockets[index];
      socket.readyState = WebSocket.CLOSED;
      const disconnected = await card.requestMiniAppExit();
      socket.readyState = WebSocket.OPEN;
      const first = card.requestMiniAppExit();
      const second = card.requestMiniAppExit();
      const same = first === second;
      socket.emitText({type: "app_exit_result", released: true});
      return {disconnected, same, released: await first,
        sent: socket.sent.filter(raw => JSON.parse(raw).type === "app_exit").length};
    }, exitSocketIndex);
    assert.deepEqual(exitResult, {disconnected: false, same: true, released: true, sent: 1});
    console.log("P136_EXPLICIT_EXIT_BROWSER_MOCK=PASS");

    for (const scenario of ["ha", "miniapp", "disconnect"]) {
      const miniApp = scenario !== "ha";
      const result = await page.evaluate(async ({miniApp, scenario}) => {
        const viewer = document.createElement("miniapp-webcodecs-viewer");
        viewer.hass = {comelitMiniApp: miniApp,
          callWS: async ({path}) => ({path: path + "?authSig=fixture"})};
        viewer.embedded = true;
        viewer.eventId = "synthetic-ring";
        viewer.cameras = [{entityId: "camera.comelit_entrance",
          name: "Entrance", kind: "intercom_entrance"}];
        document.body.append(viewer);
        try {
          await viewer._start();
          const socket = viewer._socket;
          await new Promise(resolve => setTimeout(resolve, 20));
          const answer = viewer.shadowRoot.querySelector("[data-answer]");
          const hangup = viewer.shadowRoot.querySelector("[data-hangup]");
          const mic = viewer.shadowRoot.querySelector("[data-mic]");
          const hiddenBeforeAdmission = answer.hidden && hangup.hidden;
          socket.emitText({
            type: "intercom_media_ready", hangup: true, audio: 1, talk: true, call_phase: "ringing",
          });
          const answerOffered = !answer.hidden;
          const micBeforeAnswer = mic.disabled;
          viewer.blockPresentation(true);
          answer.click();
          hangup.click();
          viewer.blockPresentation(false);
          answer.click();
          answer.click();
          socket.emitText({type: "answer_result", accepted: true});
          socket.emitText({type: "audio", v: 1, tx: false, call_phase: "answering"});
          const micBeforeBinding = mic.disabled;
          socket.emitText({type: "audio", v: 1, tx: true, binding: 4, call_phase: "in_call"});
          const micAfterBinding = !mic.disabled;
          hangup.click();
          hangup.click();
          if (miniApp) {
            // Active playback + muted mic at exit (P139M). The server
            // revokes both on the single app_exit, without a preceding off.
            viewer._audioListenSocket = socket;
            viewer._audioListening = true;
            viewer._micState = "muted";
            const track = {stopped: false, stop() { this.stopped = true; }};
            viewer._audioStream = {getTracks: () => [track]};
            const exit = viewer.requestAppExit();
            if (exit !== viewer.requestAppExit() || !viewer.hangupPending ||
                !track.stopped || viewer._audioListenSocket) throw new Error("unsafe exit");
            if (scenario === "disconnect") {
              socket.close();
              socket.emitText({type: "app_exit_result", released: true});
            } else {
              socket.emitText({type: "app_exit_result", released: false});
            }
            if (await exit || viewer.hangupPending) throw new Error("false confirmation");
          } else {
            socket.emitText({type: "hangup_result", released: false});
          }
          return {
            hiddenBeforeAdmission, answerOffered, answerHidden: answer.hidden,
            micBeforeAnswer, micBeforeBinding, micAfterBinding,
            offered: !hangup.hidden, attempted: hangup.disabled,
            status: viewer.shadowRoot.querySelector("[data-hangup-status]").textContent,
            commands: socket.sent.map(raw => JSON.parse(raw).type),
          };
        } finally {
          viewer.remove();
        }
      }, {miniApp, scenario});
      assert.deepEqual(result, {
        hiddenBeforeAdmission: true, answerOffered: true, answerHidden: true,
        micBeforeAnswer: true, micBeforeBinding: true, micAfterBinding: true,
        offered: !miniApp, attempted: true,
        status: miniApp ? "" : "Завершение вызова не подтверждено.",
        commands: ["webcodecs", "answer", miniApp ? "app_exit" : "hangup"],
      });
    }

    for (const [miniApp, sampleRate] of [
      [false, 44100], [false, 48000], [true, 44100], [true, 48000],
    ]) {
      const callbackCount = 40;
      const localClose = sampleRate === 48000;
      const logStart = logs.length;
      const result = await page.evaluate(async ({miniApp, sampleRate, callbackCount, localClose}) => {
        const viewer = document.createElement("miniapp-webcodecs-viewer");
        viewer.hass = {comelitMiniApp: miniApp,
          callWS: async ({path}) => ({path: path + "?authSig=fixture"})};
        viewer.embedded = true;
        viewer.cameras = [{entityId: "camera.comelit_entrance",
          name: "Entrance", kind: "intercom_entrance"}];

        const originalContext = window.AudioContext;
        const mediaDescriptor = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");
        const hiddenDescriptor = Object.getOwnPropertyDescriptor(document, "hidden");
        let track;
        let requests = 0, played = 0, echoCancellation, captureOptions;
        const node = () => ({connect() {}, disconnect() {}});
        window.AudioContext = class {
          state = "suspended";
          sampleRate = sampleRate;
          currentTime = 0;
          async resume() { this.state = "running"; }
          async close() { this.state = "closed"; }
          createMediaStreamSource() { return node(); }
          createScriptProcessor() { return node(); }
          createBuffer(channels, size, rate) {
            return {duration: size / rate, getChannelData: () => new Float32Array(size)};
          }
          createBufferSource() {
            return {...node(), start() {
              played += 1;
              queueMicrotask(() => this.onended?.());
            }, stop() {}};
          }
        };
        const devices = {async getUserMedia(options) {
          echoCancellation = options.audio.echoCancellation;
          captureOptions = options;
          if (++requests === 1) throw new DOMException("Permission denied", "NotAllowedError");
          const current = new EventTarget();
          Object.assign(current, {readyState: "live", enabled: true, stopped: false,
            stop() { this.stopped = true; }});
          track = current;
          return {getTracks: () => [current], getAudioTracks: () => [current]};
        }};
        const setDevices = value => Object.defineProperty(navigator, "mediaDevices",
          {configurable: true, value});
        setDevices(devices);

        document.body.append(viewer);
        try {
          await viewer._start();
          const socket = viewer.liveSocket || viewer._socket;
          await new Promise(resolve => setTimeout(resolve, 20));
          socket.emitText({type: "intercom_media_ready", audio: 1, talk: true,
            audio_tx: true, binding: 4, audio_scope: "p1"});
          const packet = new Uint8Array(321);
          packet[0] = 0xa1;
          socket.emitBinary(packet.buffer);
          const initiallySilent = played === 0 && requests === 0;
          const listen = viewer.shadowRoot.querySelector("[data-listen]");
          listen.click();
          await Promise.resolve();
          const listenRequest = socket.sent.some(item =>
            typeof item === "string" && JSON.parse(item).action === "listen");
          socket.emitText({type: "audio", v: 1, rx: "ready", tx: true, binding: 4, mic: "off"});
          socket.emitBinary(packet.buffer);
          await viewer._toggleMic();
          const denied = viewer.shadowRoot.querySelector("[data-audio-status]").textContent;
          setDevices(undefined);
          await viewer._toggleMic();
          const missing = viewer.shadowRoot.querySelector("[data-audio-status]").textContent;
          setDevices(devices);
          await viewer._toggleMic();
          socket.emitText({type: "audio", v: 1, rx: "ready", tx: true, binding: 4, mic: "ready"});
          const process = viewer._micProcessor.onaudioprocess;
          const commandsBeforeMute = socket.sent.length;
          listen.click();
          socket.emitBinary(packet.buffer);
          const speakerOff = listen.textContent === "Включить звук" &&
            played === 1 && viewer._stats.audioPlaybackCompleted === 1 &&
            !track.stopped && track.enabled &&
            JSON.parse(socket.sent.at(-1)).action === "unlisten";
          listen.click();
          await Promise.resolve();
          socket.emitBinary(packet.buffer);
          await Promise.resolve();
          const speakerOn = listen.textContent === "Выключить звук" &&
            played === 2 && viewer._stats.audioPlaybackCompleted === 2 &&
            socket.sent.length === commandsBeforeMute + 2 &&
            JSON.parse(socket.sent.at(-1)).action === "listen" &&
            viewer.liveSocket === socket && viewer._micProcessor.onaudioprocess === process;
          viewer._audioContext.createBuffer = () => { throw new Error("playback fixture"); };
          socket.emitBinary(packet.buffer);
          const playbackError = listen.textContent === "Включить звук" &&
            viewer.shadowRoot.querySelector("[data-audio-status]").textContent
              .includes("Ошибка воспроизведения звука.") &&
            !track.stopped && viewer.liveSocket === socket &&
            socket.sent.length === commandsBeforeMute + 3 &&
            JSON.parse(socket.sent.at(-1)).action === "unlisten";
          const event = {playbackTime: 0, inputBuffer: {
            getChannelData: () => new Float32Array(512).fill(0.1),
          }};
          const frames = () => socket.sent.filter(item => item instanceof Uint8Array).length;
          const frameCallbacks = [];
          for (let block = 1; block <= callbackCount; block++) {
            const playbackTime = block * 512 / sampleRate;
            viewer._audioContext.currentTime = playbackTime;
            const previous = frames();
            process({...event, playbackTime});
            for (let frame = previous; frame < frames(); frame++) frameCallbacks.push(block);
          }
          const beforeMute = frames();
          const scopedAudioCounters = viewer._stats.audioScope === "p1" &&
            viewer._stats.audioWsRxFrames > viewer._stats.audioPlaybackCompleted &&
            viewer._stats.audioMicWsFrames === beforeMute;
          event.playbackTime = viewer._audioContext.currentTime;
          await viewer._toggleMic();
          process(event);
          process(event);
          const muted = !track.enabled && frames() === beforeMute;
          await viewer._toggleMic();
          socket.emitText({type: "audio", v: 1, rx: "ready", tx: true, binding: 4, mic: "ready"});
          track.dispatchEvent(new Event("ended"));
          process(event);
          process(event);
          const permissionRevoked = track.stopped && !viewer._audioStream &&
            frames() === beforeMute && socket.sent.some(item =>
              typeof item === "string" && JSON.parse(item).action === "release");
          await viewer._toggleMic();
          socket.emitText({type: "audio", v: 1, rx: "ready", tx: true, binding: 4, mic: "ready"});
          const afterPermission = viewer._micProcessor.onaudioprocess;
          Object.defineProperty(document, "hidden", {configurable: true, value: true});
          document.dispatchEvent(new Event("visibilitychange"));
          afterPermission(event);
          afterPermission(event);
          socket.emitBinary(packet.buffer);
          Object.defineProperty(document, "hidden", {configurable: true, value: false});
          document.dispatchEvent(new Event("visibilitychange"));
          const videoOpen = viewer.liveSocket === socket;
          const noAutoResume = requests === 3 && !viewer._audioStream;
          let resolvePermission;
          setDevices({getUserMedia: () => new Promise(resolve => { resolvePermission = resolve; })});
          const pendingMic = viewer._toggleMic();
          const rawBeforeRebind = socket.sent.length;
          socket.emitText({type: "audio", v: 1, rx: "ready", tx: true, binding: 6, mic: "off"});
          const staleTrack = {stopped: false, stop() { this.stopped = true; }};
          resolvePermission({getTracks: () => [staleTrack]});
          await pendingMic;
          const noStaleClaim = staleTrack.stopped && !viewer._audioStream &&
            socket.sent.length === rawBeforeRebind;
          const lateMessage = socket.onmessage;
          if (localClose) {
            if (miniApp) {
              const exit = viewer.requestAppExit();
              socket.emitText({type: "app_exit_result", released: true});
              if (!await exit) throw new Error("Expected a confirmed Mini App exit");
            }
            // The card removes the element and then calls close().
            viewer.remove();
            viewer.close();
          } else {
            socket.close();
          }
          lateMessage({data: packet.buffer});
          return {initiallySilent, listenRequest, speakerOff, speakerOn, playbackError, scopedAudioCounters,
            frameCallbacks, beforeMute, played, muted, denied, missing,
            echoCancellation, captureOptions, permissionRevoked, noAutoResume, noStaleClaim, stopped: track.stopped,
            afterHide: frames(), videoOpen, socketClosed: socket.readyState === WebSocket.CLOSED};
        } finally {
          viewer.remove();
          window.AudioContext = originalContext;
          if (mediaDescriptor) Object.defineProperty(navigator, "mediaDevices", mediaDescriptor);
          else delete navigator.mediaDevices;
          if (hiddenDescriptor) Object.defineProperty(document, "hidden", hiddenDescriptor);
          else delete document.hidden;
        }
      }, {miniApp, sampleRate, callbackCount, localClose});
      const samplesPerFrame = sampleRate / 50;
      const expectedFrames = Math.floor(callbackCount * 512 / samplesPerFrame);
      const expectedCallbacks = Array.from({length: expectedFrames},
        (_, index) => Math.ceil((index + 1) * samplesPerFrame / 512));
      assert(expectedCallbacks.some((block, index) => block - expectedCallbacks[index - 1] === 1));
      assert.deepEqual(result, {
        initiallySilent: true, listenRequest: true, speakerOff: true, speakerOn: true,
        playbackError: true, scopedAudioCounters: true,
        frameCallbacks: expectedCallbacks, beforeMute: expectedFrames, played: 2, muted: true,
        denied: "Звук включён · Микрофон недоступен.", echoCancellation: true, captureOptions: {audio: {echoCancellation: true}},
        missing: "Звук включён · Микрофон недоступен.", permissionRevoked: true,
        noAutoResume: true, noStaleClaim: true,
        stopped: true, afterHide: expectedFrames, videoOpen: true, socketClosed: true,
      });
      if (localClose) {
        assert.deepEqual(logs.slice(logStart).filter(line => line.includes("P139_AUDIO_SCOPE=")), [
          [
            "P139_AUDIO_SCOPE=p1",
            "P139_AUDIO_BROWSER_RX_FRAMES=6",
            "P139_AUDIO_PLAYBACK_COMPLETED_FRAMES=2",
            `P139_AUDIO_MIC_WS_FRAMES=${expectedFrames}`,
          ].join("\n"),
        ]);
      }
    }

    for (const panel of [true, false]) {
      const seeded = await page.evaluate(async (panel) => {
        const viewer = document.createElement("miniapp-webcodecs-viewer");
        viewer.hass = {comelitMiniApp: true, comelitPanel: panel};
        viewer.embedded = true;
        viewer.eventId = "seed-ring";
        viewer.cameras = [{entityId: "camera.comelit_entrance", kind: "intercom_entrance"}];
        document.body.append(viewer);
        try {
          await viewer._start();
          const socket = viewer._socket;
          const draws = window.__webcodecs.drawCount;
          const closed = window.__webcodecs.closedFrames;
          const chunks = window.__webcodecs.chunks.length;
          socket.emitText({type: "hello", protocol: 2, codec: "avc1.42801E",
            attached_webcodecs: true, decoder_seed: btoa("\x00\x00\x00\x01\x65\x88")});
          await new Promise(resolve => setTimeout(resolve, 20));
          const seedOnly = {frames: viewer._stats.frames, units: viewer._stats.units,
            first: viewer._stats.firstDecodedAt, timer: !!viewer._timer,
            draws: window.__webcodecs.drawCount - draws,
            closed: window.__webcodecs.closedFrames - closed};
          if (panel) {
            socket.emitBinary(window.__frame());
            await new Promise(resolve => setTimeout(resolve, 20));
          }
          return {url: socket.url, seedOnly, frames: viewer._stats.frames,
            units: viewer._stats.units, draws: window.__webcodecs.drawCount-draws,
            timestamps: window.__webcodecs.chunks.slice(chunks).map(c => c.timestamp),
            error: viewer._stats.error};
        } finally { viewer.remove(); }
      }, panel);
      assert.equal(seeded.url.includes("decoder_seed=idr-v1"), panel);
      assert.deepEqual(seeded.seedOnly, {frames: 0, units: 0, first: null,
        timer: panel, draws: 0, closed: panel ? 1 : 0});
      assert.deepEqual(seeded.timestamps, panel ? [-1, 33333] : []);
      assert.equal(seeded.frames, panel ? 1 : 0);
      assert.equal(seeded.units, panel ? 1 : 0);
      assert.equal(seeded.draws, panel ? 1 : 0);
      assert.equal(seeded.error, panel ? null : "decoder_error");
    }
    const seedRaces = await page.evaluate(async () => {
      async function makeViewer() {
        const viewer = document.createElement("miniapp-webcodecs-viewer");
        viewer.hass = {comelitMiniApp: true, comelitPanel: true};
        viewer.embedded = true;
        viewer.eventId = "seed-race";
        viewer.cameras = [{entityId: "camera.comelit_entrance", kind: "intercom_entrance"}];
        document.body.append(viewer);
        await viewer._start();
        // A real WebSocket cannot deliver hello until it has opened. Wait for
        // the mock's asynchronous open before exercising duplicate hello.
        await new Promise(resolve => setTimeout(resolve, 20));
        if (viewer._socket.readyState !== WebSocket.OPEN) throw new Error("mock not open");
        return viewer;
      }
      const hello = {type: "hello", protocol: 2, codec: "avc1.42801E",
        attached_webcodecs: true, decoder_seed: btoa("\x00\x00\x00\x01\x65\x88")};
      const viewer = await makeViewer();
      const drawBefore = window.__webcodecs.drawCount;
      const closeBefore = window.__webcodecs.closedFrames;
      window.__webcodecs.seedDelay = 100;
      viewer._socket.emitText(hello);
      viewer._socket.emitBinary(window.__frame());
      await new Promise(resolve => setTimeout(resolve, 25));
      const first = viewer._stats.firstDecodedAt;
      const early = {frames: viewer._stats.frames, units: viewer._stats.units,
        pending: viewer._pendingReceives.length, draws: window.__webcodecs.drawCount-drawBefore};
      await new Promise(resolve => setTimeout(resolve, 120));
      const late = {frames: viewer._stats.frames, units: viewer._stats.units,
        sameFirst: first === viewer._stats.firstDecodedAt, pending: viewer._pendingReceives.length,
        draws: window.__webcodecs.drawCount-drawBefore, closed: window.__webcodecs.closedFrames-closeBefore};
      viewer.remove();
      window.__webcodecs.seedDelay = 0;
      const duplicate = await makeViewer();
      window.__webcodecs.deferSupport = true;
      const count = window.__webcodecs.chunks.length;
      const socket = duplicate._socket;
      socket.emitText(hello);
      socket.emitText(hello);
      window.__webcodecs.deferSupport = false;
      window.__webcodecs.resolveSupport();
      await new Promise(resolve => setTimeout(resolve, 20));
      const dup = {error: duplicate._stats.error, running: duplicate._running,
        chunks: window.__webcodecs.chunks.length-count, closed: socket.readyState === WebSocket.CLOSED};
      duplicate.remove();
      return {early, late, dup};
    });
    assert.deepEqual(seedRaces, {
      early: {frames: 1, units: 1, pending: 0, draws: 1},
      late: {frames: 1, units: 1, sameFirst: true, pending: 0, draws: 1, closed: 2},
      dup: {error: "protocol_mismatch", running: false, chunks: 0, closed: true},
    });
    console.log("PANEL_DECODER_SEED_MOCK=PASS");

    // Let Chromium render PCM through the real AudioContext and speaker graph.
    await page.evaluate(async () => {
      const viewer = document.createElement("miniapp-webcodecs-viewer");
      viewer.hass = {comelitMiniApp: true};
      viewer.id = "real-audio-viewer";
      window.__audioViewer = viewer;
      viewer.embedded = true;
      viewer.cameras = [{entityId: "camera.comelit_entrance",
        name: "Entrance", kind: "intercom_entrance"}];
      document.body.append(viewer);
      await viewer._start();
      const socket = viewer._socket;
      await new Promise(resolve => setTimeout(resolve, 20));
      socket.emitText({type: "intercom_media_ready", audio: 1, talk: true, audio_tx: true, binding: 4});
    });
    const speaker = page.locator("#real-audio-viewer [data-listen]");
    await speaker.click();
    await page.waitForFunction(() => window.__audioViewer._audioListenSocket);
    const playback = await page.evaluate(() => {
      const viewer = window.__audioViewer;
      const socket = viewer.liveSocket;
      socket.emitText({type: "audio", v: 1, rx: "ready", tx: true, binding: 4, mic: "off"});
      const waiting = viewer.shadowRoot.querySelector("[data-audio-status]").textContent;
      const packet = new ArrayBuffer(321);
      const pcm = new DataView(packet);
      pcm.setUint8(0, 0xa1);
      for (let i = 0; i < 160; i++) pcm.setInt16(1 + i * 2, 8192, true);
      window.__audioPacket = packet;
      socket.emitBinary(packet);
      const [source] = viewer._audioSources;
      return {waiting, samples: source?.buffer.getChannelData(0)[0],
        realSource: source instanceof AudioBufferSourceNode};
    });
    assert.deepEqual(playback, {waiting: "Ожидаем аудио…", samples: 0.25, realSource: true});
    await page.waitForFunction(() =>
      window.__audioViewer.shadowRoot.querySelector("[data-audio-status]").textContent ===
        "Звук включён"
    );
    const interruptedPlayback = await page.evaluate(async () => {
      const viewer = window.__audioViewer;
      const socket = viewer.liveSocket;
      const listen = viewer.shadowRoot.querySelector("[data-listen]");
      socket.emitBinary(window.__audioPacket);
      const queued = viewer._audioSources.size;
      listen.click();
      socket.emitBinary(window.__audioPacket);
      const cleared = viewer._audioSources.size === 0;
      listen.click();
      viewer.blockPresentation(true);
      await Promise.resolve();
      viewer.blockPresentation(false);
      const result = {
        queued, cleared, socketOpen: viewer.liveSocket === socket,
        reset: listen.textContent === "Включить звук",
        commands: socket.sent.map(item => JSON.parse(item).action).filter(Boolean),
      };
      viewer.remove();
      delete window.__audioViewer;
      delete window.__audioPacket;
      return result;
    });
    assert.deepEqual(interruptedPlayback, {
      queued: 1, cleared: true, socketOpen: true, reset: true, commands: ["listen", "unlisten"],
    });

    // Activity is sent only on the negotiated current Mini App Entrance
    // socket, and never while hidden, blocked, or Telegram-deactivated.
    const activityResult = await page.evaluate(async () => {
      const viewer = document.createElement("miniapp-webcodecs-viewer");
      viewer.hass = {comelitMiniApp: true};
      viewer.embedded = true;
      viewer.cameras = [{entityId: "camera.comelit_entrance",
        name: "Entrance", kind: "intercom_entrance"}];
      document.body.append(viewer);
      const hidden = Object.getOwnPropertyDescriptor(document, "hidden");
      Object.defineProperty(document, "hidden", {configurable: true, value: false});
      let hostActive = true;
      viewer.hass = {comelitMiniApp: true, comelitHostActive: () => hostActive};
      let tick = null;
      let cleared = false;
      const originalInterval = window.setInterval;
      const originalClear = window.clearInterval;
      window.setInterval = (callback, delay) => {
        if (delay === 10000) { tick = callback; return 987654; }
        return originalInterval(callback, delay);
      };
      window.clearInterval = (id) => {
        if (id === 987654) cleared = true;
        else originalClear(id);
      };
      try {
        await viewer._start();
        const socket = viewer._socket;
        await new Promise(resolve => setTimeout(resolve, 20));
        socket.emitText({type: "intercom_media_ready", viewer_activity: true});
        const count = () => socket.sent.filter(raw => JSON.parse(raw).type === "viewer_active").length;
        const initial = count();
        tick();
        const renewed = count();
        hostActive = false;
        tick();
        const inactive = count();
        hostActive = true;
        Object.defineProperty(document, "hidden", {configurable: true, value: true});
        tick();
        const background = count();
        Object.defineProperty(document, "hidden", {configurable: true, value: false});
        viewer.blockPresentation(true);
        tick();
        const blocked = count();
        viewer.blockPresentation(false);
        const resumed = count();
        socket.bufferedAmount = 1;
        tick();
        const backpressure = count();
        socket.bufferedAmount = 0;
        viewer.close();
        tick();
        return {initial, renewed, inactive, background, blocked, resumed,
          backpressure, afterClose: count(), cleared,
          exit: socket.sent.filter(raw => JSON.parse(raw).type === "app_exit").length};
      } finally {
        viewer.remove();
        window.setInterval = originalInterval;
        window.clearInterval = originalClear;
        if (hidden) Object.defineProperty(document, "hidden", hidden);
        else delete document.hidden;
      }
    });
    assert.deepEqual(activityResult, {initial: 1, renewed: 2, inactive: 2,
      background: 2, blocked: 2, resumed: 3, backpressure: 3, afterClose: 3,
      cleared: true, exit: 0});
    console.log("P136_VIEWER_ACTIVITY_BROWSER=PASS");

    // Actual Mini App host plus shared card. Control when state requests
    // finish, including an older successful poll resolving after foreground.
    const miniAppMarkup = readFileSync(path.resolve(
      __dirname, "../../custom_components/comelit/miniapp/index.html",
    ), "utf8");
    const exitMarkup = miniAppMarkup.match(/<button id="exitMiniApp"[^]*?<\/button>/)[0];
    const hostBase = await page.evaluate(exitMarkup => {
      const fixture = document.getElementById("card");
      const states = {...fixture._hass.states, "sensor.comelit_call_state": {
        state: "idle", attributes: {media_attached: false},
      }};
      const registry = fixture._entityRegistry;
      fixture.remove();
      document.body.insertAdjacentHTML("beforeend", `
        <div id="startupStatus"></div><div id="fatalError"></div>
        ${exitMarkup}<comelit-card id="comelitCard"></comelit-card>
      `);
      const responses = [];
      const events = {};
      const originalInterval = window.setInterval;
      window.setInterval = (callback, delay) => {
        if (delay === 2000) {
          window.__previewStatePoll = callback;
          return 0;
        }
        return originalInterval(callback, delay);
      };
      const telegramListeners = {};
      window.Telegram = {WebApp: {
        initData: "browser-fixture", ready() {}, expand() {},
        close() { window.__telegramClosed = true; },
        isActive: true,
        onEvent(name, callback) {
          (telegramListeners[name] = telegramListeners[name] || []).push(callback);
          events[name] = (...args) => {
            for (const listener of [...(telegramListeners[name] || [])]) listener(...args);
          };
        },
        offEvent(name, callback) {
          telegramListeners[name] = (telegramListeners[name] || []).filter(
            listener => listener !== callback);
        },
      }};
      const ok = data => ({ok: true, json: async () => data});
      window.fetch = async (url, options) => {
        if (url.endsWith("/session")) return ok({});
        if (url.endsWith("/bootstrap")) return ok({
          states, entity_registry: registry, surveillance_entities: [],
        });
        if (url.endsWith("/state")) return new Promise((resolve, reject) => {
          responses.push(resolve);
          const signal = options?.signal;
          signal?.addEventListener("abort", () => reject(signal.reason), {once: true});
        });
        throw new Error("Unexpected fetch " + url);
      };
      window.__previewState = {
        responses, events,
        resolve(index, state, active = false) {
          const entrance = states["camera.comelit_entrance"];
          responses[index](ok({states: {
            ...states,
            "sensor.comelit_listener_status": {
              state, attributes: {preview_transport_ready: state === "ready"},
            },
            "camera.comelit_entrance": {...entrance, attributes: {
              ...entrance.attributes,
              media_phase: active ? "active" : "inactive", media_active: active,
              media_preview_joinable: active,
            }},
          }}));
        },
      };
      return window.__webcodecs.sockets.length;
    }, exitMarkup);
    await page.addScriptTag({path: hostPath});
    const toggle = page.locator("#comelitCard").locator("[data-intercom-camera-toggle]");
    await toggle.waitFor();
    await page.waitForFunction(() => window.__previewStatePoll &&
      document.querySelector("#comelitCard").shadowRoot.querySelector("[data-intercom-camera-toggle]")?.disabled === false);
    await page.evaluate(() => {
      window.__previewStatePoll(); // Older poll sees READY.
      window.Telegram.WebApp.isActive = false;
      window.__previewState.events.deactivated();
      window.Telegram.WebApp.isActive = true;
      window.__previewState.events.activated();
      window.__previewState.resolve(1, "starting");
    });
    await page.waitForFunction(() => document.querySelector("#comelitCard")._hass.states[
      "sensor.comelit_listener_status"].state === "starting");
    await page.evaluate(() => window.__previewState.resolve(0, "ready"));
    assert.equal(await toggle.isDisabled(), true);
    for (const [index, state] of [[2, "reconnecting"], [3, "error"], [4, "unknown"], [5, "ready"]]) {
      await page.evaluate(([i, value]) => {
        window.__previewStatePoll();
        window.__previewState.resolve(i, value);
      }, [index, state]);
      await page.waitForFunction(value => document.querySelector("#comelitCard")._hass.states[
        "sensor.comelit_listener_status"].state === value, state);
      assert.equal(await toggle.isDisabled(), state !== "ready");
      assert.equal(await page.evaluate(() => window.__webcodecs.sockets.length), hostBase);
    }

    await toggle.click();
    await page.evaluate(() => window.__previewState.resolve(6, "starting"));
    await page.waitForFunction(() => document.querySelector("#comelitCard")._hass.states[
      "sensor.comelit_listener_status"].state === "starting");
    assert.equal(await page.evaluate(() => window.__webcodecs.sockets.length), hostBase);
    await page.evaluate(() => {
      window.__previewStatePoll();
      window.__previewState.resolve(7, "ready");
    });
    await toggle.click();
    await page.evaluate(() => window.__previewState.resolve(8, "ready"));
    await page.waitForFunction(index => window.__webcodecs.sockets[index]?.sent.length === 1, hostBase);
    await page.evaluate(index => window.__webcodecs.sockets[index].emitText({
      type: "error", code: "intercom_transport_not_ready",
    }), hostBase);
    await page.evaluate(() => window.__previewState.resolve(9, "reconnecting"));
    assert.equal(await toggle.isDisabled(), true);
    assert.equal(await page.evaluate(() => window.__webcodecs.sockets.length), hostBase + 1);
    await page.evaluate(() => {
      window.__previewStatePoll();
      window.__previewState.resolve(10, "ready");
    });
    await toggle.click();
    await page.evaluate(() => window.__previewState.resolve(11, "ready"));
    await page.waitForFunction(index => window.__webcodecs.sockets[index + 1]?.sent.length === 1, hostBase);
    // A positive SDK property alone is not an activation event. The host
    // explicitly latches deactivation; a real activated event starts exactly
    // one fresh resume read, whose response controls the retained viewer.
    const liveResumeRead = await page.evaluate(async index => {
      const card = document.querySelector("#comelitCard");
      const viewer = card._intercomViewerElement;
      const socket = window.__webcodecs.sockets[index + 1];
      const fixture = window.__previewState;
      socket.emitText({type: "intercom_media_ready", viewer_activity: true});
      window.Telegram.WebApp.isActive = false;
      fixture.events.deactivated();
      const blocked = viewer._presentationBlocked;
      const before = fixture.responses.length;
      window.Telegram.WebApp.isActive = true;
      await card._resumeEntrance(); // Missing activated event cannot admit media.
      if (fixture.responses.length !== before || !viewer._presentationBlocked)
        throw new Error("Resume admitted without SDK activated event");
      fixture.events.activated();
      return {before,blocked};
    }, hostBase);
    assert.equal(liveResumeRead.blocked, true);
    await page.waitForFunction(index => typeof window.__previewState.responses[index] === "function",liveResumeRead.before);
    await page.evaluate(index => {
      const fixture = window.__previewState;
      if (fixture.responses.length !== index + 1) throw new Error("Overlapping foreground reads");
      fixture.resolve(index,"ready",true);
    },liveResumeRead.before);
    await page.waitForFunction(() => !document.querySelector("#comelitCard")._entranceResuming);
    assert.equal(await page.evaluate(index => {
      const viewer=document.querySelector("#comelitCard")._intercomViewerElement;
      return !!viewer && !viewer._presentationBlocked && viewer.liveSocket===window.__webcodecs.sockets[index+1];
    },hostBase),true);
    const retiredRead = await page.evaluate(() => {
      const fixture = window.__previewState;
      const before=fixture.responses.length;
      window.Telegram.WebApp.isActive=false;
      fixture.events.deactivated();
      window.Telegram.WebApp.isActive=true;
      fixture.events.activated();
      return before;
    });
    await page.waitForFunction(index => typeof window.__previewState.responses[index] === "function",retiredRead);
    await page.evaluate(index => {
      const fixture=window.__previewState;
      if (fixture.responses.length !== index + 1) throw new Error("Overlapping foreground reads");
      fixture.resolve(index,"ready"); // Native owner is already gone.
    },retiredRead);
    await page.waitForFunction(() => !document.querySelector("#comelitCard")._entranceResuming);
    assert.equal(await page.evaluate(index => {
      const card=document.querySelector("#comelitCard");
      return !card._intercomViewerOpen && window.__webcodecs.sockets[index+1].readyState===WebSocket.CLOSED;
    },hostBase),true);
    assert.equal(await toggle.isDisabled(), false);
    assert.equal(await page.evaluate(() => window.__webcodecs.sockets.length), hostBase + 2);

    // Let both foreground and click reads stall until the host deadline.
    // A later poll can restore READY, without opening a socket on its own.
    for (const foreground of [true, false]) {
      const requestIndex = await page.evaluate(foreground => {
        const fixture = window.__previewState;
        const originalTimeout = window.setTimeout;
        fixture.expireRead = null;
        window.setTimeout = (callback, delay, ...args) => {
          if (delay === 8000) {
            fixture.expireRead = callback;
            window.setTimeout = originalTimeout;
          }
          return originalTimeout(callback, delay, ...args);
        };
        if (foreground) {
          window.Telegram.WebApp.isActive=false;
          fixture.events.deactivated();
          window.Telegram.WebApp.isActive=true;
          fixture.events.activated();
          return fixture.responses.length - 1;
        }
        return fixture.responses.length;
      }, foreground);
      if (!foreground) await toggle.click();
      assert.equal(await toggle.isDisabled(), true);
      await page.evaluate(index => {
        const fixture = window.__previewState;
        window.__previewStatePoll();
        if (fixture.responses.length !== index + 1) throw new Error("Overlapping state poll");
        fixture.expireRead();
      }, requestIndex);
      await page.waitForFunction(() => {
        const card = document.querySelector("#comelitCard");
        return !card._hass.comelitStateFresh && !card._entranceResuming && !card._entranceChecking;
      });
      assert.equal(await toggle.isDisabled(), true);
      await page.evaluate(index => {
        window.__previewStatePoll();
        window.__previewState.resolve(index + 1, "ready");
      }, requestIndex);
      await page.waitForFunction(() => document.querySelector("#comelitCard")._hass.comelitStateFresh);
      assert.equal(await toggle.isDisabled(), false);
      assert.equal(await page.evaluate(() => window.__webcodecs.sockets.length), hostBase + 2);
    }
    await toggle.click();
    await page.evaluate(() => {
      const fixture = window.__previewState;
      fixture.resolve(fixture.responses.length - 1, "ready");
    });
    await page.waitForFunction(index => window.__webcodecs.sockets[index]?.sent.length === 1,
      hostBase + 2);
    assert.equal(await page.evaluate(() => window.__webcodecs.sockets.length), hostBase + 3);
    console.log("P136_PREVIEW_READINESS_BROWSER=PASS");

    await page.addStyleTag({path: path.join(path.dirname(hostPath), "styles.css")});
    const hangup = page.getByRole("button", {name: "Положить трубку", exact: true});
    assert.equal(await hangup.getAttribute("title"), "Положить трубку");
    assert.equal(await hangup.locator("svg[aria-hidden=true]").count(), 1);
    assert.equal(await hangup.locator("path").evaluate(
      icon => getComputedStyle(icon).fill
    ), "rgb(220, 38, 38)");
    await hangup.click();
    assert.equal(await page.evaluate(() => Boolean(window.__telegramClosed)), false);
    await page.evaluate(index => {
      window.__webcodecs.sockets[index].emitText({type: "app_exit_result", released: false});
    }, hostBase + 2);
    const closeWindow = page.getByRole("button", {name: "Закрыть окно", exact: true});
    await closeWindow.waitFor();
    assert.equal(await page.evaluate(() => Boolean(window.__telegramClosed)), false);
    assert.match(await page.locator("#startupStatus").textContent(), /не подтверждено/);
    assert.equal(await closeWindow.locator("svg").count(), 1);
    await closeWindow.click();
    assert.deepEqual(await page.evaluate(index => ({
      closed: window.__telegramClosed,
      exitCommands: window.__webcodecs.sockets[index].sent
        .filter(raw => JSON.parse(raw).type === "app_exit").length,
    }), hostBase + 2), {closed: true, exitCommands: 1});

    {
    // External host's same-page Ring branch foregrounds the existing WebView.
    const panelPage = await browser.newPage({viewport: {width: 480, height: 431}});
    const panelBody = miniAppMarkup.match(/<body>([\s\S]*?)<\/body>/)[1];
    const visitUrl = "https://panel.fixture/api/comelit/miniapp?host=panel&manual=1&visit=" + Date.now();
    await panelPage.route(visitUrl, route => route.fulfill({status:200, contentType:"text/html", body:"<!doctype html>"}));
    await panelPage.goto(visitUrl);
    await panelPage.setContent(`<!doctype html><html data-host="panel">
      <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
      <body>${panelBody}</body></html>`);
    await panelPage.addStyleTag({path: path.join(path.dirname(hostPath), "styles.css")});
    const panelFixture = await page.locator("#comelitCard").evaluate(card => ({
      states: card._hass.states, entity_registry: card._entityRegistry,
    }));
    const installCompactFixture = fixture => {
      const telegramFixture = fixture.__host === "telegram";
      delete fixture.__host;
      const callId = "sensor.comelit_call_state";
      fixture.states[callId] = {state: "idle", attributes: {media_attached: false}};
      const entrance = fixture.states["camera.comelit_entrance"];
      entrance.state = "idle";
      entrance.attributes.media_phase = "inactive";
      entrance.attributes.media_active = false;
      fixture.states["sensor.comelit_listener_status"] = {
        state: "ready", attributes: {preview_transport_ready: true},
      };
      // Six ordinary cameras from the exact same configured Mini App list.
      const ordinary = [
        ["camera.fixture_courtyard_1", "Courtyard fixture 1", "unavailable"],
        ["camera.fixture_courtyard_2", "Courtyard fixture 2", "idle"],
        ["camera.fixture_lobby", "Lobby fixture", "idle"],
        ["camera.fixture_parking_1", "Parking fixture 1", "idle"],
        ["camera.fixture_parking_2", "Parking fixture 2", "idle"],
        ["camera.fixture_parking_c", "Parking fixture C", "idle"],
      ];
      fixture.surveillance_entities = ordinary.map(row => row[0]);
      for (const [entityId, name, state] of ordinary) {
        fixture.states[entityId] = {state, attributes: {friendly_name: name}};
        if (!fixture.entity_registry.some(entry => entry.entity_id === entityId))
          fixture.entity_registry.push({entity_id:entityId,platform:"generic",unique_id:"fixture-surveillance-"+entityId});
      }
      fixture.states["camera.not_allowlisted"] = {state:"idle",attributes:{friendly_name:"not allowlisted"}};
      for (const [suffix, uniqueId] of [
        ["entrance", "comelit_main_entrance_open_door"], ["gate", "comelit_main_gate_open_door"],
      ]) {
        const entityId = "button.fixture_" + suffix;
        fixture.states[entityId] = {state: "unknown", attributes: {standard_press_allowed: true}};
        fixture.entity_registry = fixture.entity_registry.filter(entry => entry.unique_id !== uniqueId);
        fixture.entity_registry.push({entity_id: entityId, platform: "comelit", unique_id: uniqueId});
      }
      window.__panel = {
        requests: [], sockets: [], doorNonces: [], homeIntents: [], fixture, callId,
        failSession: true, failMute: true,
      };
      // Regression sentinel: the public integration must not request a
      // native application launch, even when a host return races a call.
      window.addEventListener("comelit-panel-home-request", event => {
        window.__panel.homeIntents.push(event.detail?.url);
        event.preventDefault();
      });
      if (telegramFixture) {
        const events = {};
        window.Telegram = {WebApp: {initData: "fixture-init", isActive: true, ready() {}, expand() {}, close() {
          window.__panel.telegramClosed = true;
        }, onEvent(name, callback) { events[name] = callback; }}};
        window.__panel.telegramEvents = events;
      }
      window.fetch = async (url, options) => {
        window.__panel.requests.push([url.split("/miniapp/")[1], options?.body ?? null]);
        const ok = data => ({ok: true, json: async () => data});
        const forbidden = {ok: false, status: 403, json: async () => ({})};
        if (telegramFixture && url.endsWith("/miniapp/session")) return ok({});
        if (telegramFixture && url.includes("/miniapp/panel/")) throw new Error("Panel endpoint forbidden");
        if (url.endsWith("/panel/session")) {
          if (window.__panel.failSession) {
            window.__panel.failSession = false;
            throw new Error("Initial panel session unavailable");
          }
          if (JSON.parse(options.body).code === "12345678") {
            window.__panel.revoked = false;
            fixture.action_nonce = "repaired-nonce";
          }
          if (window.__panel.revoked) return forbidden;
          return ok({});
        }
        if (url.endsWith("/panel/home")) {
          if (window.__panel.raceHome) {
            window.__panel.fixture.states[callId] = {state: "ringing", attributes: window.__panel.raceHome};
            window.__panel.raceHome = null;
            return {ok: false, status: 409, json: async () => ({})};
          }
          return ok({accepted: true});
        }
        if (url.endsWith("/panel/mute")) {
          if (window.__panel.failMute) {
            window.__panel.failMute = false;
            throw new Error("Mute request unavailable");
          }
          return ok({accepted: true});
        }
        if (url.endsWith("/door/entrance")) {
          window.__panel.doorNonces.push(options.headers["X-Comelit-Action-Nonce"]);
          if (window.__panel.delayDoor) await new Promise(resolve => {
            window.__panel.resolveDoor = resolve;
          });
          return ok({action_nonce: "fixture-next-nonce"});
        }
        if (url.endsWith("/bootstrap")) return ok(structuredClone(fixture));
        if (url.endsWith("/state")) {
          return window.__panel.revoked ? forbidden : ok({states: structuredClone(fixture.states)});
        }
        throw new Error("Unexpected panel fetch " + url);
      };
      window.WebSocket = class {
        static CONNECTING = 0;
        static OPEN = 1;
        static CLOSING = 2;
        static CLOSED = 3;
        constructor() {
          window.__panel.requests.push(["WebSocket", null]);
          window.__panel.sockets.push(this);
          this.readyState = WebSocket.CONNECTING;
          this.sent = [];
          this.bufferedAmount = 0;
          queueMicrotask(() => {
            this.readyState = WebSocket.OPEN;
            this.onopen?.();
          });
        }
        send(data) {
          if (typeof data === "string") this.sent.push(JSON.parse(data));
          else {
            this.binary ||= [];
            this.binary.push({at: performance.now(), frame: Uint8Array.from(data)});
            this.bufferedAmount += data.byteLength;
            setTimeout(() => { this.bufferedAmount = 0; }, 1);
          }
        }
        close() { this.readyState = WebSocket.CLOSED; }
        emit(payload) { this.onmessage?.({data: JSON.stringify(payload)}); }
        emitBinary(data) { this.onmessage?.({data}); }
      };
      window.AudioContext = class {
        constructor(options) { window.__panel.contexts = (window.__panel.contexts || 0) + 1;
          this.destination = {}; this.sampleRate = options?.sampleRate || 44100; this.currentTime = 0; }
        async resume() { this.state = "running"; (window.__panel.gestures ||= []).push(["resume", navigator.userActivation.isActive]); }
        async close() { this.state = "closed"; }
        createMediaStreamSource() { return {connect() {}, disconnect() {}}; }
        createScriptProcessor() { return {connect() {}, disconnect() {}}; }
        createBuffer(channels, size, rate) { return {duration: size / rate, getChannelData: () => new Float32Array(size)}; }
        createBufferSource() {
          const context = this;
          return {connect() {}, disconnect() {}, start(at) {
            this.timer = setTimeout(() => this.onended?.(), Math.max(0, (at + this.buffer.duration - context.currentTime) * 1000));
          }, stop() { clearTimeout(this.timer); }};
        }
      };
      window.VideoDecoder = class {};
      window.EncodedVideoChunk = class {};
      Object.defineProperty(navigator, "mediaDevices", {value: {
        getUserMedia(options) {
          (window.__panel.captureOptions ||= []).push(options);
          window.__panel.requests.push(["getUserMedia", null]);
          (window.__panel.gestures ||= []).push(["getUserMedia", navigator.userActivation.isActive]);
          return new Promise((resolve, reject) => {
            window.__panel.rejectMic = reject;
            window.__panel.resolveMic = () => {
              const track = {enabled: true, readyState: "live", muted: false, stopped: false,
                stop() { this.stopped = true; this.readyState = "ended"; }, addEventListener() {},
                getSettings() { return {...options.audio, sampleRate: 44100, channelCount: 1}; }};
              (window.__panel.tracks ||= []).push(track);
              resolve({getTracks: () => [track], getAudioTracks: () => [track]});
            };
          });
        },
      }});
    };
    await panelPage.evaluate(installCompactFixture, {...panelFixture, action_nonce: "fixture-nonce"});
    await panelPage.addScriptTag({path: viewerPath});
    await panelPage.addScriptTag({path: cardPath});
    await panelPage.addScriptTag({path: hostPath});
    const panelCard = panelPage.locator("#comelitCard");
    const panelExit = panelPage.locator("#panelExit");
    const panelMute = panelPage.locator("#panelMute");
    await panelPage.locator("#fatalError").waitFor();
    assert.match(await panelPage.locator("#fatalError").textContent(), /Initial panel session unavailable/);
    await panelPage.evaluate(() => {
      document.dispatchEvent(new Event("visibilitychange"));
      window.dispatchEvent(new Event("focus"));
    });
    await panelPage.locator("#startupStatus.ready").waitFor({state: "attached"});
    await panelCard.locator("[data-wall-home]").waitFor();
    assert.match(await panelCard.locator("[data-call-state]").textContent(), /Нет активного вызова/);
    assert.equal(await panelExit.isHidden(), true);
    assert.equal(await panelCard.locator("[data-wall-preview]").count(), 0);
    await panelPage.waitForFunction(() => window.__panel.sockets[0]?.sent.length === 1);
    assert.equal(await panelCard.locator("[data-mic]").isDisabled(), true);
    assert.equal(await panelCard.locator("[data-listen]").isDisabled(), true);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[0].sent.some(x => ["audio", "answer", "hangup"].includes(x.type))), false);
    assert.equal(await panelPage.evaluate(() => window.__panel.requests.filter(([ep]) => ep === "getUserMedia").length), 0);
    await panelPage.evaluate(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      window.dispatchEvent(new Event("focus"));
      await document.querySelector("#comelitCard")._hass.refreshComelitState();
    });
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.length), 1);
    for (const [width, height] of panelViewports) {
      await panelPage.setViewportSize({width, height});
      await checkLayout(panelPage, `idle ${width}×${height}`, true);
    }
    await panelCard.locator("[data-wall-home]").click();
    await panelPage.evaluate(() => {
      Object.defineProperty(document, "hidden", {configurable: true, value: true});
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await panelCard.waitFor({state: "detached"});
    await panelPage.waitForFunction(() => document.getElementById("startupStatus").textContent.includes("Запрос возврата отправлен"));
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.homeIntents), []);
    assert.match(await panelPage.locator("#startupStatus").textContent(), /Запрос возврата отправлен/);
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.requests.filter(
      ([endpoint]) => ["panel/session", "bootstrap", "panel/home"].includes(endpoint))), [
      ["panel/session", "{}"], ["panel/session", "{}"], ["bootstrap", null], ["panel/home", "{}"],
    ]);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[0].readyState), 3);
    await panelPage.evaluate(() => {
      // Preserve the established Ring scenario slot numbering, after proving
      // the initial idle preview was closed and had no physical actions.
      window.__panel.sockets = [];
    });

    // Restore the retained page to the foreground, simulating host resume.
    await panelPage.bringToFront();
    await panelPage.evaluate(() => {
      delete document.hidden;
      document.dispatchEvent(new Event("visibilitychange"));
      // The host can deliver both signals for the same foreground.
      window.dispatchEvent(new Event("focus"));
    });
    await panelCard.waitFor();
    await panelPage.evaluate(async () => {
      await document.querySelector("#comelitCard")._hass.refreshComelitState();
    });
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.length), 0,
      "late auto foreground of retained manual URL must not start preview");
    await panelPage.evaluate(async () => {
      const {fixture, callId} = window.__panel;
      fixture.states[callId] = {state: "ringing",
        attributes: {event_id: "ring-after-host-return", panel: "entrance", media_attached: true}};
      await document.querySelector("#comelitCard")._hass.refreshComelitState();
    });
    const wallMute = panelCard.locator("[data-wall-mute]");
    const answer = panelCard.locator("[data-answer]");
    const hangup = panelCard.locator("[data-hangup]");
    const listen = panelCard.locator("[data-listen]");
    const mic = panelCard.locator("[data-mic]");
    await wallMute.waitFor();
    assert.match(await panelCard.locator("[data-call-state]").textContent(), /Входящий вызов/);
    assert.equal(await panelCard.locator("[data-intercom-camera-toggle]").count(), 0);
    assert.equal(await panelCard.locator("[data-door-action]").count(), 2);
    assert.equal(await listen.isHidden(), true);
    assert.equal(await mic.isHidden(), true);
    assert.equal(await answer.isDisabled(), true);
    assert.equal(await hangup.isDisabled(), true);
    assert.equal(await panelPage.locator("#panelExit").isHidden(), true);
    assert.equal(await panelMute.isHidden(), true);
    await panelPage.waitForFunction(() => window.__panel.sockets[0]?.sent.length === 1);
    assert.equal(await panelPage.evaluate(() => window.__panel.contexts || 0), 0);
    assert.equal(await panelPage.evaluate(() => window.__panel.requests.filter(([ep]) => ep === "getUserMedia").length), 0);
    await panelPage.evaluate(() => {
      window.dispatchEvent(new Event("focus"));
      document.dispatchEvent(new Event("visibilitychange"));
    });
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.length), 1,
      "automatic attached view is opened once for the current ring");
    assert.equal(await panelPage.evaluate(() => window.__panel.homeIntents.length), 0);
    for (const [width, height] of panelViewports) {
      await panelPage.setViewportSize({width, height});
      await checkLayout(panelPage, `automatic ringing connecting ${width}×${height}`, true);
    }
    await wallMute.click();
    await panelPage.waitForFunction(() => window.__panel.failMute === false && !document.getElementById("panelMute").disabled);
    assert.match(await panelCard.locator("[data-wall-status]").textContent(), /не подтверждена/);
    await wallMute.click();
    await panelPage.getByRole("button", {name: "Запрос принят"}).waitFor();
    assert.equal(await wallMute.isDisabled(), true);
    const setPanelCall = (state, attributes) => panelPage.evaluate(async ({state, attributes}) => {
      const {fixture, callId} = window.__panel;
      fixture.states[callId] = {state, attributes};
      await document.querySelector("#comelitCard")._hass.refreshComelitState();
    }, {state, attributes});
    const openPanelViewer = async (slot, surveillance = false) => {
      await panelPage.waitForFunction(slot => window.__panel.sockets[slot]?.sent.length === 1, slot);
      await panelPage.evaluate(surveillance => {
        const card = document.querySelector("#comelitCard");
        const viewer = surveillance ? card._viewerElement : card._intercomViewerElement;
        const height = viewer.wallPanel ? 480 : 360;
        const frame = Object.assign(document.createElement("canvas"), {
          width: 640, height, displayWidth: 640, displayHeight: height, close() {},
        });
        const context = frame.getContext("2d");
        context.fillStyle = "#345267"; context.fillRect(0,0,640,height);
        viewer._drawFrame(frame);
        window.__panel.viewer = viewer;
      }, surveillance);
    };
    await openPanelViewer(0);
    await panelPage.evaluate(() => {
      const socket = window.__panel.sockets[0];
      socket.emit({type: "intercom_media_ready", hangup: true, audio: 1, talk: true, call_phase: "ringing"});
    });
    assert.equal(await answer.isEnabled(), true);
    assert.equal(await hangup.isEnabled(), true);
    assert.equal(await listen.isHidden(), true);
    assert.equal(await mic.isHidden(), true);
    for (const [width, height] of panelViewports) {
      await panelPage.setViewportSize({width, height});
      await checkLayout(panelPage, `ring video ${width}×${height}`, true);
    }
    // New ring must close old socket and wait for attached media, never start idle preview.
    const attachedCall = {event_id: "next-ring", panel: "entrance", media_attached: true};
    await setPanelCall("ringing", {...attachedCall, media_attached: false});
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.length), 1);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[0].readyState), 3);
    assert.equal(await wallMute.isDisabled(), false);
    await setPanelCall("ringing", attachedCall);
    await openPanelViewer(1);
    await panelPage.evaluate(() => {
      window.__panel.sockets[1].emit({type: "intercom_media_ready", hangup: true, audio: 1, talk: true, call_phase: "ringing"});
    });
    await panelCard.locator('[data-door-action="entrance"]').click();
    await panelCard.locator("[data-door-action-message]").waitFor();
    assert.match(await panelCard.locator("[data-door-action-message]").textContent(), /Физическое открытие не подтверждается/);
    assert.equal(await panelPage.evaluate(() => window.__panel.requests.filter(([ep]) => ep === "door/entrance").length), 1);
    await answer.click();
    assert.equal(await panelPage.evaluate(() => window.__panel.requests.filter(([ep]) => ep === "getUserMedia").length), 1);
    await panelPage.evaluate(() => window.__panel.resolveMic());
    await panelPage.waitForFunction(() => window.__panel.tracks?.length === 1 && !window.__panel.tracks[0].enabled);
    assert.equal(await panelPage.evaluate(() => Boolean(window.__panel.viewer._audioStream || window.__panel.viewer._micProcessor)), false);
    const audioCommands = () => panelPage.evaluate(() => window.__panel.sockets[1].sent.filter(x => x.type === "audio").map(x => x.action));
    assert.deepEqual(await audioCommands(), []);
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.gestures), [["resume", true], ["getUserMedia", true]]);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[1].sent.filter(x => x.type === "answer").length), 1);
    // Phase first, then answer receipt: no audio until both prove this local answer.
    await setPanelCall("in_call", attachedCall);
    await panelPage.evaluate(() => window.__panel.sockets[1].emit({type: "audio", v: 1, tx: true, binding: 4, call_phase: "in_call"}));
    assert.deepEqual(await audioCommands(), []);
    await panelPage.evaluate(() => window.__panel.sockets[1].emit({type: "answer_result", accepted: true}));
    await panelPage.waitForFunction(() => window.__panel.sockets[1].sent.some(x => x.action === "listen"));
    await panelPage.waitForFunction(() => window.__panel.sockets[1].sent.some(x => x.action === "claim"));
    assert.deepEqual(await audioCommands(), ["listen", "claim"]);
    assert.match(await listen.textContent(), /Звук …/);
    assert.equal(await mic.isEnabled(), true);
    assert.equal(await mic.getAttribute("aria-pressed"), "true");
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[1].sent.find(x => x.action === "claim").binding), 4);
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.gestures), [["resume", true], ["getUserMedia", true]]);
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.captureOptions),
      [{audio: {echoCancellation: false, noiseSuppression: false, autoGainControl: false}}]);
    await panelPage.evaluate(() => {
      window.__panel.sockets[1].emit({type: "audio", v: 1, tx: true, binding: 4, mic: "ready", rx: "ready", subscribed: true, call_phase: "in_call"});
      window.__panel.audio = window.__panel.viewer._audioContext;
    });
    assert.equal(await answer.isHidden(), true);
    assert.equal(await mic.isEnabled(), true);
    assert.equal(await mic.getAttribute("aria-pressed"), "true");
    assert.equal(await listen.getAttribute("aria-pressed"), "true");
    assert.equal(await wallMute.isHidden(), true);
    for (const [width, height] of [...panelViewports, ...otherViewports]) {
      await panelPage.setViewportSize({width, height});
      await checkLayout(panelPage, `wall answered ${width}×${height}`, panelViewports.some(([pw, ph]) => pw === width && ph === height));
    }
    await setPanelCall("in_call", attachedCall);
    assert.equal(await panelPage.evaluate(() => {
      const {viewer, sockets, audio} = window.__panel;
      return viewer === document.querySelector("#comelitCard")._intercomViewerElement && sockets.length === 2 &&
        viewer.liveSocket === sockets[1] && viewer._audioListening && viewer._audioContext === audio && audio?.state === "running";
    }), true);
    // Actual panel viewer integration: after confirmed Answer + backend claim,
    // one long Android-like audio callback must drain all complete frames.
    await panelPage.evaluate(() => {
      const {viewer, audio} = window.__panel;
      audio.currentTime = 1536 / 16000;
      viewer._micProcessor.onaudioprocess({playbackTime: audio.currentTime, inputBuffer: {
        getChannelData: () => new Float32Array(1536).fill(0.25),
      }});
    });
    await panelPage.waitForFunction(() => window.__panel.sockets[1].binary?.length === 1);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[1].binary.every(row =>
      row.frame.length === 5 + 4 * 322 && row.frame[0] === 0xa2 && new DataView(row.frame.buffer).getUint32(1) === 4)), true);
    assert.equal(await panelPage.evaluate(() => window.__panel.viewer._audioContext.sampleRate), 16000);
    assert.equal(await panelPage.evaluate(() => window.__panel.viewer._stats.panelAudioContext), "16000,16000,0");
    assert.equal(await panelPage.evaluate(() => window.__panel.viewer._stats.panelMicSettings), "0,0,0,44100,1");
    assert.equal(await hangup.textContent().then(x => x.trim()), "Отбой");
    // Independent toggles. Muting the microphone must not stop RX.
    await mic.click();
    assert.equal(await mic.getAttribute("aria-pressed"), "false");
    assert.equal(await listen.getAttribute("aria-pressed"), "true");
    await mic.click();
    await panelPage.evaluate(() => window.__panel.sockets[1].emit({type: "audio", v: 1, tx: true, binding: 4, mic: "ready", call_phase: "in_call"}));
    assert.equal(await mic.getAttribute("aria-pressed"), "true");
    await listen.click();
    assert.equal(await listen.getAttribute("aria-pressed"), "false");
    assert.equal(await mic.getAttribute("aria-pressed"), "true");
    await listen.click();
    await panelPage.waitForFunction(() => window.__panel.viewer._audioListenSocket);
    await panelPage.setViewportSize({width: 480, height: 432});
    await panelPage.evaluate(() => {
      window.dispatchEvent(new Event("pagehide")); window.dispatchEvent(new Event("pageshow"));
    });
    await panelPage.waitForFunction(() => !window.__panel.viewer._presentationBlocked);
    assert.equal(await panelPage.evaluate(() => {
      const {viewer, sockets, tracks} = window.__panel;
      return viewer === document.querySelector("#comelitCard")._intercomViewerElement && sockets.length === 2 && viewer.liveSocket === sockets[1] && tracks[0].stopped && !viewer._audioStream && !viewer._audioListening;
    }), true, "resume revalidates video but never automatically restarts audio");
    await checkLayout(panelPage, "wall resumed 480×432", true);
    await setPanelCall("error", {...attachedCall, last_error: "answer_unconfirmed"});
    await panelPage.evaluate(() => window.__panel.sockets[1].emit({type: "audio", v: 1, call_phase: "error"}));
    assert.match(await panelCard.locator("[data-wall-status]").textContent(), /не подтверждён/);
    for (const [width, height] of panelViewports) {
      await panelPage.setViewportSize({width, height});
      await checkLayout(panelPage, `wall call error ${width}×${height}`, true);
    }
    // Answer denied: the explicitly requested permission may resolve late,
    // but no audio/claim even if another viewer answers.
    const deniedCall = {...attachedCall, event_id: "denied-ring"};
    await setPanelCall("ringing", deniedCall);
    await openPanelViewer(2);
    await panelPage.evaluate(() => {window.__panel.resolveMic = null; window.__panel.sockets[2].emit({type: "intercom_media_ready", hangup: true, audio: 1, talk: true, call_phase: "ringing"});});
    await answer.click();
    await panelPage.evaluate(() => window.__panel.sockets[2].emit({type: "answer_result", accepted: false}));
    await panelPage.evaluate(() => window.__panel.resolveMic());
    await panelPage.waitForFunction(() => window.__panel.tracks.at(-1)?.stopped);
    await setPanelCall("in_call", deniedCall);
    await panelPage.evaluate(() => window.__panel.sockets[2].emit({type: "audio", v: 1, tx: true, binding: 5, call_phase: "in_call"}));
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.sockets[2].sent.filter(x => x.type === "audio")), []);
    // Already answered on another device: show video without any audio or Answer.
    const external = {...attachedCall, event_id: "external-call"};
    await setPanelCall("in_call", external);
    // Remove the previous Ring's exact viewer when authoritative identity changes.
    const retryVideo = panelCard.locator("[data-wall-retry]");
    await openPanelViewer(3);
    await panelPage.evaluate(() => window.__panel.sockets[3].emit({type: "intercom_media_ready", hangup: true, audio: 1, talk: true, audio_tx: true, binding: 6, call_phase: "in_call"}));
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.sockets[3].sent.filter(x => ["answer","hangup","audio"].includes(x.type))), []);
    // ACK first and TX binding late: listen first, then claim the exact
    // newly admitted binding without a second gesture.
    const cancelCall = {...attachedCall, event_id: "cancel-ring"};
    await setPanelCall("ringing", cancelCall);
    await openPanelViewer(4);
    await panelPage.evaluate(() => {window.__panel.resolveMic = null; window.__panel.sockets[4].emit({type: "intercom_media_ready", hangup: true, audio: 1, talk: true, call_phase: "ringing"});});
    await answer.click();
    await panelPage.evaluate(() => window.__panel.sockets[4].emit({type: "answer_result", accepted: true}));
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.sockets[4].sent.filter(x => x.type === "audio")), []);
    await setPanelCall("in_call", cancelCall);
    await panelPage.evaluate(() => window.__panel.sockets[4].emit({type: "audio", v: 1, tx: false, call_phase: "in_call"}));
    await panelPage.waitForFunction(() => window.__panel.sockets[4].sent.some(x => x.action === "listen"));
    assert.equal(await mic.isEnabled(), true);
    await panelPage.evaluate(() => window.__panel.resolveMic());
    await panelPage.waitForFunction(() => !window.__panel.tracks.at(-1).enabled);
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.sockets[4].sent.filter(x => x.type === "audio").map(x => x.action)), ["listen"]);
    await panelPage.evaluate(() => window.__panel.sockets[4].emit({type: "audio", v: 1, tx: true, binding: 7, call_phase: "in_call", rx: "ready", subscribed: true}));
    await panelPage.waitForFunction(() => window.__panel.sockets[4].sent.some(x => x.action === "claim" && x.binding === 7));
    assert.equal(await mic.isEnabled(), true);
    assert.match(await listen.textContent(), /Звук вкл/);
    // Explicit mic permission denial must not stop already-confirmed playback.
    const permCall = {...attachedCall, event_id: "permission-ring"};
    await setPanelCall("ringing", permCall);
    await openPanelViewer(5);
    await panelPage.evaluate(() => {window.__panel.rejectMic = null; window.__panel.sockets[5].emit({type: "intercom_media_ready", hangup: true, audio: 1, talk: true, call_phase: "ringing"});});
    await answer.click();
    assert.equal(await panelPage.evaluate(() => typeof window.__panel.rejectMic), "function");
    await panelPage.evaluate(() => window.__panel.sockets[5].emit({type: "answer_result", accepted: true}));
    await setPanelCall("in_call", permCall);
    await panelPage.evaluate(() => window.__panel.sockets[5].emit({type: "audio", v: 1, tx: true, binding: 8, call_phase: "in_call", rx: "ready", subscribed: true}));
    await panelPage.waitForFunction(() => window.__panel.sockets[5].sent.some(x => x.action === "listen"));
    await panelPage.evaluate(() => window.__panel.rejectMic(new Error("denied")));
    await panelPage.waitForFunction(() => window.__panel.viewer._micState === "off");
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.sockets[5].sent.filter(x => x.type === "audio" && x.action === "claim")), []);
    assert.equal(await mic.getAttribute("aria-pressed"), "false");
    assert.equal(await listen.getAttribute("aria-pressed"), "true");
    assert.match(await panelCard.locator("[data-wall-status]").textContent(), /Микрофон недоступен/);
    // Cancel staged speaker and an explicitly requested mic before late ACK;
    // late permission and ACK must not close or activate a new manual stream.
    const reenableCall = {...attachedCall, event_id: "reenable-ring"};
    await setPanelCall("ringing", reenableCall);
    await openPanelViewer(6);
    await panelPage.evaluate(() => {window.__panel.resolveMic = null; window.__panel.sockets[6].emit({type: "intercom_media_ready", hangup: true, audio: 1, talk: true, call_phase: "ringing"});});
    await answer.click();
    await panelPage.evaluate(() => {window.__panel.oldMicResolve = window.__panel.resolveMic;});
    await setPanelCall("in_call", reenableCall);
    await panelPage.evaluate(() => window.__panel.sockets[6].emit({type: "audio", v: 1, tx: true, binding: 9, call_phase: "in_call"}));
    await listen.click();
    assert.equal(await panelPage.evaluate(() => window.__panel.viewer._panelAnswerAudio?.rxDone), true);
    await mic.click(); // cancel the staged, not-yet-resolved permission
    assert.equal(await panelPage.evaluate(() => window.__panel.viewer._panelAnswerAudio), null);
    await mic.click(); // a new manual request
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.captureOptions.at(-1)),
      {audio: {echoCancellation: false, noiseSuppression: false, autoGainControl: false}});

    await panelPage.evaluate(() => {
      window.__panel.manualContext = window.__panel.viewer._audioContext;
      window.__panel.sockets[6].emit({type: "answer_result", accepted: true});
      window.__panel.oldMicResolve();
      window.__panel.resolveMic();
    });
    await panelPage.waitForFunction(() => window.__panel.sockets[6].sent.some(x => x.action === "claim"));
    assert.deepEqual(await panelPage.evaluate(() => ({
      oldStopped: window.__panel.tracks.at(-2).stopped, manualLive: !window.__panel.tracks.at(-1).stopped,
      sameContext: window.__panel.viewer._audioContext === window.__panel.manualContext && window.__panel.manualContext.state === "running",
      claims: window.__panel.sockets[6].sent.filter(x => x.type === "audio" && x.action === "claim").length,
      listen: window.__panel.sockets[6].sent.filter(x => x.type === "audio" && x.action === "listen").length
    })), {oldStopped: true, manualLive: true, sameContext: true, claims: 1, listen: 0});
    // New Ring + decline sends only the one scoped hangup, not audio/answer.
    await setPanelCall("ringing", {...attachedCall, event_id: "decline-ring"});
    await openPanelViewer(7);
    await panelPage.evaluate(() => window.__panel.sockets[7].emit({type: "intercom_media_ready", hangup: true, audio: 1, talk: true, call_phase: "ringing"}));
    await hangup.click();
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.sockets[7].sent.filter(x => ["answer","hangup","audio"].includes(x.type))), [{type:"hangup"}]);
    await panelPage.evaluate(() => window.__panel.sockets[7].emit({type: "hangup_result", released: true}));
    const panelCamera = panelCard.locator("[data-wall-preview]");
    await setPanelCall("idle", {media_attached: false});
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.length), 8,
      "Ring terminal must not open an idle preview in the same visit");
    // Explicit navigation back from the other cameras is another user
    // request for entrance video, without a dedicated launch button.
    await panelCard.locator("[data-wall-cameras]").click();
    await openPanelViewer(8, true);
    assert.equal(await panelCard.locator(".wall-camera-grid [data-camera]").count(), 6);
    assert.equal(await panelCard.locator('[data-camera="camera.fixture_courtyard_1"]').isDisabled(), true);
    assert.equal(await panelCard.locator('[data-camera="camera.fixture_courtyard_2"]').getAttribute("aria-pressed"), "true");
    assert.equal(await panelCard.locator('[data-camera="camera.not_allowlisted"]').count(), 0);
    assert.equal(await panelPage.evaluate(() => window.__panel.viewer.panelSurveillance && !window.__panel.viewer.wallPanel), true);
    const promptsBeforeCams = await panelPage.evaluate(() => window.__panel.requests.filter(([ep])=>ep==="getUserMedia").length);
    await panelCard.locator('[data-camera="camera.fixture_parking_2"]').click();
    await openPanelViewer(9, true);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[8].readyState), 3);
    assert.equal(await panelCard.locator('[data-camera="camera.fixture_parking_2"]').getAttribute("aria-pressed"), "true");
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.slice(8).some(s=>s.sent.some(x=>["audio","answer","hangup"].includes(x.type)))), false);
    assert.equal(await panelPage.evaluate(() => window.__panel.requests.filter(([ep])=>ep==="getUserMedia").length), promptsBeforeCams);
    await panelCard.locator('[data-wall-intercom]').click();
    await openPanelViewer(10);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[9].readyState), 3);
    await panelPage.evaluate(() => window.__panel.sockets.splice(8, 2));
    assert.equal(await panelCamera.count(), 0);
    assert.equal(await answer.isHidden(), true);
    assert.equal(await hangup.isHidden(), true);
    assert.equal(await panelPage.evaluate(() => window.__panel.viewer.wallPanel && !window.__panel.viewer.eventId), true);
    await panelPage.evaluate(() => window.__panel.sockets[8].emit({type: "intercom_media_ready", audio: 1, talk: true, audio_tx: true, binding: 12}));
    assert.equal(await listen.isEnabled(), true);
    assert.equal(await mic.isEnabled(), true);
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.sockets[8].sent.filter(x => x.type === "audio")), []);
    await mic.click();
    await panelPage.evaluate(() => window.__panel.resolveMic());
    await panelPage.waitForFunction(() => window.__panel.sockets[8].sent.some(x => x.action === "claim"));
    await panelPage.evaluate(() => {
      const {viewer, sockets} = window.__panel;
      sockets[8].emit({type: "audio", v: 1, tx: true, binding: 12, mic: "ready", rx: "off"});
      const ctx = viewer._audioContext;
      ctx.currentTime = 1536 / 16000;
      viewer._micProcessor.onaudioprocess({playbackTime: ctx.currentTime, inputBuffer: {getChannelData: () => new Float32Array(1536).fill(0.25)}});
    });
    await panelPage.waitForFunction(() => window.__panel.sockets[8].binary?.length === 1);
    await listen.click();
    await panelPage.waitForFunction(() => window.__panel.sockets[8].sent.some(x => x.action === "listen"));
    await panelPage.evaluate(() => {
      const {viewer, sockets} = window.__panel;
      const socket = sockets[8];
      socket.emit({type: "audio", v: 1, tx: true, binding: 12, mic: "ready", rx: "ready", subscribed: true});
      viewer._audioContext.currentTime = 1;
      for (let i=0;i<5;i++) {const p = new Uint8Array(321); p[0] = 0xa1; socket.emitBinary(p.buffer);}
    });
    await panelPage.waitForFunction(() => window.__panel.viewer._stats.audioPlaybackCompleted === 5);
    assert.equal(await panelPage.evaluate(() => window.__panel.viewer._stats.panelRxDropped), 0);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[8].sent.some(x => ["answer","hangup"].includes(x.type))), false);
    for (const [width, height] of panelViewports) {
      await panelPage.setViewportSize({width, height});
      await checkLayout(panelPage, `preview ${width}×${height}`, true);
    }
    await panelPage.evaluate(async () => {
      window.__panel.fixture.states["camera.comelit_entrance"].state = "unavailable";
      await document.querySelector("#comelitCard")._hass.refreshComelitState();
    });
    assert.equal(await panelCamera.count(), 0);
    assert.match(await panelCard.locator("#intercom-viewer").textContent(), /Камера недоступна/);
    assert.equal(await panelCard.locator("[data-canvas]").count(), 0);
    for (const [width, height] of panelViewports) {
      await panelPage.setViewportSize({width, height});
      await checkLayout(panelPage, `unavailable media ${width}×${height}`, true);
    }

    assert.deepEqual(await panelPage.evaluate(() => window.__panel.sockets.map(s => s.readyState)), [3, 3, 3, 3, 3, 3, 3, 3, 3],
      "Both previous intercom mock sockets must be closed before surveillance");
    await panelCard.locator('[data-wall-cameras]').click();
    await openPanelViewer(9, true);
    for (const [width, height] of [...panelViewports,...otherViewports]) {
      await panelPage.setViewportSize({width, height});
      await checkLayout(panelPage, `surveillance ${width}×${height}`, panelViewports.some(([pw,ph])=>pw===width&&ph===height));
    }
    await panelPage.setViewportSize({width:480,height:480});
    // A real blur/hidden closes the stream. Focus/poll cannot reopen it.
    await panelPage.evaluate(() => {
      Object.defineProperty(document,"hidden",{configurable:true,value:true});
      document.dispatchEvent(new Event("visibilitychange"));
    });
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[9].readyState), 3);
    await panelPage.evaluate(async () => {
      delete document.hidden;document.dispatchEvent(new Event("visibilitychange"));window.dispatchEvent(new Event("focus"));
      await document.querySelector("#comelitCard")._hass.refreshComelitState();
    });
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.length), 10,
      "hidden/resume may not automatically restart a surveillance stream");
    await panelCard.locator('[data-camera="camera.fixture_parking_2"]').click();
    await openPanelViewer(10,true);
    // Fallback uses the same legacy helper, but a delayed helper cannot
    // attach once the viewer is closed or a different camera is selected.
    await panelPage.evaluate(() => {
      window.__panel.realHelpers=window.loadCardHelpers;
      window.loadCardHelpers=()=>new Promise(resolve=>{window.__panel.resolveHelpers=resolve});
      window.__panel.sockets[10].emit({type:"error",code:"source_not_h264_rtsp"});
    });
    await panelPage.waitForFunction(()=>window.__panel.resolveHelpers);
    await panelCard.locator('[data-camera="camera.fixture_lobby"]').click();
    await openPanelViewer(11,true);
    await panelPage.evaluate(()=>{
      window.__panel.resolveHelpers({createCardElement:()=>{throw new Error("stale fallback must not be constructed")}});
      window.loadCardHelpers=window.__panel.realHelpers;
    });
    assert.equal(await panelPage.evaluate(()=>document.querySelector("#comelitCard")._viewerElement===window.__panel.viewer),true);
    await panelCard.locator('[data-wall-intercom]').click();
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[11].readyState), 3);
    await panelPage.evaluate(()=>window.__panel.sockets.splice(10,2));
    // Real preview-to-Ring handoff while permission is pending: none of the
    // preview socket, permission promise, or audio authority may carry over.
    await panelPage.evaluate(async () => {
      const {fixture} = window.__panel;
      fixture.states["camera.comelit_entrance"].state = "idle";
      await document.querySelector("#comelitCard")._hass.refreshComelitState();
    });
    await openPanelViewer(10);
    await panelPage.evaluate(() => {
      window.__panel.resolveMic = null;
      window.__panel.sockets[10].emit({type: "intercom_media_ready", audio: 1, talk: true, audio_tx: true, binding: 13});
    });
    await mic.click();
    await panelPage.waitForFunction(() => window.__panel.resolveMic);
    await panelPage.evaluate(() => {window.__panel.previewMicResolve = window.__panel.resolveMic;});
    await setPanelCall("ringing", {...attachedCall, event_id: "preview-to-ring"});
    await openPanelViewer(11);
    await panelPage.evaluate(() => window.__panel.previewMicResolve());
    await panelPage.waitForFunction(() => window.__panel.tracks.at(-1)?.stopped);
    assert.deepEqual(await panelPage.evaluate(() => ({oldClosed: window.__panel.sockets[10].readyState === 3,
      oldClaim: window.__panel.sockets[10].sent.some(x => x.action === "claim"),
      newAudio: window.__panel.sockets[11].sent.filter(x => x.type === "audio").length,
      newAnswer: window.__panel.sockets[11].sent.some(x => x.type === "answer")})),
      {oldClosed: true, oldClaim: false, newAudio: 0, newAnswer: false});
    await setPanelCall("idle", {media_attached: false});
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[11].readyState), 3);

    // A Door response accepted before revocation must not overwrite the next pairing's nonce.
    const panelDoor = panelCard.locator('[data-door-action="entrance"]');
    await panelPage.evaluate(() => { window.__panel.delayDoor = true; });
    await panelDoor.click();
    await panelPage.waitForFunction(() => window.__panel.resolveDoor);
    await panelPage.evaluate(async () => {
      window.__panel.revoked = true;
      window.__panel.fixture.states["camera.comelit_entrance"].state = "unavailable";
      await document.querySelector("#comelitCard")._hass.refreshComelitState();
    });
    const pairing = panelPage.locator("#panelPair");
    await pairing.locator("input").fill("12345678");
    await pairing.locator("button").click();
    await panelCard.waitFor();
    await panelPage.evaluate(() => {
      window.__panel.delayDoor = false;
      window.__panel.resolveDoor();
    });
    await panelDoor.click();
    assert.deepEqual(await panelPage.evaluate(() => window.__panel.doorNonces),
      ["fixture-nonce", "fixture-next-nonce", "repaired-nonce"]);

    // Ring beginning between idle Home click and the backend admission must
    // restore the visible viewer without relying on host focus/visibility.
    await panelPage.evaluate(call => {
      window.__panel.fixture.states["camera.comelit_entrance"].state = "idle";
      window.__panel.raceHome = call;
    }, {...attachedCall, event_id: "home-race"});
    await panelCard.locator("[data-wall-home]").click();
    await panelCard.waitFor();
    await openPanelViewer(12);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets[12].sent.some(x => ["answer", "audio"].includes(x.type))), false);
    assert.equal(await panelPage.evaluate(() => window.__panel.homeIntents.length), 0);
    await setPanelCall("idle", {media_attached: false});

    // A fresh, same-event bootstrap race reopens only the media socket. No
    // answer, hangup, microphone, playback, or door operation is replayed.
    const rejoinCall = {...attachedCall, event_id: "rejoin-ring"};
    await setPanelCall("ringing", rejoinCall);
    await openPanelViewer(13);
    const micRequestsBeforeRetry = await panelPage.evaluate(() =>
      window.__panel.requests.filter(([ep]) => ep === "getUserMedia").length);
    await panelPage.evaluate(() => window.__panel.sockets[13].emit({
      type: "error", code: "attached_webcodecs_bootstrap_not_ready",
    }));
    await setPanelCall("ringing", {...rejoinCall, media_attached: false});
    await panelPage.waitForTimeout(1100);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.length), 14,
      "retry must not start an idle preview before owner admission");
    await setPanelCall("ringing", rejoinCall);
    await panelPage.waitForFunction(() => window.__panel.sockets[14]?.sent.length === 1);
    await panelPage.evaluate(() => window.__panel.sockets[14].emit({
      type: "intercom_media_ready", hangup: true, audio: 1, talk: true, call_phase: "ringing",
    }));
    await answer.waitFor();
    assert.equal(await answer.isEnabled(), true, "control ready independent of decoded video");
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.slice(13).some(s =>
      s.sent.some(x => ["answer", "audio", "hangup", "app_exit"].includes(x.type)))), false);
    assert.equal(await panelPage.evaluate(() =>
      window.__panel.requests.filter(([ep]) => ep === "getUserMedia").length), micRequestsBeforeRetry);
    await answer.click();
    await panelPage.evaluate(() => window.__panel.sockets[14].emit({
      type: "error", code: "attached_webcodecs_decoder_init_failed",
    }));
    await panelPage.waitForTimeout(1150);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.length), 15,
      "no rejoin after an uncertain explicit answer");

    const cancelledRejoinCall = {...attachedCall, event_id: "cancelled-rejoin"};
    await setPanelCall("ringing", cancelledRejoinCall);
    await openPanelViewer(15);
    await panelPage.evaluate(() => window.__panel.sockets[15].emit({
      type: "error", code: "attached_webcodecs_transport_closed",
    }));
    await setPanelCall("idle", {media_attached: false});
    await panelPage.waitForTimeout(1150);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.length), 16,
      "terminal call must cancel a pending retry");

    const oldRejoin = {...attachedCall, event_id: "old-rejoin"};
    const newRejoin = {...attachedCall, event_id: "new-rejoin"};
    await setPanelCall("ringing", oldRejoin);
    await openPanelViewer(16);
    await panelPage.evaluate(() => window.__panel.sockets[16].emit({
      type: "error", code: "attached_webcodecs_bootstrap_not_ready",
    }));
    await setPanelCall("ringing", newRejoin);
    await openPanelViewer(17);
    await panelPage.waitForTimeout(1150);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.length), 18,
      "new Ring replaces a scheduled retry; stale timer cannot reconnect old Ring");
    assert.equal(await panelPage.evaluate(() => window.__panel.viewer.eventId), "new-rejoin");
    await setPanelCall("idle", {media_attached: false});

    // A native preview-to-Ring cleanup may outlive another user's quick
    // Answer. The still-passive viewer rejoins the same active call, without
    // replaying Answer, microphone, or hangup.
    const transitionCall = {...attachedCall, event_id: "preview-transition-ring"};
    await setPanelCall("ringing", transitionCall);
    await openPanelViewer(18);
    await panelPage.evaluate(() => window.__panel.sockets[18].emit({
      type: "error", code: "attached_webcodecs_bootstrap_not_ready",
    }));
    await setPanelCall("in_call", transitionCall);
    await panelPage.waitForFunction(() => window.__panel.sockets[19]?.sent.length === 1);
    assert.equal(await panelPage.evaluate(() => window.__panel.sockets.slice(18)
      .some(s => s.sent.some(x => ["answer", "audio", "hangup", "app_exit"].includes(x.type)))), false);
    await setPanelCall("idle", {media_attached: false});

    // Measure the shared HA Card at its real container width on a short, wide viewport.
    await panelPage.setViewportSize({width: 1024, height: 480});
    await panelPage.evaluate(() => {
      const {fixture} = window.__panel;
      const card = document.createElement("comelit-card");
      document.body.replaceChildren(card);
      card.style.width = "320px";
      card.setConfig({});
      card.hass = {states: fixture.states, callWS: async message =>
        message.type === "config/entity_registry/list" ? fixture.entity_registry : []};
    });
    await panelPage.locator("comelit-card [data-listener-state]").waitFor();
    const narrowLayout = await panelPage.locator("comelit-card").evaluate(card => {
      const root = card.shadowRoot;
      const banner = root.querySelector(".call-banner").getBoundingClientRect();
      const camera = root.querySelector(".viewer-toolbar").getBoundingClientRect();
      return {width: card.getBoundingClientRect().width, stacked: banner.bottom <= camera.top};
    });
    assert.deepEqual(narrowLayout, {width: 320, stacked: true});
    await checkLayout(panelPage, "320px HA Card at 1024×480");

    // Default, authenticated Telegram Mini App: same compact UI, independent
    // of panel credentials and raw device transport. No media is real.
    const phone = await browser.newPage({viewport: {width: 390, height: 844}});
    const phoneUrl = "https://telegram.fixture/api/comelit/miniapp";
    await phone.route(phoneUrl, route => route.fulfill({status:200, contentType:"text/html", body:"<!doctype html>"}));
    await phone.goto(phoneUrl);
    await phone.bringToFront();
    await phone.setContent(`<!doctype html><html data-host="telegram">
      <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
      <body>${panelBody}</body></html>`);
    await phone.addStyleTag({path: path.join(path.dirname(hostPath), "styles.css")});
    await phone.evaluate(installCompactFixture, {...panelFixture, action_nonce:"fixture-nonce", __host:"telegram"});
    await phone.evaluate(() => {
      Object.defineProperty(document, "hidden", {configurable:true, value:true});
      document.hasFocus = () => false;
      Telegram.WebApp.isActive = false;
    });
    await phone.addScriptTag({path: viewerPath});
    await phone.addScriptTag({path: cardPath});
    await phone.addScriptTag({path: hostPath});
    const phoneCard = phone.locator("#comelitCard");
    await phone.locator("#startupStatus.ready").waitFor({state:"attached"});
    assert.equal(await phone.evaluate(() => window.__panel.sockets.length), 0);
    await phone.evaluate(() => {
      delete document.hidden;
      // Native activation may arrive after visibility and never give the
      // document DOM focus. Simulate Android Telegram precisely.
      document.dispatchEvent(new Event("visibilitychange"));
      Telegram.WebApp.isActive = true;
      window.__panel.telegramEvents.activated();
    });
    await phone.waitForFunction(() => window.__panel.sockets[0]?.sent.length === 1);
    assert.deepEqual(await phone.evaluate(() => ({
      auth: window.__panel.requests.filter(([ep]) => ep.endsWith("session")),
      mic: window.__panel.captureOptions || [], speaker: window.__panel.contexts || 0,
    })), {auth:[["session", '{"init_data":"fixture-init"}']], mic:[], speaker:0});
    await phone.setViewportSize({width:844,height:390});
    await phone.evaluate(() => window.dispatchEvent(new Event("blur")));
    assert.equal(await phone.evaluate(() => window.__panel.sockets[0].readyState),1,
      "native-active DOM blur/orientation may not tear down the preview");
    await phone.setViewportSize({width:390,height:844});
    await phone.evaluate(() => {
      Telegram.WebApp.isActive = false;
      window.__panel.telegramEvents.deactivated();
      Telegram.WebApp.isActive = true;
      window.__panel.telegramEvents.activated();
    });
    await phone.waitForFunction(() => window.__panel.sockets[0].readyState === 3);
    await phone.evaluate(() => document.getElementById("comelitCard")._hass.refreshComelitState());
    assert.equal(await phone.evaluate(() => window.__panel.sockets.length), 1, "resume cannot rearm initial preview");
    // A manual retry must not admit an idle preview if real deactivation
    // races the authoritative state read, even though DOM focus is irrelevant.
    await phone.evaluate(() => {
      const fetch = window.fetch;
      let held = false;
      window.fetch = async (url,options) => {
        if (!held && url.endsWith("/state") && document.getElementById("comelitCard")._entranceChecking) {
          held = true;
          const response = await fetch(url,options);
          return new Promise(resolve => {window.__panel.resolvePreviewState = () => resolve(response);});
        }
        return fetch(url,options);
      };
    });
    await phoneCard.locator("[data-wall-retry]").click();
    await phone.waitForFunction(() => window.__panel.resolvePreviewState);
    await phone.evaluate(() => {
      Telegram.WebApp.isActive = false;
      window.__panel.telegramEvents.deactivated();
      window.__panel.resolvePreviewState();
    });
    await phone.evaluate(() => new Promise(resolve => setTimeout(resolve,0)));
    assert.equal(await phone.evaluate(() => window.__panel.sockets.length),1);
    await phone.evaluate(() => {
      Telegram.WebApp.isActive = true;
      window.__panel.telegramEvents.activated();
    });
    await phone.evaluate(() => document.getElementById("comelitCard")._hass.refreshComelitState());
    await phoneCard.locator("[data-wall-retry]").click();
    await phone.waitForFunction(() => window.__panel.sockets[1]?.sent.length === 1);
    await phone.evaluate(async () => {
      const {fixture, callId} = window.__panel;
      fixture.states[callId] = {state:"ringing", attributes:{event_id:"phone-ring",panel:"entrance",media_attached:true}};
      await document.getElementById("comelitCard")._hass.refreshComelitState();
    });
    await phone.waitForFunction(() => window.__panel.sockets[2]?.sent.length === 1);
    await phone.evaluate(() => {
      const viewer = document.getElementById("comelitCard")._intercomViewerElement;
      window.__panel.viewer = viewer;
      window.__panel.sockets[2].emit({type:"intercom_media_ready",av_independent:true,hangup:true,audio:1,talk:true,call_phase:"ringing"});
    });
    assert.equal(await phoneCard.locator("[data-answer]").isEnabled(), true, "Answer admitted before any image");
    assert.equal(await phone.evaluate(() => window.__panel.viewer._stats.frames), 0);
    assert.equal(await phoneCard.locator("[data-wall-mute]").isHidden(), true);
    assert.equal(await phoneCard.locator("[data-mic]").isHidden(), true);
    for (const [width, height] of [[390,844],[480,480],[844,390]]) {
      await phone.setViewportSize({width,height});
      await checkLayout(phone, `compact Telegram ${width}×${height}`, true);
      assert.deepEqual(await phoneCard.evaluate(card => {
        const left = card.shadowRoot.querySelector(".wall-left").getBoundingClientRect();
        const controls = card.shadowRoot.querySelector(".wall-side").getBoundingClientRect();
        const viewer = card._intercomViewerElement;
        return {bottom:controls.top >= left.bottom, right:controls.left >= left.right,
          sameViewer:viewer === window.__panel.viewer, sameSocket:viewer.liveSocket === window.__panel.sockets[2],
          panelProfile:viewer.wallPanel, socketCount:window.__panel.sockets.length};
      }), {bottom:height>width,right:width>=height,sameViewer:true,sameSocket:true,panelProfile:false,socketCount:3});
    }
    await phone.evaluate(() => {
      window.VideoDecoder = class {
        static async isConfigSupported() { return {supported:false}; }
      };
      window.__panel.sockets[2].emit({type:"hello",protocol:2,codec:"avc1.42E01E",attached_webcodecs:true});
    });
    await phoneCard.locator("[data-wall-retry]").waitFor();
    assert.equal(await phoneCard.locator("[data-answer]").isEnabled(), true, "codec failure must not revoke Answer");
    assert.equal(await phone.evaluate(() => window.__panel.sockets[2].sent.filter(x=>x.type==="video_pause").length), 1);
    await phoneCard.locator("[data-answer]").click();
    await phone.waitForFunction(() => window.__panel.resolveMic);
    await phone.evaluate(() => window.__panel.resolveMic());
    await phone.waitForFunction(() => window.__panel.tracks?.length === 1 && !window.__panel.tracks[0].enabled);
    assert.deepEqual(await phone.evaluate(() => window.__panel.captureOptions), [{audio:{echoCancellation:true}}]);
    assert.deepEqual(await phone.evaluate(() => window.__panel.sockets[2].sent.filter(x=>x.type==="audio")), []);
    await phone.evaluate(async () => {
      const {fixture,callId,sockets} = window.__panel;
      fixture.states[callId].state="in_call";
      await document.getElementById("comelitCard")._hass.refreshComelitState();
      sockets[2].emit({type:"audio",v:1,tx:true,binding:4,call_phase:"in_call"});
      sockets[2].emit({type:"answer_result",accepted:true});
    });
    await phone.waitForFunction(() => window.__panel.sockets[2].sent.some(x=>x.action==="claim"));
    await phone.evaluate(() => {
      window.__panel.sockets[2].emit({type:"audio",v:1,tx:true,binding:4,mic:"ready",rx:"ready",subscribed:true,call_phase:"in_call"});
    });
    await phone.waitForFunction(() => window.__panel.tracks[0].enabled);
    assert.equal(await phoneCard.locator("[data-listen]").getAttribute("aria-pressed"), "true");
    assert.equal(await phone.evaluate(() => window.__panel.viewer._audioContext.sampleRate), 44100);
    await phone.evaluate(() => {
      const {viewer} = window.__panel;
      viewer._micProcessor.onaudioprocess({playbackTime:0, inputBuffer:{
        getChannelData:()=>new Float32Array(2048).fill(0.25),
      }});
    });
    await phone.waitForFunction(() => window.__panel.sockets[2].binary?.length);
    assert.equal(await phone.evaluate(() => window.__panel.sockets[2].binary.every(row =>
      row.frame[0] === 0xa1 && row.frame.length === 321)), true);
    await phone.evaluate(() => {
      const {viewer} = window.__panel;
      window.__panel.savedProcessor = viewer._micProcessor;
      window.VideoDecoder = class {
        static async isConfigSupported() { return {supported:true}; }
        constructor(callbacks) { this.callbacks=callbacks; this.state="configured"; this.decodeQueueSize=0; }
        configure() {}
        decode() {
          const frame=Object.assign(document.createElement("canvas"),{width:640,height:360,displayWidth:640,displayHeight:360,close(){}});
          this.callbacks.output(frame);
        }
        close() { this.state="closed"; }
      };
      window.EncodedVideoChunk = class { constructor(init) { Object.assign(this,init); } };
    });
    // The viewer remains mounted underneath the retry affordance. Verify
    // real hit testing (not just visibility/enabled) in every compact shape.
    for (const [width,height] of [[390,844],[480,480],[844,390]]) {
      await phone.setViewportSize({width,height});
      assert.equal(await phoneCard.evaluate(card => {
        const retry = card.shadowRoot.querySelector("[data-wall-retry]");
        const bounds = retry.getBoundingClientRect();
        const target = card.shadowRoot.elementFromPoint(bounds.left + bounds.width/2,
          bounds.top + bounds.height/2);
        return !!card._intercomViewerElement?.isConnected && !!target && retry.contains(target);
      }), true, `retry must receive actual tap above live viewer at ${width}×${height}`);
    }
    await phoneCard.locator("[data-wall-retry]").click();
    await phone.evaluate(() => {
      const packet = new ArrayBuffer(42);
      const view = new DataView(packet);
      view.setUint8(0,2); view.setUint8(1,1|4); view.setUint32(4,1); view.setUint32(32,6);
      new Uint8Array(packet,36).set([0,0,0,1,0x65,0x88]);
      const {viewer,sockets} = window.__panel;
      sockets[2].emitBinary(packet);
      sockets[2].emit({type:"video_retry_ready",generation:0});
      sockets[2].emit({type:"video_unavailable",generation:0,code:"source_unavailable"});
      if (viewer._decoder || viewer._pendingBinary.length || !viewer._videoRetryPending)
        throw new Error("stale recovery data was accepted");
      sockets[2].emit({type:"video_retry_ready",generation:1});
    });
    await phone.waitForFunction(() => window.__panel.viewer._decoder);
    await phone.evaluate(() => {
      const packet = new ArrayBuffer(42);
      const view = new DataView(packet);
      view.setUint8(0,2); view.setUint8(1,2|4); view.setUint32(4,1); view.setUint32(32,6);
      new Uint8Array(packet,36).set([0,0,0,1,0x41,0x88]);
      window.__panel.sockets[2].emitBinary(packet);
      view.setUint8(1,1|4);
      view.setUint32(4,2);
      new Uint8Array(packet,36).set([0,0,0,1,0x65,0x88]);
      window.__panel.sockets[2].emitBinary(packet);
    });
    await phone.waitForFunction(() => window.__panel.viewer._stats.frames === 1);
    assert.deepEqual(await phone.evaluate(() => ({
      sameMic:window.__panel.viewer._micProcessor===window.__panel.savedProcessor,
      sameSocket:window.__panel.viewer.liveSocket===window.__panel.sockets[2],
      micReady:window.__panel.tracks[0].enabled,
      retries:window.__panel.sockets[2].sent.filter(x=>x.type==="video_retry").length,
      answers:window.__panel.sockets[2].sent.filter(x=>x.type==="answer").length,
      sockets:window.__panel.sockets.length,
    })), {sameMic:true,sameSocket:true,micReady:true,retries:1,answers:1,sockets:3});
    await phone.evaluate(() => window.__panel.sockets[2].emit({type:"video_unavailable",generation:1,code:"source_unavailable"}));
    await phoneCard.locator("[data-wall-retry]").waitFor();
    assert.equal(await phoneCard.locator("[data-mic]").getAttribute("aria-pressed"),"true");
    await phoneCard.locator("[data-mic]").click();
    assert.equal(await phoneCard.locator("[data-listen]").getAttribute("aria-pressed"), "true");
    await phone.evaluate(() => {
      Telegram.WebApp.isActive = false;
      document.getElementById("comelitCard").shadowRoot.querySelector("[data-hangup]").click();
      document.getElementById("comelitCard")._hass.comelitCompactClose();
      Telegram.WebApp.isActive = true;
    });
    assert.equal(await phone.evaluate(() => window.__panel.sockets[2].sent.some(x=>["hangup","app_exit"].includes(x.type))), false);
    await phoneCard.locator("[data-hangup]").click();
    await phone.waitForFunction(() => window.__panel.sockets[2].sent.some(x=>x.type==="hangup"));
    assert.deepEqual(await phone.evaluate(() => ({
      closed:!!window.__panel.telegramClosed,
      exits:window.__panel.sockets[2].sent.filter(x=>x.type==="hangup").length,
      panelAccess:window.__panel.requests.filter(([ep])=>ep.startsWith("panel/")).length,
    })), {closed:false,exits:1,panelAccess:0});
    await phone.evaluate(() => window.__panel.sockets[2].emit({type:"hangup_result",released:true}));
    await phone.waitForFunction(() => window.__panel.telegramClosed);
    await phone.close();

    // A visible new Telegram document with no DOM focus reproduces the
    // Android report. Old SDKs without isActive instead expose a manual
    // affordance; an initial Ring must retire even an unpublished epoch.
    for (const mode of ["native-active","legacy-sdk","initial-ring","pre-bootstrap-resume","post-bootstrap-resume"]) {
      const launchPage = await browser.newPage({viewport:{width:390,height:844}});
      await launchPage.route(phoneUrl, route => route.fulfill({status:200,contentType:"text/html",body:"<!doctype html>"}));
      await launchPage.goto(phoneUrl);
      await launchPage.bringToFront();
      await launchPage.setContent(`<!doctype html><html data-host="telegram"><body>${panelBody}</body></html>`);
      await launchPage.addStyleTag({path:path.join(path.dirname(hostPath),"styles.css")});
      await launchPage.evaluate(installCompactFixture,{...panelFixture,action_nonce:"fixture-nonce",__host:"telegram"});
      await launchPage.evaluate(mode => {
        document.hasFocus=()=>false;
        if (mode==="legacy-sdk") delete Telegram.WebApp.isActive;
        if (mode.endsWith("bootstrap-resume")) {
          const fetch=window.fetch;
          window.fetch=async (url,options)=>{
            const response=await fetch(url,options);
            if (!url.endsWith("/bootstrap")) return response;
            return new Promise(resolve=>{window.__panel.resolveBootstrap=()=>resolve(response);});
          };
        }
        if (mode==="initial-ring") {
          Telegram.WebApp.isActive=false;
          const {fixture,callId} = window.__panel;
          fixture.states[callId]={state:"ringing",attributes:{event_id:"initial-ring",panel:"entrance",media_attached:true}};
        }
      },mode);
      await launchPage.addScriptTag({path:viewerPath});
      await launchPage.addScriptTag({path:cardPath});
      await launchPage.addScriptTag({path:hostPath});
      if (mode.endsWith("bootstrap-resume")) {
        await launchPage.waitForFunction(() => window.__panel.resolveBootstrap);
        await launchPage.evaluate(mode => {
          // Known active foreground is lost while the authenticated launch
          // snapshot is pending; neither order of resume/bootstrap can rearm.
          Telegram.WebApp.isActive=false;
          window.__panel.telegramEvents.deactivated();
          Object.defineProperty(document,"hidden",{configurable:true,value:true});
          document.dispatchEvent(new Event("visibilitychange"));
          if (mode==="pre-bootstrap-resume") {
            delete document.hidden;
            Telegram.WebApp.isActive=true;
            document.dispatchEvent(new Event("visibilitychange"));
            window.__panel.telegramEvents.activated();
          }
          window.__panel.resolveBootstrap();
        },mode);
      }
      await launchPage.locator("#startupStatus.ready").waitFor({state:"attached"});
      if (mode==="post-bootstrap-resume") {
        await launchPage.evaluate(() => {
          delete document.hidden;
          Telegram.WebApp.isActive=true;
          document.dispatchEvent(new Event("visibilitychange"));
          window.__panel.telegramEvents.activated();
        });
        await launchPage.evaluate(() => document.getElementById("comelitCard")._hass.refreshComelitState());
      }
      const launchCard=launchPage.locator("#comelitCard");
      if (mode==="native-active") {
        await launchPage.waitForFunction(() => window.__panel.sockets[0]?.sent.length===1);
      } else {
        assert.equal(await launchPage.evaluate(() => window.__panel.sockets.length),0);
        if (mode==="initial-ring") {
          await launchPage.evaluate(async () => {
            const {fixture,callId} = window.__panel;
            fixture.states[callId]={state:"idle",attributes:{media_attached:false}};
            await document.getElementById("comelitCard")._hass.refreshComelitState();
            Telegram.WebApp.isActive=true;
            window.__panel.telegramEvents.activated();
          });
          await launchPage.evaluate(() => document.getElementById("comelitCard")._hass.refreshComelitState());
          assert.equal(await launchPage.evaluate(() => window.__panel.sockets.length),0,"initial Ring consumed the unpublished epoch");
        }
        await launchCard.locator("[data-wall-retry]").waitFor();
        assert.match(await launchCard.locator("#intercom-viewer").textContent(),/Нажмите/);
        await launchCard.locator("[data-wall-retry]").click();
        await launchPage.waitForFunction(() => window.__panel.sockets[0]?.sent.length===1);
      }
      assert.equal(await launchPage.evaluate(() => window.__panel.captureOptions?.length||0),0);
      await launchCard.locator("[data-wall-cameras]").click();
      await launchPage.waitForFunction(() => window.__panel.sockets[1]?.sent.length===1);
      await launchCard.locator("[data-wall-intercom]").click();
      await launchPage.waitForFunction(() => window.__panel.sockets[2]?.sent.length===1);
      assert.equal(await launchPage.evaluate(() => window.__panel.sockets[0].readyState===3 && window.__panel.sockets[1].readyState===3),true);
      assert.equal(await launchPage.evaluate(() => window.__panel.captureOptions?.length||0),0);
      await launchPage.close();
    }
    console.log("TELEGRAM_NATIVE_FOREGROUND=PASS");

    // SDK close can fail without emitting deactivated. Both active
    // WebCodecs and pending legacy fallback must be stopped synchronously.
    for (const pendingLegacy of [false, true]) {
      const camPage = await browser.newPage({viewport:{width:390,height:844}});
      await camPage.route(phoneUrl, route => route.fulfill({status:200,contentType:"text/html",body:"<!doctype html>"}));
      await camPage.goto(phoneUrl);
      await camPage.bringToFront();
      await camPage.setContent(`<!doctype html><html data-host="telegram"><body>${panelBody}</body></html>`);
      await camPage.addStyleTag({path:path.join(path.dirname(hostPath),"styles.css")});
      await camPage.evaluate(installCompactFixture, {...panelFixture, action_nonce:"fixture-nonce", __host:"telegram"});
      await camPage.addScriptTag({path:viewerPath});
      await camPage.addScriptTag({path:cardPath});
      await camPage.addScriptTag({path:hostPath});
      await camPage.waitForFunction(() => window.__panel.sockets[0]?.sent.length === 1);
      const camCard = camPage.locator("#comelitCard");
      await camCard.locator("[data-wall-cameras]").click();
      await camPage.waitForFunction(() => window.__panel.sockets[1]?.sent.length === 1);
      await camPage.evaluate(() => {
        Telegram.WebApp.close = () => {
          window.__panel.closeAttempted = true;
          throw new Error("SDK close unavailable");
        };
      });
      if (pendingLegacy) {
        await camPage.evaluate(() => {
          window.loadCardHelpers = () => new Promise(resolve => {window.__panel.resolveHelpers = resolve;});
          window.__panel.sockets[1].emit({type:"error",code:"source_not_h264_rtsp"});
        });
        await camPage.waitForFunction(() => window.__panel.resolveHelpers);
      }
      await camCard.locator("[data-wall-home]").click();
      await camPage.waitForFunction(() => window.__panel.closeAttempted);
      const closed = await camPage.evaluate(() => ({
        socket:window.__panel.sockets[1].readyState,
        viewer:!!document.getElementById("comelitCard")._viewerElement,
        mount:document.getElementById("comelitCard").shadowRoot.querySelector("#viewer").children.length,
      }));
      assert.deepEqual(closed,{socket:3,viewer:false,mount:0});
      if (pendingLegacy) {
        await camPage.evaluate(async () => {
          window.__panel.resolveHelpers({createCardElement() {window.__panel.legacyMounted = true;}});
          for (let i=0;i<5;i++) await Promise.resolve();
        });
        assert.equal(await camPage.evaluate(() => !!window.__panel.legacyMounted),false);
      }
      assert.equal(await camPage.locator("#exitMiniApp").isEnabled(),true);
      await camPage.close();
    }
    console.log("COMPACT_TELEGRAM=PASS");

    }
    console.log("webcodecs mock canary: PASS");
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
