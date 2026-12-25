const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

const hostPath = path.resolve(
  __dirname,
  "../../custom_components/comelit/frontend/miniapp/host.js",
);

async function newViewer(page, panel = false) {
  await page.setContent(
    '<div id="comelitCard"></div><div id="startupStatus"></div>' +
    '<div id="fatalError"></div>',
  );
  await page.addScriptTag({ path: hostPath });
  await page.evaluate(panel => {
    const Viewer = customElements.get("miniapp-picture-entity");
    Viewer.prototype._openMSE = function () {};
    Viewer.prototype._openWebRTC = function () {};
    const outer = document.createElement("div");
    outer.attachShadow({ mode: "open" });
    document.body.appendChild(outer);
    const viewer = new Viewer();
    viewer.setConfig({ entity: "camera.fixture_parking_c", show_name: !panel,
      ...(panel ? {comelit_wall_surveillance:true} : {}) });
    viewer.hass = {
      states: {
        "camera.fixture_parking_c": {
          attributes: { friendly_name: "Parking fixture C" },
        },
      },
    };
    outer.shadowRoot.appendChild(viewer);
    window.testViewer = viewer;
  }, panel);
}

async function main() {
  const browser = await chromium.launch({
    headless: true,
    executablePath: chromium.executablePath(),
    args: ["--disable-crash-reporter"],
  });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 780 } });
    await newViewer(page);

    const measurements = await page.evaluate(async () => {
      const root = window.testViewer.shadowRoot;
      const stage = root.querySelector(".miniapp-video-stage");
      const video = root.querySelector("video");
      const before = stage.getBoundingClientRect();
      const canvas = document.createElement("canvas");
      canvas.width = 240;
      canvas.height = 1000;
      const context = canvas.getContext("2d");
      context.fillStyle = "red";
      context.fillRect(0, 0, canvas.width, canvas.height);
      const stream = canvas.captureStream(25);
      video.srcObject = stream;
      await new Promise((resolve, reject) => {
        video.addEventListener("loadeddata", resolve, { once: true });
        video.play().catch(reject);
      });
      const after = stage.getBoundingClientRect();
      const videoRect = video.getBoundingClientRect();
      window.testViewer._playbackMode = "hls";
      window.testViewer._markFirstHlsFrame(window.testViewer._requestGeneration);
      const label = root.querySelector(".miniapp-video-label").textContent;
      stream.getTracks().forEach((track) => track.stop());
      return {
        beforeHeight: before.height,
        afterHeight: after.height,
        videoHeight: videoRect.height,
        videoWidth: videoRect.width,
        naturalHeight: video.videoHeight,
        label,
      };
    });
    assert.equal(measurements.naturalHeight, 1000);
    assert.ok(measurements.afterHeight <= 320, JSON.stringify(measurements));
    assert.equal(measurements.beforeHeight, measurements.afterHeight);
    assert.ok(measurements.videoHeight <= 320, JSON.stringify(measurements));
    assert.ok(measurements.videoWidth <= 390, JSON.stringify(measurements));
    assert.match(measurements.label, /HLS · первый кадр [\d.]+ с/);

    const panelFailurePage = await browser.newPage({viewport:{width:480,height:480}});
    const panelFailureLogs = [];
    panelFailurePage.on("console",message=>panelFailureLogs.push(message.text()));
    await panelFailurePage.clock.install();
    await newViewer(panelFailurePage,true);
    const panelFailure = panelFailurePage.locator(".panel-video-status");
    await panelFailure.waitFor();
    assert.match(await panelFailure.textContent(), /Подключаем резервный поток/);
    assert.deepEqual(await panelFailurePage.evaluate(()=>({
      controls:window.testViewer._video.controls,muted:window.testViewer._video.muted,
    })),{controls:false,muted:true});
    await panelFailurePage.evaluate(()=>{
      window.testViewer._setTransportLabel("HLS · нажмите Play");
      window.testViewer._video.play = async ()=>{window.panelPlay=true};
    });
    await panelFailurePage.getByRole("button",{name:"Воспроизвести"}).click();
    assert.equal(await panelFailurePage.evaluate(()=>window.panelPlay),true);
    const generation = await panelFailurePage.evaluate(()=>window.testViewer._requestGeneration);
    await panelFailurePage.clock.runFor(40001);
    assert.match(await panelFailurePage.locator(".miniapp-video-error").textContent(),/Камера недоступна/);
    assert.equal(await panelFailurePage.evaluate(()=>window.testViewer._requestGeneration),generation+1);
    assert.equal(await panelFailurePage.locator("video").count(),0);
    assert.ok(panelFailureLogs.some(line=>/^COMELIT_PANEL_SURVEILLANCE_FALLBACK=camera\.fixture_parking_c,(?:\d+|n\/a),0,0,unavailable$/.test(line)),
      "Fallback counters must be numeric or explicitly unavailable");
    await panelFailurePage.close();

    const panelPlayingPage = await browser.newPage();
    await panelPlayingPage.clock.install();
    await newViewer(panelPlayingPage,true);
    await panelPlayingPage.evaluate(()=>{
      const video=window.testViewer._video;
      Object.defineProperty(video,"videoWidth",{value:640});
      Object.defineProperty(video,"videoHeight",{value:360});
      Object.defineProperty(video,"readyState",{value:2});
      video.dispatchEvent(new Event("playing"));
    });
    assert.equal(await panelPlayingPage.locator(".panel-video-status").isHidden(),true);
    await panelPlayingPage.clock.runFor(40001);
    assert.equal(await panelPlayingPage.evaluate(()=>window.testViewer._failed),false,
      "Useful playback must cancel the startup deadline");
    assert.equal(await panelPlayingPage.locator("video").count(),1);
    await panelPlayingPage.close();

    const panelClosePage = await browser.newPage();
    await panelClosePage.clock.install();
    await newViewer(panelClosePage,true);
    await panelClosePage.evaluate(()=>window.testViewer.remove());
    await panelClosePage.clock.runFor(40001);
    assert.equal(await panelClosePage.evaluate(()=>window.testViewer._failed),false,
      "Navigation must cancel the panel startup timeout");
    await panelClosePage.close();

    async function verifyFallback(iceState, earliest, latest) {
      const fallbackPage = await browser.newPage();
      await fallbackPage.clock.install();
      await newViewer(fallbackPage);
      await fallbackPage.evaluate((state) => {
      const viewer = window.testViewer;
      const peer = {
        iceConnectionState: state,
        getStats: async () => new Map([["video", {
          type: "inbound-rtp",
          kind: "video",
          bytesReceived: 0,
          framesDecoded: 0,
        }]]),
      };
      viewer._peerConnection = peer;
      viewer._playbackMode = "webrtc";
      viewer._webrtcStartTime = performance.now();
      viewer._fallbackToHls = function () {
        window.fallbackAt = performance.now() - this._webrtcStartTime;
        this._webrtcFallbackStarted = true;
        clearInterval(this._webrtcStatsTimer);
      };
      viewer._watchWebRTCFirstFrame(
        peer, viewer._video, "camera.fixture_parking_c", viewer._requestGeneration,
      );
      }, iceState);
      await fallbackPage.clock.runFor(latest);
      const fallbackAt = await fallbackPage.evaluate(() => window.fallbackAt);
      assert.ok(
        fallbackAt >= earliest && fallbackAt <= latest,
        iceState + ": " + fallbackAt,
      );
      await fallbackPage.close();
    }
    await verifyFallback("checking", 5000, 6000);
    await verifyFallback("connected", 8000, 9000);

    const priorityPage = await browser.newPage();
    await priorityPage.setContent(
      '<div id="comelitCard"></div><div id="startupStatus"></div>' +
      '<div id="fatalError"></div>',
    );
    await priorityPage.evaluate(() => {
      window.__peerConnectionCount = 0;
      window.__mseSocketCount = 0;
      window.RTCPeerConnection = class {
        constructor() {
          window.__peerConnectionCount += 1;
        }
      };
      URL.createObjectURL = () => "blob:priority-mse";
      URL.revokeObjectURL = () => {};
      class FakeMediaSource {
        constructor() {
          this.listeners = {};
          setTimeout(() => this.listeners.sourceopen?.(), 0);
        }
        static isTypeSupported(mime) {
          return mime.includes("avc1");
        }
        addEventListener(name, callback) {
          this.listeners[name] = callback;
        }
        addSourceBuffer() {
          return {
            updating: false,
            addEventListener() {},
            removeEventListener() {},
            appendBuffer() {},
          };
        }
      }
      Object.defineProperty(window, "MediaSource", {
        value: FakeMediaSource,
        configurable: true,
      });
      Object.defineProperty(window, "ManagedMediaSource", {
        value: undefined,
        configurable: true,
      });
      class FakeWebSocket {
        constructor() {
          window.__mseSocketCount += 1;
          this.readyState = FakeWebSocket.OPEN;
          setTimeout(() => this.onopen?.(), 0);
        }
        send() {}
        close() {
          this.readyState = FakeWebSocket.CLOSED;
        }
      }
      FakeWebSocket.OPEN = 1;
      FakeWebSocket.CLOSING = 2;
      FakeWebSocket.CLOSED = 3;
      window.WebSocket = FakeWebSocket;
    });
    await priorityPage.addScriptTag({ path: hostPath });
    await priorityPage.evaluate(() => {
      const Viewer = customElements.get("miniapp-picture-entity");

      const ordinary = new Viewer();
      ordinary.setConfig({entity: "camera.fixture_parking_c", show_name: true});
      ordinary.hass = {
        states: {"camera.fixture_parking_c": {attributes: {friendly_name: "Parking fixture C"}}},
      };
      document.body.appendChild(ordinary);
    });
    await priorityPage.waitForFunction(() => window.__mseSocketCount === 1);
    const priority = await priorityPage.evaluate(() => ({
      sockets: window.__mseSocketCount,
      peers: window.__peerConnectionCount,
    }));
    assert.deepEqual(priority, {sockets: 1, peers: 0});
    await priorityPage.close();

    // A registry-identified Entrance entity cannot mount the backup player.
    const rejectedPage = await browser.newPage();
    await rejectedPage.setContent(
      '<div id="comelitCard"></div><div id="startupStatus"></div>' +
      '<div id="fatalError"></div>',
    );
    await rejectedPage.evaluate(() => {
      window.__attachedEvents = [];
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: {getUserMedia() { window.__attachedEvents.push("microphone"); }},
      });
      window.Telegram = {
        WebApp: { initData: "synthetic", ready() {}, expand() {} },
      };
      window.fetch = async (url, options) => {
        const path = String(url);
        if (path.includes("/miniapp/session")) {
          return { ok: true, status: 200, json: async () => ({}) };
        }
        if (path.includes("/miniapp/bootstrap")) {
          return {
            ok: true, status: 200,
            json: async () => {
              window.__bootstrapReady = true;
              return {
                entity_registry: [{
                  entity_id: "camera.comelit_entrance",
                  platform: "comelit",
                  unique_id: "comelit_entrance_camera",
                }],
              };
            },
          };
        }
        window.__attachedEvents.push(path);
        return { ok: false, status: 409 };
      };
    });
    await rejectedPage.addScriptTag({ path: hostPath });
    await rejectedPage.waitForFunction(() => window.__bootstrapReady === true);
    await rejectedPage.evaluate(() => {
      const Viewer = customElements.get("miniapp-picture-entity");
      for (const transport of ["_openHls", "_openMSE", "_openWebRTC"]) {
        Viewer.prototype[transport] = function () {
          window.__attachedEvents.push(transport);
        };
      }
      const viewer = new Viewer();
      viewer.setConfig({ entity: "camera.comelit_entrance" });
      viewer.hass = {
        states: {
          "camera.comelit_entrance": {
            attributes: { friendly_name: "Подъезд" },
          },
        },
      };
      document.body.appendChild(viewer);
      window.__rejectedAttachedViewer = viewer;
    });
    await rejectedPage.waitForFunction(() =>
      window.__rejectedAttachedViewer?._failed === true,
    );
    const rejected = await rejectedPage.evaluate(() => {
      const viewer = window.__rejectedAttachedViewer;
      return {
        events: window.__attachedEvents,
        video: Boolean(viewer.shadowRoot.querySelector("video")) || Boolean(viewer._video),
        audioControls: Boolean(viewer.shadowRoot.querySelector("[data-audio-controls]")),
        message: viewer.shadowRoot.querySelector(
          ".miniapp-video-error",
        )?.textContent,
      };
    });
    assert.deepEqual(rejected.events, []);
    assert.equal(rejected.video, false);
    assert.equal(rejected.audioControls, false);
    assert.match(rejected.message, /Видео подъезда доступно через WebCodecs/);
    await rejectedPage.close();

    console.log("viewer shadow layout and stalled-ICE fallback: PASS");
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
