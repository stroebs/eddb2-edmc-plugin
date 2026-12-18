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


def test_eddn_marks_send_when_and_where_only(load):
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
