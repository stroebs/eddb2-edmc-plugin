"""
eddb2 plugin for EDMC (Elite Dangerous Market Connector).

Each feature has its own setting (File > Settings > eddb2):

- Your location (on by default): the system, and station while docked
  (Location, FSDJump, CarrierJump, Docked, Undocked), so the trade tools start
  from where you are and flight plans follow you.
- Your ship (on by default): the Loadout event, for cargo, jump range and pad.
- Your plotted route (on by default): the systems of NavRoute only.
- Your EDDN messages (off by default): for the events EDMC also sends to EDDN
  (scans, market, outfitting and shipyard visits, docking permission, ...)
  just the event's name, time, system and market, which eddb2 uses, with your
  jumps and dockings, to find your own messages in its EDDN log. When it's off,
  eddb2 is told not to match anything.
- While you fly a flight plan (on by default): the next stop's system is
  copied to the clipboard each time you reach a stop, ready to paste into the
  galaxy map (the browser can't while the game has focus). Needs your location.

Your commander's name isn't sent unless you turn that on: the plugin makes a
random ID for each commander and sends that instead, and leaves out what you
named your ship. None of it is shared publicly: it stays with your eddb2 account.

Everything the plugin does is written to EDMC's log, as lines starting "eddb2".

Install: unzip into EDMC's plugins folder (File > Settings > Plugins > Open),
restart EDMC, and paste the API key from your eddb2 account page into
File > Settings > eddb2.
"""
import functools
import json
import logging
import queue
import re
import secrets
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable, Dict, List, Optional

import myNotebook as nb  # type: ignore  # provided by EDMC
import requests
from config import appname, config  # type: ignore  # provided by EDMC

PLUGIN_NAME = "eddb2"
VERSION = "1.2.0"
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

