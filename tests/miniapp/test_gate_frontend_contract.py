import json
from pathlib import Path
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[2]
CARD = ROOT / "custom_components/comelit/frontend/comelit-card.js"


def _card() -> str:
    return CARD.read_text(encoding="utf-8")


def test_gate_is_the_only_cross_panel_action_allowed_during_entrance_call():
    card = _card()

    assert "_panelLockedByCall(panel, call)" in card
    assert 'panel === "gate"' in card
    assert 'call.panel === "entrance"' in card
    assert "!gateDuringEntranceCall" in card

    # The one-way exception must drive every frontend lock surface: visual
    # panel state, door-action presentation, initial render, and panel click.
    assert "this._panelLockedByCall(panelId, call)" in card
    assert "const lockedByCall = this._panelLockedByCall(panel, call);" in card
    assert 'const entranceLocked = this._panelLockedByCall("entrance", call);' in card
    assert 'const gateLocked = this._panelLockedByCall("gate", call);' in card
    assert "if (this._panelLockedByCall(panel, call))" in card


def test_gate_cross_panel_exception_does_not_bypass_backend_door_safety():
    card = _card()

    # Gate remains disabled when the HA entity says ordinary presses are not
    # allowed or while an explicit press is already in flight. The frontend
    # only removes the obsolete call-panel lock; backend policy stays final.
    assert "state.attributes?.standard_press_allowed === true" in card
    assert "disabled: !pressAllowed || lockedByCall || inFlight" in card
    assert 'await this._hass.callService("button", "press", {' in card
    assert "No automatic retry is allowed here." in card


def test_reopen_waits_for_the_media_manager_to_confirm_the_release():
    card = _card()

    # Every toggle surface (initial template and in-place refresh) is gated by
    # the same predicate, and the label explains the wait instead of promising
    # an open.
    assert "cameraToggle.disabled = !camera.available || channelLabel !== null;" in card
    assert 'camera.available && intercomChannelLabel === null ? "" : "disabled"' in card
    assert "Освобождение канала…" in card
    assert '"Состояние канала неизвестно"' in card

    # Normal preview re-arming comes only from authoritative state updates,
    # never a fixed delay or blind retry. The one timer is scoped to a
    # positively identified compact Mini App Ring, not a normal preview reopen.
    before, wall_retry = card.split("  _scheduleWallRejoin(eventId) {", 1)
    retry, after = wall_retry.split("\n  }", 1)
    assert "setTimeout" not in before + after
    assert retry.count("setTimeout(") == 1


def test_compact_rejoin_timer_is_bounded_and_only_opens_an_admitted_current_ring():
    card = _card()
    viewer = (ROOT / "custom_components/comelit/frontend/miniapp/webcodecs.js").read_text(encoding="utf-8")
    guard = card.split("_wallRejoinCurrent(eventId) {", 1)[1].split("\n  }", 1)[0]
    for condition in (
        "this._wallLayout", "this.isConnected", "!document.hidden",
        "comelitStateFresh === true", "comelitHostActive?.() !== false",
        'this._activeTab === "intercom"', 'this._selectedIntercomPanel === "entrance"',
        '["ringing", "answering", "in_call"].includes(call.state)', 'call.panel === "entrance"',
        "call.eventId === eventId", "!this._entranceIntent", "!this._intercomViewerElement",
    ):
        assert condition in guard
    retry = card.split("_scheduleWallRejoin(eventId) {", 1)[1].split("\n  }", 1)[0]
    assert "const waits = [1000, 2000, 4000, 8000];" in retry
    assert "budget.attempts >= waits.length" in retry
    assert "waits[budget.attempts++]" in retry
    assert retry.count("this._wallRejoinCurrent(eventId)") == 2
    assert "this._wallRejoin !== retry" in retry
    assert "this._openWallAttached()" in retry
    assert "_toggleEntrance" not in retry
    opened = card.split("_openWallAttached() {", 1)[1].split("\n  }", 1)[0]
    assert "!call.mediaAttached" in opened
    assert 'camera.channelState !== "attached"' in opened
    assert "!this._canOpenEntrance(model)" in opened
    assert "this._cancelWallRejoin()" in opened

    safety = viewer.split("get wallRejoinSafe() {", 1)[1].split("\n    }", 1)[0]
    for condition in ("this._compactControls", "this.eventId", 'this._callPhase === "ringing"',
                      "!this._answerAttempted", "!this._hangupAttempted", "!this._appExitPromise"):
        assert condition in safety
    assert "viewer.wallRejoinSafe" in card
    assert "if (rejoin) this._scheduleWallRejoin(intent.eventId);" in card
    for method in ("endEntranceViewing(message)", "_pauseEntrance()"):
        body = card.split(method + " {", 1)[1].split("\n  }", 1)[0]
        assert "this._cancelWallRejoin();" in body


