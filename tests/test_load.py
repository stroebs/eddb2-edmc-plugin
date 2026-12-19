import re
import sys
import types

from conftest import drain

DOCKED = {
    "event": "Docked",
    "timestamp": "2026-12-16T10:00:00Z",
    "StarSystem": "Lave",
    "SystemAddress": 123,
    "StationName": "Lave Station",
    "MarketID": 456,
    "StationFaction": {"Name": "secret"},
    "Taxi": False,
}


def test_version_is_semver(load):
    assert re.fullmatch(r"\d+\.\d+\.\d+", load.VERSION)


def test_location_events_send_only_known_fields(load):
    load.plugin.sent_ship = True
    load.journal_entry("Cmdr", False, "Lave", "Lave Station", DOCKED, {})
    assert drain(load) == [{"cmdr": "Cmdr", "event": {k: DOCKED[k] for k in load.FIELDS if k in DOCKED}}]
    assert load.plugin.sent_position


def test_nothing_from_the_beta_or_without_a_commander(load):
    load.journal_entry("Cmdr", True, "Lave", "", DOCKED, {})
    load.journal_entry("", False, "Lave", "", DOCKED, {})
    assert drain(load) == []


def test_eddn_marks_are_off_by_default(load):
    load.plugin.sent_ship = load.plugin.sent_position = True
    assert not load.plugin.track_eddn
    load.journal_entry("Cmdr", False, "Lave", "", {"event": "Market", "timestamp": "t", "MarketID": 456}, {})
    assert drain(load) == []


def test_eddn_marks_send_when_and_where_only(load, config):
    config.set("eddb2_eddn_tracking", 1)
    load.plugin.sent_ship = load.plugin.sent_position = True
    entry = {"event": "Market", "timestamp": "t", "StarSystem": "Lave", "MarketID": 456, "Items": [{"Name": "gold"}]}
    load.journal_entry("Cmdr", False, "Lave", "", entry, {})
    assert drain(load) == [{"cmdr": "Cmdr", "event": {"event": "Market", "timestamp": "t", "StarSystem": "Lave", "MarketID": 456}}]


def test_loadout_is_sent_whole(load):
    entry = {"event": "Loadout", "Ship": "python", "ShipID": 7, "CargoCapacity": 192}
    load.journal_entry("Cmdr", False, "Lave", "", entry, {})
    assert drain(load) == [{"cmdr": "Cmdr", "event": entry}]
    assert load.plugin.sent_ship


def test_nav_route_sends_systems_only(load):
    entry = {
        "event": "NavRoute",
        "timestamp": "t",
        "Route": [
            {"StarSystem": "Lave", "SystemAddress": 1, "StarPos": [0, 0, 0], "StarClass": "K"},
            {"StarSystem": "Diso", "SystemAddress": 2, "StarPos": [1, 1, 1], "StarClass": "G"},
        ],
    }
    load.journal_entry("Cmdr", False, "Lave", "", entry, {})
    assert drain(load) == [
        {
            "cmdr": "Cmdr",
            "event": {"event": "NavRoute", "timestamp": "t", "Route": [{"StarSystem": "Lave", "SystemAddress": 1}, {"StarSystem": "Diso", "SystemAddress": 2}]},
        }
    ]


def test_started_mid_session_sends_what_edmc_knows(load, monkeypatch):
    monitor = types.ModuleType("monitor")
    monitor.monitor = types.SimpleNamespace(ship=lambda: {"ShipID": 7, "Ship": "python"})
    monkeypatch.setitem(sys.modules, "monitor", monitor)
    entry = {"event": "Music", "timestamp": "t"}
    load.journal_entry("Cmdr", False, "Lave", "Lave Station", entry, {"SystemAddress": 123, "MarketID": 456})
    ship, loc = drain(load)
    assert ship == {"cmdr": "Cmdr", "event": {"ShipID": 7, "Ship": "python"}}
    assert loc["event"] == {
        "event": "Location",
        "timestamp": "t",
        "StarSystem": "Lave",
        "SystemAddress": 123,
        "Docked": True,
        "StationName": "Lave Station",
        "MarketID": 456,
    }
    # Only once.
    load.journal_entry("Cmdr", False, "Lave", "Lave Station", entry, {"SystemAddress": 123})
    assert drain(load) == []