SHIP_NAMES = ("ShipName", "ShipIdent")  # free text, so only sent along with the commander's name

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
        self.feature_vars: Dict[str, tk.IntVar] = {}
        self.id_var: Optional[tk.StringVar] = None
        self.id_cmdr = ""  # the commander the settings page shows the ID of
        self.question: Optional[tk.Frame] = None  # see ask_about_name
        self.asking = ""  # the commander it's asking about
        self.wake = threading.Event()  # ends the worker's wait before it tries again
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

    # The features, each with its own setting. The ones on by default are
    # stored as "turned off" (a missing setting reads as 0).
    @property
    def send_position(self) -> bool:
        return not config.get_int("eddb2_noposition")

    @property
    def send_ship(self) -> bool:
        return not config.get_int("eddb2_noship")

    @property
    def send_route(self) -> bool:
        return not config.get_int("eddb2_noroute")

    @property
    def track_eddn(self) -> bool:
        """Off unless turned on: reporting when and where EDMC sent to EDDN."""
        return bool(config.get_int("eddb2_eddn_tracking"))

    @property
    def share_name(self) -> bool:
        """Off unless turned on: sending the commander's name and their ships' names."""
        return bool(config.get_int("eddb2_share_name"))

    # The random ID sent for each commander instead of the name, kept in EDMC's
    # settings: {name: {"id": 16 hex digits, "replace": true until eddb2 has
    # been sent the name it stored before, to replace it with the ID}}.
    # Settings are only written from EDMC's window thread.
    @property
    def cmdrs(self) -> Dict[str, Dict[str, Any]]:
        try:
            v = json.loads(config.get_str("eddb2_cmdrs") or "{}")
        except ValueError:
            v = {}
        return v if isinstance(v, dict) else {}

    def set_cmdr(self, cmdr: str, cmdr_id: str, replace: bool = False) -> None:
        v = self.cmdrs
        v[cmdr] = {"id": cmdr_id, "replace": replace}
        config.set("eddb2_cmdrs", json.dumps(v))

    def ensure_id(self, cmdr: str) -> bool:
        """Make the commander's ID if they have none. False while the user has
        yet to say whether eddb2 should keep what it has under the name."""
        if cmdr in self.cmdrs:
            return True
        if config.get_int("eddb2_had_names") and not self.share_name:
            return False
        self.set_cmdr(cmdr, secrets.token_hex(8))
        return True

    def ask_about_name(self, cmdr: str) -> None:
        """After updating from a version that sent the name: ask, in EDMC's
        window, before sending anything more for this commander."""
        if self.question is not None and not self.asking:
            self.asking = cmdr
            self.question.grid()
            self.set_status("waiting for your answer")
            logger.info("eddb2: asking whether to keep what eddb2 has under your commander's name; holding events until then")

    def answer(self, keep: bool) -> None:
        cmdr, self.asking = self.asking, ""
        if self.question is not None:
            self.question.grid_remove()
        if cmdr and cmdr not in self.cmdrs:
            self.set_cmdr(cmdr, secrets.token_hex(8), replace=keep)
            logger.info("eddb2: %s", "sending the name once more, to be replaced by a random ID" if keep else "starting fresh under a random ID")
        self.set_status("ready")
        self.wake.set()

    def identity(self, cmdr: str) -> Optional[Dict[str, str]]:
        """How a report says which commander it's about, or None while the
        user has yet to answer (see ensure_id)."""
        known = self.cmdrs.get(cmdr)
        if not known:
            return None
        out = {"cmdr_id": known["id"]}
        if self.share_name:
            out["cmdr"] = cmdr
        elif known.get("replace"):
            out["replaces"] = cmdr
        return out

    def replaced(self, cmdr: str, cmdr_id: str) -> None:
        """eddb2 has replaced the name: never send it again."""
        if self.cmdrs.get(cmdr, {}).get("id") == cmdr_id:
            self.set_cmdr(cmdr, cmdr_id)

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
                who = self.identity(cmdr)
                if who is None:
                    continue  # held until the user answers
                if not self.share_name:
                    events = [{k: v for k, v in e.items() if k not in SHIP_NAMES} for e in events]
                names = ", ".join(sorted({e.get("event", "?") for e in events}))
                logger.info("eddb2: sending %d event(s) for %s to %s: %s", len(events[-500:]), cmdr, self.url, names)
                try:
                    r = session.post(
                        f"{self.url}/api/v1/edmc/events",
                        # X-Eddb2-Copy: whether the next stop gets copied, so the
                        # flight plan page can say it's in the clipboard already.
                        # X-Eddb2-EDDN: whether to find this commander's EDDN
                        # messages; eddb2 uses jumps and dockings for that too,
                        # so it needs telling when it's off.
                        headers={"Authorization": f"Bearer {self.key}", "X-Eddb2-Copy": "1" if self.copy_next else "0",
                                 "X-Eddb2-EDDN": "1" if self.track_eddn else "0"},
                        json={**who, "events": events[-500:]},
                        timeout=15,
                    )
                    if r.status_code == 401:
                        logger.warning("eddb2: the API key was not accepted (401); set a current key in File > Settings > eddb2")
                        self.set_status("API key not accepted")
                        pending.pop(cmdr)
                    elif r.ok:
                        logger.info("eddb2: sent, %s", r.text[:200])
                        if "replaces" in who:
                            self.ui.put(functools.partial(self.replaced, cmdr, who["cmdr_id"]))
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
                self.wake.wait(30)
                self.wake.clear()
                for cmdr, events in pending.items():  # requeue for the next attempt
                    for ev in events[-500:]:
                        self.queue.put({"cmdr": cmdr, "event": ev})
                pending.clear()


plugin = Plugin()