_NODE_HARNESS = r"""
const fs = require("fs");
class HTMLElementStub {
  attachShadow() {
    return {
      innerHTML: "",
      querySelector() { return null; },
      querySelectorAll() { return []; },
      appendChild() {},
      replaceChildren() {},
    };
  }
}
globalThis.HTMLElement = HTMLElementStub;
globalThis.customElements = { define() {}, get() { return undefined; } };
globalThis.document = { createElement() { return {}; } };
globalThis.window = { customCards: [] };
const src =
  fs.readFileSync(process.argv[2], "utf8") + "\nglobalThis.__Card = ComelitCard;";
(0, eval)(src);
const card = new globalThis.__Card();
const cases = JSON.parse(process.argv[3]);
const model = (attributes) => ({
  callState: {
    state: Object.hasOwn(attributes, "_call") ? attributes._call :
      {state: "idle", attributes: {media_attached: false}},
  },
  listenerStatus: {
    state: Object.hasOwn(attributes, "_listener") ? attributes._listener :
      {state: "ready", attributes: {preview_transport_ready: true}},
  },
  entranceCamera: {
    entry: { entity_id: "camera.comelit_entrance" },
    state: { state: "idle", attributes },
  },
});
const out = cases.map((attributes) => {
  card._entranceIntent = undefined;
  const closedBusy = card._intercomChannelBusy(model(attributes));
  const closedLabel = card._intercomChannelBusyLabel(model(attributes));
  card._entranceIntent = {};
  return {
    state: card._cameraPresentation(model(attributes)).channelState,
    closedBusy,
    closedLabel,
    openBusy: card._intercomChannelBusy(model(attributes)),
  };
});
process.stdout.write(JSON.stringify(out));
"""


