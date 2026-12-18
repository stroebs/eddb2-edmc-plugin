"""
eddb2 plugin for EDMC (Elite Dangerous Market Connector).

Reports where your commander is (system, and station while docked) and the
ship they fly to your eddb2 account, so the trade tools can start from your
position with your ship's cargo and jump range. Only these journal events are
sent: Location, FSDJump, CarrierJump, Docked, Undocked, Loadout (your
ship's outfit) and NavRoute (the systems of the route you plot), and for the events EDMC also sends to EDDN (scans, market,
outfitting and shipyard visits, docking permission, ...) just the event's
name, time, system and market. eddb2 uses those to find your own messages in
its EDDN log. None of it is shared publicly: it stays with your eddb2 account.

While you fly a flight plan from the site, the plugin copies the next stop's
system to the clipboard each time you reach a stop, ready to paste into the
galaxy map (the browser can't while the game has focus). That can be turned
off in its settings.

Everything the plugin does is written to EDMC's log, as lines starting "eddb2".

Install: unzip into EDMC's plugins folder (File > Settings > Plugins > Open),
restart EDMC, and paste the API key from your eddb2 account page into
File > Settings > eddb2.
"""
import functools
import logging
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable, Dict, List, Optional

import myNotebook as nb  # type: ignore  # provided by EDMC
import requests
from config import appname, config  # type: ignore  # provided by EDMC

PLUGIN_NAME = "eddb2"
VERSION = "1.1.1"
DEFAULT_URL = "https://eddb2.io"
EVENTS = {"Location", "FSDJump", "CarrierJump", "Docked", "Undocked"}
WHOLE = {"Loadout"}  # sent as the game wrote them
# The events EDMC also sends to EDDN: only when and where, so eddb2 can tell
# which EDDN messages are yours (EDDN hides who sent them).
MARKS = {
    "Scan", "SAASignalsFound", "Market", "Outfitting", "Shipyard", "FCMaterials", "ApproachSettlement",
    "CodexEntry", "FSSAllBodiesFound", "FSSBodySignals", "FSSDiscoveryScan", "FSSSignalDiscovered",
    "NavBeaconScan", "ScanBaryCentre", "DockingGranted", "DockingDenied",
}
FIELDS = ("event", "timestamp", "StarSystem", "SystemAddress", "Docked", "StationName", "MarketID")
MARK_FIELDS = ("event", "timestamp", "StarSystem", "SystemName", "System", "SystemAddress", "MarketID")

logger = logging.getLogger(f"{appname}.{PLUGIN_NAME}")


def widget(*names: str, fallback: Any) -> Any:
    """The first of EDMC's themed widgets (myNotebook) that this EDMC version has,
    else a plain ttk one: myNotebook's contents change between EDMC versions."""
    for name in names:
        w = getattr(nb, name, None)
        if w is not None:
            return w
    return fallback


def guarded(default: Any = None) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Run an EDMC hook so that an error in it is logged and the hook returns
    `default`, instead of the error breaking EDMC's own window or settings."""
    def wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def run(*args: Any, **kwargs: Any) -> Any:
            try:
                return fn(*args, **kwargs)
            except Exception:
                logger.exception("eddb2 %s: %s failed", VERSION, fn.__name__)
                return default() if callable(default) else default
        return run
    return wrap