@guarded(PLUGIN_NAME)
def plugin_start3(plugin_dir: str) -> str:
    if not config.get_int("eddb2_started"):
        # The first run of a version that can leave the name out. With a key
        # already set, an earlier version has been sending it.
        config.set("eddb2_had_names", 1 if plugin.key else 0)
        config.set("eddb2_started", 1)
    logger.info("eddb2 plugin %s starting; site %s, API key %s; sending: %s", VERSION, plugin.url,
                "set" if plugin.key else "not set", features())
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
    question = tk.Frame(frame)
    tk.Label(question, justify=tk.LEFT, anchor=tk.W, wraplength=260, text=(
        "eddb2 no longer needs your commander's name. Keep your ships and history? "
        "The name is then sent one last time, so eddb2 can replace it with a random ID."
    )).grid(row=0, column=0, columnspan=2, sticky=tk.W)
    tk.Button(question, text="Keep them", command=lambda: plugin.answer(True)).grid(row=1, column=0, sticky=tk.W)
    tk.Button(question, text="Start fresh", command=lambda: plugin.answer(False)).grid(row=1, column=1, sticky=tk.W)
    question.grid(row=1, column=0, columnspan=2, sticky=tk.W)
    question.grid_remove()  # until there's something to ask
    plugin.question = question
    plugin.status.after(200, plugin.poll_ui)
    return frame


def plugin_prefs(parent: Any, cmdr: str, is_beta: bool) -> Any:
    # EDMC only shows a settings tab for a myNotebook.Frame: anything else,
    # including an error here, silently means no tab. So even when the real
    # page fails, return such a frame explaining what went wrong.
    try:
        return build_prefs(parent, cmdr)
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


def build_prefs(parent: Any, cmdr: str = "") -> Any:
    frame = widget("Frame", fallback=ttk.Frame)(parent)
    label = widget("Label", fallback=ttk.Label)
    entry = widget("EntryMenu", "Entry", fallback=ttk.Entry)
    frame.columnconfigure(1, weight=1)
    plugin.key_var = tk.StringVar(value=plugin.key)
    plugin.url_var = tk.StringVar(value=plugin.url)
    label(frame, text="Links your commander to your eddb2 account. Choose below what it sends.").grid(
        row=1, column=0, columnspan=2, padx=10, pady=(10, 4), sticky=tk.W)
    label(frame, text="API key").grid(row=2, column=0, padx=10, sticky=tk.W)
    entry(frame, textvariable=plugin.key_var, show="*").grid(row=2, column=1, padx=10, pady=2, sticky=tk.EW)
    label(frame, text="Site").grid(row=3, column=0, padx=10, sticky=tk.W)
    entry(frame, textvariable=plugin.url_var).grid(row=3, column=1, padx=10, pady=2, sticky=tk.EW)
    label(frame, text=f"Create a key on your account page at {plugin.url}/account").grid(
        row=4, column=0, columnspan=2, padx=10, pady=(4, 2), sticky=tk.W)
    label(frame, text="Nothing it sends is shared publicly: it stays with your eddb2 account.").grid(
        row=5, column=0, columnspan=2, padx=10, pady=(2, 4), sticky=tk.W)
    check = widget("Checkbutton", fallback=ttk.Checkbutton)
    plugin.feature_vars = {}
    row = 6
    for name, on, text in (
        ("name", plugin.share_name, "Send my commander's name and my ships' names (otherwise eddb2 only gets a random ID)"),
        ("position", plugin.send_position, "Send my location (system, and station while docked), for the trade tools and flight plans"),
        ("ship", plugin.send_ship, "Send my ship's outfit (Loadout), for cargo, jump range and landing pad"),
        ("route", plugin.send_route, "Send the route I plot in the galaxy map (the systems only), for flight plans"),
        ("eddn", plugin.track_eddn, "[DEBUG ONLY] Find my EDDN messages: let eddb2 match when and where EDMC sent to EDDN (event, time, system, market)"),
    ):
        plugin.feature_vars[name] = tk.IntVar(value=1 if on else 0)
        check(frame, text=text, variable=plugin.feature_vars[name]).grid(
            row=row, column=0, columnspan=2, padx=10, pady=2, sticky=tk.W)
        row += 1
    plugin.copy_var = tk.IntVar(value=1 if plugin.copy_next else 0)
    check(
        frame, text="While flying a flight plan, copy the next stop's system to the clipboard (needs my location)",
        variable=plugin.copy_var,
    ).grid(row=row, column=0, columnspan=2, padx=10, pady=2, sticky=tk.W)
    row += 1
    plugin.id_var, plugin.id_cmdr = None, cmdr or ""
    if cmdr:
        plugin.id_var = tk.StringVar(value=plugin.cmdrs.get(cmdr, {}).get("id", ""))
        label(frame, text="Commander ID").grid(row=row, column=0, padx=10, sticky=tk.W)
        entry(frame, textvariable=plugin.id_var).grid(row=row, column=1, padx=10, pady=2, sticky=tk.EW)
        row += 1
        label(frame, text="If you use EDMC on another computer too, copy this ID there so eddb2 sees one commander.").grid(
            row=row, column=0, columnspan=2, padx=10, pady=(2, 10), sticky=tk.W)
    return frame