def _channel_gate(attributes_cases, tmp_path):
    node = shutil.which("node")
    assert node is not None, "node is required by this repository's CI gate"
    harness = tmp_path / "channel_gate_harness.cjs"
    harness.write_text(_NODE_HARNESS, encoding="utf-8")
    completed = subprocess.run(
        [node, str(harness), str(CARD), json.dumps(attributes_cases)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    return json.loads(completed.stdout)


def test_channel_gate_is_fail_closed_on_unconfirmed_state(tmp_path):
    """The production predicate, executed: only a confirmed release opens.

    `media_phase` is one of inactive/starting/active/stopping/error
    (media_session.MEDIA_PHASES) and `media_active` is the manager's own
    `active` flag.  An absent attribute is "not observed" and must behave like
    a held channel, never like a free one.
    """

    cases = [
        {"media_phase": "inactive", "media_active": False},
        {},
        {"media_phase": ""},
        {"media_active": False},
        {"media_phase": "inactive"},
        {"media_phase": "stopping", "media_active": False},
        {"media_phase": "active", "media_active": True},
        {"media_phase": "error", "media_active": False},
        {"media_phase": ["inactive"], "media_active": False},
        {"media_phase": 1, "media_active": False},
        {"media_phase": {"phase": "inactive"}, "media_active": False},
    ]
    result = _channel_gate(cases, tmp_path)

    # Confirmed release: the only openable state.
    assert result[0] == {
        "state": "idle",
        "closedBusy": False,
        "closedLabel": None,
        "openBusy": False,
    }
    # Unknown state (absent phase, empty phase, absent media_active) is never free.
    for index in (1, 2, 3, 4):
        assert result[index]["state"] == "unknown", (index, result[index])
        assert result[index]["closedBusy"] is True, (index, result[index])
        assert result[index]["closedLabel"] == "Состояние канала неизвестно"
        # The stop affordance is independent: a viewer this card believes it
        # owns must stay closable, which never creates a session.
        assert result[index]["openBusy"] is False
    # Known non-idle phases keep the channel held.
    assert result[5]["state"] == "busy"
    assert result[5]["closedBusy"] is True
    assert result[5]["closedLabel"] == "Освобождение канала…"
    assert result[6]["state"] == "busy"
    assert result[6]["closedBusy"] is True
    # A viewer this card owns stays stoppable.
    assert result[6]["openBusy"] is False
    # A failed teardown is not a release either.
    assert result[7]["state"] == "error"
    assert result[7]["closedBusy"] is True
    assert result[7]["closedLabel"] == "Камера недоступна"
    # Malformed attribute types are unknown state, never "inactive".
    for index in (8, 9, 10):
        assert result[index]["state"] == "unknown", (index, result[index])
        assert result[index]["closedBusy"] is True, (index, result[index])


def test_channel_gate_requires_ready_listener_for_new_preview(tmp_path):
    base = {"media_phase": "inactive", "media_active": False}
    cases = [dict(base, _listener=None)]
    cases += [dict(base, _listener={"state": state, "attributes": {"preview_transport_ready": True}})
              for state in ("starting", "reconnecting", "error", "unknown")]
    cases += [dict(base, _listener={"state": "ready", "attributes": {"preview_transport_ready": ready}})
              for ready in (False, None, "true")]
    for row in _channel_gate(cases, tmp_path):
        assert row["closedBusy"] and not row["openBusy"]
        assert row["state"] == "connecting"
        assert row["closedLabel"] == "Подключение к домофону…"


def test_channel_gate_distinguishes_live_attached_join_from_preview(tmp_path):
    base = {"media_phase": "inactive", "media_active": False}
    def call(state, attached, panel="entrance", event_id="ring-1"):
        return {"state": state, "attributes": {
            "panel": panel, "event_id": event_id, "media_attached": attached,
        }}
    cases = [
        dict(base, _call=call("ringing", True)),
        dict(base, _call=call("ringing", False)),
        dict(base, _call=call("ringing", True, "gate")),
        dict(base, _call=call("ringing", True, event_id="")),
        dict(base, _call=call("error", True)),
        dict(base, _call=None),
        dict(base, _call=call("idle", True)),
        dict(base, media_phase="error", _call=call("ringing", True)),
    ]
    rows = _channel_gate(cases, tmp_path)
    assert rows[0] == {
        "state": "attached", "closedBusy": False,
        "closedLabel": None, "openBusy": False,
    }
    assert rows[1]["state"] == "waiting"
    assert all(row["closedBusy"] for row in rows[1:])
    assert all(not row["openBusy"] for row in rows)


def test_ha_updates_tab_switches_and_reload_never_start_a_viewer():
    card = _card()

    # A controller reload (F5) re-instantiates the card closed: nothing is
    # persisted, and the configuration path resets to the closed default.
    assert "localStorage" not in card
    assert "sessionStorage" not in card
    assert "this._entranceIntent = undefined;" in card

    hass_setter = card.split("set hass(hass) {", 1)[1].split("\n  }", 1)[0]
    assert "_updateDynamicState();" in hass_setter
    assert "_mountIntercomViewer" not in hass_setter

    dynamic = card.split("_updateDynamicState() {", 1)[1].split("\n  }", 1)[0]
    assert "_mountIntercomViewer" not in dynamic

    # A full render preserves a healthy viewer instead of replacing its node.
    assert "this._canPreserveIntercomWebCodecsViewer()" in card
    assert "// Home Assistant state refreshes and semantically unchanged card renders" in card

    # Auto-start belongs to the mount path only.
    mount = card.split("async _mountIntercomViewer() {", 1)[
        1
    ].split("\n  }", 1)[0]
    assert "viewer.autoStart = true;" in mount
    assert card.count("viewer.autoStart = true;") == 2  # intercom + surveillance