class Plugin:
    def __init__(self) -> None:
        self.queue: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
        self.thread: Optional[threading.Thread] = None
        self.status: Optional[tk.Label] = None
        self.sent_position = False
        self.sent_ship = False
        self.key_var: Optional[tk.StringVar] = None
        self.url_var: Optional[tk.StringVar] = None
        self.copy_var: Optional[tk.IntVar] = None
        self.last_next: Optional[tuple] = None  # the flight plan's next stop, as last copied
        # Work for EDMC's window, from the worker thread: Tk may only be used
        # from the thread running its main loop, so that thread takes these
        # in turn (see poll_ui) rather than the worker calling Tk itself.
        self.ui: "queue.Queue[Callable[[], None]]" = queue.Queue()

    @property
    def key(self) -> str:
        return (config.get_str("eddb2_apikey") or "").strip()

    @property
    def url(self) -> str:
        return ((config.get_str("eddb2_url") or "").strip() or DEFAULT_URL).rstrip("/")

    @property
    def copy_next(self) -> bool:
        return not config.get_int("eddb2_nocopy")

    def follow_plan(self, answer: Dict[str, Any]) -> None:
        """Copy the flight plan's next system to the clipboard when it changes."""
        nxt = answer.get("next")
        if not isinstance(nxt, dict):
            self.last_next = None
            return
        if nxt.get("done"):
            if self.last_next != ("done", nxt.get("plan")):
                self.last_next = ("done", nxt.get("plan"))
                self.set_status("flight plan done")
            return
        system, station = nxt.get("system") or "", nxt.get("station") or ""
        key = (nxt.get("plan"), system, station)
        if not system or key == self.last_next:
            return
        self.last_next = key
        where = f"{station}, {system}" if station else system
        if not self.copy_next:
            self.set_status(f"next: {where}")
            return

        def copy() -> None:
            if self.status is None:
                return
            try:
                self.status.clipboard_clear()  # type: ignore[union-attr]
                self.status.clipboard_append(system)  # type: ignore[union-attr]
                self.status.config(text=f"next: {where} (system copied)")  # type: ignore[union-attr]
                logger.info("eddb2: flight plan: copied the next system, %s", system)
            except Exception:
                logger.exception("eddb2: couldn't copy to the clipboard")
        self.ui.put(copy)

    def set_status(self, text: str) -> None:
        def show() -> None:
            if self.status is not None:
                self.status.config(text=text)
        self.ui.put(show)

    def poll_ui(self) -> None:
        """Runs on EDMC's window thread every 200 ms: does the worker's UI work."""
        while True:
            try:
                job = self.ui.get_nowait()
            except queue.Empty:
                break
            try:
                job()
            except Exception:
                logger.exception("eddb2: updating EDMC's window failed")
        if self.status is not None:
            self.status.after(200, self.poll_ui)

    def worker(self) -> None:
        session = requests.Session()
        session.headers["User-Agent"] = f"eddb2-edmc/{VERSION}"
        pending: Dict[str, List[Dict[str, Any]]] = {}
        while True:
            item = self.queue.get()
            if item is None:
                return
            pending.setdefault(item["cmdr"], []).append(item["event"])
            time.sleep(1)  # let a burst of events (e.g. Location + Docked) go in one request
            while not self.queue.empty():
                nxt = self.queue.get()
                if nxt is None:
                    return
                pending.setdefault(nxt["cmdr"], []).append(nxt["event"])
            for cmdr, events in list(pending.items()):
                if not self.key:
                    logger.info("eddb2: no API key set, dropping %d event(s) for %s", len(events), cmdr)
                    self.set_status("no API key")
                    pending.pop(cmdr)
                    continue
                names = ", ".join(sorted({e.get("event", "?") for e in events}))
                logger.info("eddb2: sending %d event(s) for %s to %s: %s", len(events[-500:]), cmdr, self.url, names)
                try:
                    r = session.post(
                        f"{self.url}/api/v1/edmc/events",
                        # X-Eddb2-Copy: whether the next stop gets copied, so the
                        # flight plan page can say it's in the clipboard already.
                        headers={"Authorization": f"Bearer {self.key}", "X-Eddb2-Copy": "1" if self.copy_next else "0"},
                        json={"cmdr": cmdr, "events": events[-500:]},
                        timeout=15,
                    )
                    if r.status_code == 401:
                        logger.warning("eddb2: the API key was not accepted (401); set a current key in File > Settings > eddb2")
                        self.set_status("API key not accepted")
                        pending.pop(cmdr)
                    elif r.ok:
                        logger.info("eddb2: sent, %s", r.text[:200])
                        last = events[-1]
                        where = {"Docked": last.get("StationName"), "Loadout": last.get("ShipName") or last.get("Ship")}.get(
                            last.get("event"), last.get("StarSystem"))
                        self.set_status(f"sent{': ' + where if where else ''}")
                        pending.pop(cmdr)
                        try:
                            self.follow_plan(r.json())
                        except ValueError:
                            pass
                    else:
                        logger.warning("eddb2: the site answered %d, will retry in 30 s: %s", r.status_code, r.text[:200])
                        self.set_status(f"error {r.status_code}, will retry")
                except requests.RequestException as e:
                    logger.warning("eddb2: couldn't reach %s, will retry in 30 s: %s", self.url, e)
                    self.set_status("offline, will retry")
                except Exception:
                    logger.exception("eddb2: sending failed")
                    self.set_status("error, see EDMC's log")
                    pending.pop(cmdr, None)
            if pending:
                time.sleep(30)
                for cmdr, events in pending.items():  # requeue for the next attempt
                    for ev in events[-500:]:
                        self.queue.put({"cmdr": cmdr, "event": ev})
                pending.clear()