def features() -> str:
    """The features turned on, for EDMC's log."""
    on = [name for name, v in (("commander's name", plugin.share_name),
                               ("location", plugin.send_position), ("ship", plugin.send_ship), ("route", plugin.send_route),
                               ("EDDN messages", plugin.track_eddn), ("copy next stop", plugin.copy_next)) if v]
    return ", ".join(on) or "none"


@guarded()
def prefs_changed(cmdr: str, is_beta: bool) -> None:
    if plugin.key_var is not None:
        config.set("eddb2_apikey", plugin.key_var.get().strip())
    if plugin.url_var is not None:
        config.set("eddb2_url", plugin.url_var.get().strip())
    if plugin.copy_var is not None:
        config.set("eddb2_nocopy", 0 if plugin.copy_var.get() else 1)
    fv = plugin.feature_vars
    for name, key in (("position", "eddb2_noposition"), ("ship", "eddb2_noship"), ("route", "eddb2_noroute")):
        if name in fv:
            config.set(key, 0 if fv[name].get() else 1)
    if "name" in fv:
        config.set("eddb2_share_name", 1 if fv["name"].get() else 0)
    if plugin.id_var is not None:
        new = plugin.id_var.get().strip().lower()
        if new != plugin.cmdrs.get(plugin.id_cmdr, {}).get("id", ""):
            if re.fullmatch(r"[0-9a-f]{16}", new):
                plugin.set_cmdr(plugin.id_cmdr, new)
            else:
                logger.warning("eddb2: the commander ID must be 16 hexadecimal digits; keeping the old one")
    if plugin.asking and (plugin.asking in plugin.cmdrs or plugin.ensure_id(plugin.asking)):
        plugin.answer(False)  # settled by the settings instead
    if "eddn" in fv:
        config.set("eddb2_eddn_tracking", 1 if fv["eddn"].get() else 0)
    logger.info("eddb2: settings saved; site %s, API key %s; sending: %s", plugin.url, "set" if plugin.key else "not set", features())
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
    if plugin.key and not plugin.ensure_id(cmdr):
        plugin.ask_about_name(cmdr)
    ev = entry.get("event")
    if ev in WHOLE:
        if plugin.send_ship:
            plugin.queue.put({"cmdr": cmdr, "event": dict(entry)})
            plugin.sent_ship = True
        return
    if ev in ("NavRoute", "NavRouteClear"):
        if plugin.send_route:
            plugin.queue.put({"cmdr": cmdr, "event": nav_route(entry, state)})
        return
    if ev in MARKS and plugin.track_eddn:
        plugin.queue.put({"cmdr": cmdr, "event": {k: entry[k] for k in MARK_FIELDS if k in entry}})
    if not plugin.sent_ship and plugin.send_ship:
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
    if not plugin.send_position:
        return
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