def test_settings(load, config):
    assert load.plugin.url == "https://eddb2.io"
    assert load.plugin.key == ""
    config.set("eddb2_url", " http://localhost:5173/ ")
    config.set("eddb2_apikey", " key ")
    assert load.plugin.url == "http://localhost:5173"
    assert load.plugin.key == "key"
    assert load.plugin.copy_next
    config.set("eddb2_nocopy", 1)
    assert not load.plugin.copy_next


def test_follow_plan_copies_each_new_stop_once(load):
    copies = []
    load.plugin.status = types.SimpleNamespace(clipboard_clear=lambda: None, clipboard_append=copies.append, config=lambda **kw: None)

    def run_ui():
        while not load.plugin.ui.empty():
            load.plugin.ui.get_nowait()()

    nxt = {"next": {"plan": 1, "system": "Diso", "station": "Shifnalport"}}
    load.plugin.follow_plan(nxt)
    load.plugin.follow_plan(nxt)
    run_ui()
    assert copies == ["Diso"]
    load.plugin.follow_plan({"next": {"plan": 1, "system": "Leesti", "station": ""}})
    run_ui()
    assert copies == ["Diso", "Leesti"]


def test_follow_plan_without_copying(load, config):
    config.set("eddb2_nocopy", 1)
    shown = []
    load.plugin.status = types.SimpleNamespace(config=lambda **kw: shown.append(kw["text"]))
    load.plugin.follow_plan({"next": {"plan": 1, "system": "Diso", "station": ""}})
    load.plugin.ui.get_nowait()()
    assert shown == ["next: Diso"]


def test_errors_in_hooks_are_logged_not_raised(load, caplog):
    @load.guarded(default="fallback")
    def broken():
        raise RuntimeError("boom")

    assert broken() == "fallback"
    assert "boom" in caplog.text


def test_other_features_are_on_by_default(load):
    assert load.plugin.send_position and load.plugin.send_ship and load.plugin.send_route


def test_each_feature_can_be_turned_off(load, config, monkeypatch):
    for key in ("eddb2_noposition", "eddb2_noship", "eddb2_noroute"):
        config.set(key, 1)
    monitor = types.ModuleType("monitor")
    monitor.monitor = types.SimpleNamespace(ship=lambda: {"ShipID": 7, "Ship": "python"})
    monkeypatch.setitem(sys.modules, "monitor", monitor)
    load.journal_entry("Cmdr", False, "Lave", "Lave Station", DOCKED, {"SystemAddress": 123})
    load.journal_entry("Cmdr", False, "Lave", "", {"event": "Loadout", "ShipID": 7}, {})
    load.journal_entry("Cmdr", False, "Lave", "", {"event": "NavRoute", "timestamp": "t", "Route": []}, {})
    load.journal_entry("Cmdr", False, "Lave", "", {"event": "Music", "timestamp": "t"}, {"SystemAddress": 123})
    assert drain(load) == []


def test_saving_settings(load, config):
    class Var:
        def __init__(self, v):
            self.v = v

        def get(self):
            return self.v

    load.plugin.feature_vars = {"position": Var(0), "ship": Var(1), "route": Var(0), "eddn": Var(1)}
    load.plugin.copy_var = Var(0)
    load.prefs_changed("Cmdr", False)
    p = load.plugin
    assert (p.send_position, p.send_ship, p.send_route, p.track_eddn, p.copy_next) == (False, True, False, True, False)
    assert load.features() == "ship, EDDN messages"


def test_worker_tells_eddb2_whether_to_find_eddn_messages(load, config, monkeypatch):
    sent = []

    class Session:
        headers: dict = {}

        def post(self, url, headers, json, timeout):
            sent.append(headers)
            load.plugin.queue.put(None)  # stop the worker after this request
            return types.SimpleNamespace(status_code=200, ok=True, text="{}", json=lambda: {})

    monkeypatch.setattr(load.requests, "Session", Session)
    monkeypatch.setattr(load.time, "sleep", lambda s: None)
    config.set("eddb2_apikey", "key")
    for on in (0, 1):
        config.set("eddb2_eddn_tracking", on)
        load.plugin.ensure_id("Cmdr")
        load.plugin.queue.put({"cmdr": "Cmdr", "event": {"event": "FSDJump", "timestamp": "t"}})
        load.plugin.worker()
    assert [h["X-Eddb2-EDDN"] for h in sent] == ["0", "1"]