plugin = Plugin()


@guarded(PLUGIN_NAME)
def plugin_start3(plugin_dir: str) -> str:
    logger.info("eddb2 plugin %s starting; site %s, API key %s", VERSION, plugin.url, "set" if plugin.key else "not set")
    plugin.thread = threading.Thread(target=plugin.worker, name="eddb2 worker", daemon=True)
    plugin.thread.start()
    return PLUGIN_NAME


@guarded()
def plugin_stop() -> None:
    plugin.queue.put(None)


@guarded()
def plugin_app(parent: tk.Frame) -> tk.Frame:
    frame = tk.Frame(parent)
    tk.Label(frame, text="eddb2:").grid(row=0, column=0, sticky=tk.W)
    plugin.status = tk.Label(frame, text="ready" if plugin.key else "no API key", anchor=tk.W)
    plugin.status.grid(row=0, column=1, sticky=tk.W)
    plugin.status.after(200, plugin.poll_ui)
    return frame


def plugin_prefs(parent: Any, cmdr: str, is_beta: bool) -> Any:
    # EDMC only shows a settings tab for a myNotebook.Frame: anything else,
    # including an error here, silently means no tab. So even when the real
    # page fails, return such a frame explaining what went wrong.
    try:
        return build_prefs(parent)
    except Exception as e:
        logger.exception("eddb2 %s: settings page failed", VERSION)
        frame = widget("Frame", fallback=ttk.Frame)(parent)
        widget("Label", fallback=ttk.Label)(
            frame, justify=tk.LEFT,
            text=f"The eddb2 plugin ({VERSION}) couldn't show its settings in this EDMC version:\n"
                 f"{type(e).__name__}: {e}\n\n"
                 f"Please download the latest plugin from {plugin.url}/account, and if that doesn't help,\n"
                 f"send us this message (the details are in EDMC's log).",
        ).grid(row=1, column=0, padx=10, pady=10, sticky=tk.W)
        return frame


def build_prefs(parent: Any) -> Any:
    frame = widget("Frame", fallback=ttk.Frame)(parent)
    label = widget("Label", fallback=ttk.Label)
    entry = widget("EntryMenu", "Entry", fallback=ttk.Entry)
    frame.columnconfigure(1, weight=1)
    plugin.key_var = tk.StringVar(value=plugin.key)
    plugin.url_var = tk.StringVar(value=plugin.url)
    label(frame, text="Sends your location and ship to your eddb2 account, and when and where EDMC sent to EDDN.").grid(
        row=1, column=0, columnspan=2, padx=10, pady=(10, 4), sticky=tk.W)
    label(frame, text="API key").grid(row=2, column=0, padx=10, sticky=tk.W)
    entry(frame, textvariable=plugin.key_var, show="*").grid(row=2, column=1, padx=10, pady=2, sticky=tk.EW)
    label(frame, text="Site").grid(row=3, column=0, padx=10, sticky=tk.W)
    entry(frame, textvariable=plugin.url_var).grid(row=3, column=1, padx=10, pady=2, sticky=tk.EW)
    label(frame, text=f"Create a key on your account page at {plugin.url}/account").grid(
        row=4, column=0, columnspan=2, padx=10, pady=(4, 2), sticky=tk.W)
    label(frame, text="Your location is never shared publicly: it stays with your eddb2 account.").grid(
        row=5, column=0, columnspan=2, padx=10, pady=(2, 4), sticky=tk.W)
    plugin.copy_var = tk.IntVar(value=1 if plugin.copy_next else 0)
    widget("Checkbutton", fallback=ttk.Checkbutton)(
        frame, text="While flying a flight plan, copy the next stop's system to the clipboard", variable=plugin.copy_var,
    ).grid(row=6, column=0, columnspan=2, padx=10, pady=(2, 10), sticky=tk.W)
    return frame


@guarded()
def prefs_changed(cmdr: str, is_beta: bool) -> None:
    if plugin.key_var is not None:
        config.set("eddb2_apikey", plugin.key_var.get().strip())
    if plugin.url_var is not None:
        config.set("eddb2_url", plugin.url_var.get().strip())
    if plugin.copy_var is not None:
        config.set("eddb2_nocopy", 0 if plugin.copy_var.get() else 1)
    logger.info("eddb2: settings saved; site %s, API key %s", plugin.url, "set" if plugin.key else "not set")
    plugin.set_status("ready" if plugin.key else "no API key")
    plugin.sent_position = False
    plugin.sent_ship = False


def nav_route(entry: Dict[str, Any], state: Dict[str, Any]) -> Dict[str, Any]:
    """The route plotted in the galaxy map: the systems only. The journal's
    NavRoute event points to NavRoute.json; EDMC usually fills the route in,
    else it's read from the file."""
    out: Dict[str, Any] = {"event": entry.get("event"), "timestamp": entry.get("timestamp")}
    if entry.get("event") != "NavRoute":
        return out
    route = entry.get("Route") or (state.get("NavRoute") or {}).get("Route")
    if not route:
        try:
            import json
            import pathlib
            folder = config.get_str("journaldir") or getattr(config, "default_journal_dir", "")
            with open(pathlib.Path(folder) / "NavRoute.json", encoding="utf-8") as f:
                data = json.load(f)
            route = data.get("Route")  # the game writes it just before the event
        except Exception:
            logger.info("eddb2: couldn't read NavRoute.json", exc_info=True)
    out["Route"] = [{"StarSystem": r.get("StarSystem"), "SystemAddress": r.get("SystemAddress")} for r in (route or [])]
    return out


@guarded()
def journal_entry(cmdr: str, is_beta: bool, system: str, station: str, entry: Dict[str, Any], state: Dict[str, Any]) -> None:
    if is_beta or not cmdr:
        return
    ev = entry.get("event")
    if ev in WHOLE:
        plugin.queue.put({"cmdr": cmdr, "event": dict(entry)})
        plugin.sent_ship = True
        return
    if ev in ("NavRoute", "NavRouteClear"):
        plugin.queue.put({"cmdr": cmdr, "event": nav_route(entry, state)})
        return
    if ev in MARKS:
        plugin.queue.put({"cmdr": cmdr, "event": {k: entry[k] for k in MARK_FIELDS if k in entry}})
    if not plugin.sent_ship:
        # EDMC was started mid-session, after the game wrote Loadout: send
        # what EDMC knows of the ship (no jump range; eddb2 keeps the last).
        plugin.sent_ship = True
        try:
            from monitor import monitor  # type: ignore  # provided by EDMC
            ship = monitor.ship()
            if ship and ship.get("ShipID") is not None:
                logger.info("eddb2: EDMC started mid-session; sending the ship EDMC knows (%s)", ship.get("ShipName") or ship.get("Ship"))
                plugin.queue.put({"cmdr": cmdr, "event": dict(ship)})
        except Exception:
            logger.info("eddb2: couldn't read the current ship from EDMC", exc_info=True)
    if ev in EVENTS:
        plugin.queue.put({"cmdr": cmdr, "event": {k: entry[k] for k in FIELDS if k in entry}})
        plugin.sent_position = True
    elif not plugin.sent_position and system and state.get("SystemAddress"):
        # EDMC was started mid-session: report where it thinks we are.
        logger.info("eddb2: EDMC started mid-session; sending the location EDMC knows (%s)", system)
        plugin.queue.put({"cmdr": cmdr, "event": {
            "event": "Location", "timestamp": entry.get("timestamp"), "StarSystem": system,
            "SystemAddress": state.get("SystemAddress"), "Docked": bool(station),
            "StationName": station or "", "MarketID": state.get("MarketID") or 0,
        }})
        plugin.sent_position = True