def send(load, monkeypatch, *events, cmdr="Jameson"):
    """Runs the worker until it has sent the events; returns the request bodies."""
    sent = []

    class Session:
        headers: dict = {}

        def post(self, url, headers, json, timeout):
            sent.append(json)
            load.plugin.queue.put(None)
            return types.SimpleNamespace(status_code=200, ok=True, text="{}", json=lambda: {})

    monkeypatch.setattr(load.requests, "Session", Session)
    monkeypatch.setattr(load.time, "sleep", lambda s: None)
    for e in events:
        load.plugin.queue.put({"cmdr": cmdr, "event": e})
    load.plugin.worker()
    while not load.plugin.ui.empty():
        load.plugin.ui.get_nowait()()
    return sent


LOADOUT = {"event": "Loadout", "Ship": "python", "ShipID": 7, "ShipName": "Jameson's Pride", "ShipIdent": "JAM-01"}


def test_a_random_id_is_sent_instead_of_the_name(load, config, monkeypatch):
    load.plugin_start3("")  # a new install: no key yet
    load.plugin.queue.put(None)
    load.plugin.thread.join(5)
    config.set("eddb2_apikey", "key")
    load.journal_entry("Jameson", False, "Lave", "", LOADOUT, {})
    (event,) = [i["event"] for i in drain(load)]
    (body,) = send(load, monkeypatch, event)
    assert re.fullmatch(r"[0-9a-f]{16}", body["cmdr_id"])
    assert body["events"] == [{"event": "Loadout", "Ship": "python", "ShipID": 7}]
    assert set(body) == {"cmdr_id", "events"}
    assert "Jameson" not in repr(body)
    assert send(load, monkeypatch, DOCKED)[0]["cmdr_id"] == body["cmdr_id"]  # the ID stays the same
    load.plugin.ensure_id("Other")
    assert load.plugin.identity("Other") != load.plugin.identity("Jameson")


def test_sharing_the_name(load, config, monkeypatch):
    config.set("eddb2_apikey", "key")
    config.set("eddb2_had_names", 1)
    config.set("eddb2_share_name", 1)
    assert load.plugin.ensure_id("Jameson")  # nothing to ask
    (body,) = send(load, monkeypatch, LOADOUT)
    assert body["cmdr"] == "Jameson" and body["events"] == [LOADOUT]


def updated(load, config):
    """An install with a key from before 1.2.0, and its window."""
    config.set("eddb2_apikey", "key")
    load.plugin_start3("")
    load.plugin.queue.put(None)
    load.plugin.thread.join(5)
    shown = []
    load.plugin.question = types.SimpleNamespace(grid=lambda: shown.append(True), grid_remove=lambda: shown.append(False))
    load.plugin.sent_ship = True
    load.journal_entry("Jameson", False, "Lave", "", DOCKED, {})
    return shown


def test_after_updating_nothing_is_sent_until_answered(load, config, monkeypatch):
    shown = updated(load, config)
    assert shown == [True] and load.plugin.identity("Jameson") is None
    # The worker holds the event, then sends it once there's an answer.
    waits = []

    def wait(timeout):
        waits.append(timeout)
        load.plugin.answer(True)

    monkeypatch.setattr(load.plugin.wake, "wait", wait)
    (event,) = [i["event"] for i in drain(load)]
    (body,) = send(load, monkeypatch, event)
    assert waits == [30] and shown == [True, False]
    assert body["replaces"] == "Jameson" and "cmdr" not in body and len(body["events"]) == 1
    # Only once.
    (body,) = send(load, monkeypatch, DOCKED)
    assert set(body) == {"cmdr_id", "events"}


def test_starting_fresh_never_sends_the_name(load, config, monkeypatch):
    updated(load, config)
    drain(load)
    load.plugin.answer(False)
    (body,) = send(load, monkeypatch, DOCKED)
    assert set(body) == {"cmdr_id", "events"}


def test_setting_the_id_answers_the_question(load, config):
    shown = updated(load, config)
    load.plugin.id_cmdr = "Jameson"
    load.plugin.id_var = types.SimpleNamespace(get=lambda: " 0123456789ABCDEF ")
    load.prefs_changed("Jameson", False)
    assert load.plugin.identity("Jameson") == {"cmdr_id": "0123456789abcdef"}
    assert shown == [True, False]
    load.plugin.id_var = types.SimpleNamespace(get=lambda: "my name")
    load.prefs_changed("Jameson", False)
    assert load.plugin.identity("Jameson") == {"cmdr_id": "0123456789abcdef"}
