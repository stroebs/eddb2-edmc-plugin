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
- Copy buttons (on by default, but only used once you turn it on in your eddb2
  account): a system or station name you copy on eddb2, on any device, goes to
  this computer's clipboard.

While EDMC runs the plugin stays connected to eddb2, which shows you there
whether EDMC is connected.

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
import random
import re
import secrets
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import ttk
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit

import myNotebook as nb  # type: ignore  # provided by EDMC
import requests
from config import appname, config  # type: ignore  # provided by EDMC

PLUGIN_NAME = "eddb2"
VERSION = "1.3.1"
DEFAULT_URL = "https://eddb2.io"
RELEASES = "https://github.com/stroebs/eddb2-edmc-plugin/releases/latest"
OUTDATED = f"plugin {VERSION} no longer works:\nclick here to update"  # in EDMC's window
CHECK_AGAIN = 3600  # seconds between asking whether an unsupported version is supported after all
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

# The connection to eddb2 (see Plugin.link). The site sends something every 15 s.
LINK_QUIET = 45  # seconds without hearing anything before connecting again
LINE_MAX = 4096  # the longest line taken from it, in bytes

# The clipboard is written, never read: nothing in it is ever sent anywhere.
# What goes in comes from the site, so it's checked here too, as if the site
# couldn't be trusted: see copyable().
COPY_MAX = 100  # characters; the longest station name is 72
COPY_PUNCTUATION = set(" '\u2019().,+*/#:[]!?-")
COPY_RATE = (10, 10.0)  # at most this many copies from the site in this many seconds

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


def copyable(text: Any) -> bool:
    """Whether text may go in the clipboard: only what a system or station
    name looks like. One line, so pasting it never runs anything by itself,
    and nothing with a meaning to a shell, a spreadsheet or a browser (\\ & ; |
    < > $ ` % = " @, a leading + or -, web addresses). A few stations have such
    names; those aren't copied."""
    return (
        isinstance(text, str)
        and 0 < len(text) <= COPY_MAX
        and text == text.strip()
        and all(c.isalpha() or c in "0123456789" or c in COPY_PUNCTUATION for c in text)
        and text[0] not in "+-"
        and "//" not in text
        and not re.search(r"\bwww\.", text, re.IGNORECASE)
    )


def trusted(url: str) -> bool:
    """Whether what comes from this site may go in the clipboard: not over
    plain http, where anyone on the way could change it (this computer aside)."""
    u = urlsplit(url)
    return u.scheme == "https" or (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1"))


class Plugin:
    def __init__(self) -> None:
        self.queue: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
        self.thread: Optional[threading.Thread] = None
        self.link_thread: Optional[threading.Thread] = None
        self.link_changed = threading.Event()  # the settings were saved, or EDMC is closing
        self.link_state = "not connected"  # for the settings page
        self.outdated = False  # the site no longer supports this version: do nothing
        self.stopping = False
        self.status: Optional[tk.Label] = None
        self.sent_position = False
        self.sent_ship = False
        self.copied_at: List[float] = []  # when the last copies from the site came
        self.key_var: Optional[tk.StringVar] = None
        self.url_var: Optional[tk.StringVar] = None
        self.copy_var: Optional[tk.IntVar] = None
        self.clip_var: Optional[tk.IntVar] = None
        self.feature_vars: Dict[str, tk.IntVar] = {}
        self.id_var: Optional[tk.StringVar] = None
        self.id_cmdr = ""  # the commander the settings page shows the ID of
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

    @property
    def take_copies(self) -> bool:
        return not config.get_int("eddb2_noclip")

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
    # settings as {name: 16 hex digits}. Settings are only written from EDMC's
    # window thread.
    @property
    def cmdr_ids(self) -> Dict[str, str]:
        try:
            v = json.loads(config.get_str("eddb2_cmdr_ids") or "{}")
        except ValueError:
            v = {}
        return v if isinstance(v, dict) else {}

    def set_id(self, cmdr: str, cmdr_id: str) -> None:
        config.set("eddb2_cmdr_ids", json.dumps({**self.cmdr_ids, cmdr: cmdr_id}))

    def ensure_id(self, cmdr: str) -> None:
        if cmdr not in self.cmdr_ids:
            self.set_id(cmdr, secrets.token_hex(8))

    def identity(self, cmdr: str) -> Dict[str, str]:
        """How a report says which commander it's about."""
        out = {"cmdr_id": self.cmdr_ids[cmdr]}
        if self.share_name:
            out["cmdr"] = cmdr
        return out

    def follow_plan(self, answer: Dict[str, Any], secure: bool = True) -> None:
        """Copy the flight plan's next system to the clipboard when it changes.
        secure: whether the answer came from where trusted() allows."""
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
        if not (secure and copyable(system)):
            logger.warning("eddb2: flight plan: didn't copy the next system: not a name, or the site isn't using https")
            self.set_status("next: see the flight plan on the site")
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

    # -------------------------------------------- whether this version may run

    def set_outdated(self, outdated: bool) -> None:
        if outdated == self.outdated:
            return
        self.outdated = outdated
        if outdated:
            logger.warning("eddb2: %s no longer supports plugin %s, so it does nothing until you update it: %s", self.url, VERSION, RELEASES)
            self.link_state = "none, this version no longer works"
        else:
            logger.info("eddb2: %s supports plugin %s", self.url, VERSION)
            self.sent_position = self.sent_ship = False  # what happened meanwhile wasn't sent
        self.set_status("ready" if self.key else "no API key")  # or that it's outdated

    def check_version(self) -> bool:
        """Asks the site whether this version is supported. Without an answer
        it stays as it was: the site refuses unsupported versions anyway."""
        try:
            r = requests.get(f"{self.url}/api/v1/plugin/check", headers={"User-Agent": f"eddb2-edmc/{VERSION}"}, timeout=10)
            if r.status_code == 200:
                answer = r.json()
                if isinstance(answer, dict) and isinstance(answer.get("supported"), bool):
                    self.set_outdated(not answer["supported"])
            elif r.status_code == 404:  # a site that doesn't check versions
                self.set_outdated(False)
        except (requests.RequestException, ValueError) as e:
            logger.info("eddb2: couldn't ask %s whether this version is supported: %s", self.url, e)
        return not self.outdated

    # ------------------------------------------------- the connection to eddb2

    def link(self) -> None:
        """Runs in its own thread: stays connected to eddb2, so the site can
        show that EDMC is, and takes what the user copies there."""
        failures = 0
        while not self.stopping:
            self.link_changed.clear()
            if not self.check_version():
                self.link_changed.wait(CHECK_AGAIN)
                continue
            if not self.key:
                self.link_state = "no API key"
                self.link_changed.wait()
                continue
            began = time.monotonic()
            try:
                try:
                    wait = self.link_once()
                finally:
                    if self.link_state == "connected":
                        self.link_state = "not connected"
            except requests.RequestException as e:
                logger.info("eddb2: the connection to %s was lost: %s", self.url, e)
                self.link_state = "can't reach the site, trying again"
                wait = None
            except Exception:
                logger.exception("eddb2: the connection failed")
                wait = None
            if time.monotonic() - began > 60:
                failures = 0  # it had worked
            if wait is None:
                failures += 1
                wait = min(5 * 2 ** (failures - 1), 300)
            # Not all plugins at the same moment after the site restarts.
            self.link_changed.wait(wait * random.uniform(1, 1.5))

    def link_once(self) -> Optional[float]:
        """One connection, until it ends. Returns how long to wait before the
        next one, or None if it failed."""
        key, url = self.key, self.url
        with requests.Session() as session:
            session.headers.update({"User-Agent": f"eddb2-edmc/{VERSION}", "Authorization": f"Bearer {key}"})
            with session.get(
                f"{url}/api/v1/plugin/live",
                # Uncompressed, so nothing on the way holds events back to compress them.
                headers={"Accept": "text/event-stream", "Accept-Encoding": "identity",
                         "X-Eddb2-Clipboard": "1" if self.take_copies and trusted(url) else "0"},
                stream=True, allow_redirects=False, timeout=(15, LINK_QUIET),
            ) as r:
                if r.status_code == 401:
                    logger.warning("eddb2: not connected: the API key was not accepted (401)")
                    self.link_state = "the API key was not accepted"
                    return 600
                if r.status_code == 426:
                    self.set_outdated(True)
                    return 60
                if r.status_code == 404:
                    logger.info("eddb2: %s doesn't have live connections", url)
                    self.link_state = "this site doesn't support it yet"
                    return 1800
                if r.status_code != 200:
                    logger.info("eddb2: not connected: the site answered %d", r.status_code)
                    self.link_state = f"the site answered {r.status_code}, trying again"
                    return None
                logger.info("eddb2: connected to %s", url)
                self.link_state = "connected"
                self.set_status("connected", only_if=("ready",))
                for event, data in sse(r):
                    # Checked with every event, so within 15 s of a change.
                    if self.stopping or self.link_changed.is_set():
                        return 0
                    if event == "copy":
                        self.copy_from_site(session, url, data)
        return 1  # the site ended it: a restart, or the hour is up

    def copy_from_site(self, session: requests.Session, url: str, data: str) -> None:
        """Puts what the user copied on the site in the clipboard, and says whether it worked."""
        try:
            msg = json.loads(data)
            copy_id, text = msg["id"], msg["text"]
            if not re.fullmatch(r"[0-9a-f-]{1,36}", copy_id):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            logger.warning("eddb2: couldn't read a copy from the site")
            return
        ok = False
        now = time.monotonic()
        most, seconds = COPY_RATE
        self.copied_at = [t for t in self.copied_at if now - t < seconds]
        # What was refused isn't logged: it could be anything.
        if self.outdated:
            logger.info("eddb2: refused a copy from the site: this version is no longer supported")
        elif not self.take_copies:
            logger.info("eddb2: refused a copy from the site: turned off in the settings")
        elif not trusted(url):
            logger.warning("eddb2: refused a copy from the site: it isn't using https")
        elif not copyable(text):
            logger.warning("eddb2: refused a copy from the site: it doesn't look like a system or station name")
        elif len(self.copied_at) >= most:
            logger.warning("eddb2: refused a copy from the site: more than %d in %d seconds", most, seconds)
        else:
            self.copied_at.append(now)
            ok = self.copy_and_wait(text)
        try:
            session.post(f"{url}/api/v1/plugin/copied", json={"id": copy_id, "ok": ok}, timeout=5)
        except requests.RequestException as e:
            logger.info("eddb2: couldn't tell the site about the copy: %s", e)

    def copy_and_wait(self, text: str) -> bool:
        """Has EDMC's window thread copy text; whether it did, within 3 seconds."""
        done = threading.Event()
        late = threading.Event()

        def copy() -> None:
            # Too late: the site has given up and copied it in the browser.
            if self.status is None or late.is_set():
                return
            self.status.clipboard_clear()
            self.status.clipboard_append(text)
            self.status.config(text=f"copied: {text}")
            logger.info("eddb2: copied from the site: %s", text)
            done.set()
        self.ui.put(copy)
        if done.wait(3):
            return True
        late.set()
        return False

    def set_status(self, text: str, only_if: Tuple[str, ...] = ()) -> None:
        def show() -> None:
            if self.status is None:
                return
            if self.outdated:  # nothing else matters
                self.status.config(text=OUTDATED, cursor="hand2", justify=tk.LEFT)
            elif not only_if or self.status.cget("text") in only_if:
                self.status.config(text=text, cursor="")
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
            if self.outdated:
                pending.clear()
            for cmdr, events in list(pending.items()):
                if not self.key:
                    logger.info("eddb2: no API key set, dropping %d event(s) for %s", len(events), cmdr)
                    self.set_status("no API key")
                    pending.pop(cmdr)
                    continue
                if not self.share_name:
                    events = [{k: v for k, v in e.items() if k not in SHIP_NAMES} for e in events]
                names = ", ".join(sorted({e.get("event", "?") for e in events}))
                logger.info("eddb2: sending %d event(s) for %s to %s: %s", len(events[-500:]), cmdr, self.url, names)
                try:
                    r = session.post(
                        f"{self.url}/api/v1/plugin/events",
                        # X-Eddb2-Copy: whether the next stop gets copied, so the
                        # flight plan page can say it's in the clipboard already.
                        # X-Eddb2-EDDN: whether to find this commander's EDDN
                        # messages; eddb2 uses jumps and dockings for that too,
                        # so it needs telling when it's off.
                        headers={"Authorization": f"Bearer {self.key}", "X-Eddb2-Copy": "1" if self.copy_next and trusted(self.url) else "0",
                                 "X-Eddb2-EDDN": "1" if self.track_eddn else "0"},
                        json={**self.identity(cmdr), "events": events[-500:]},
                        timeout=15,
                    )
                    if r.status_code == 401:
                        logger.warning("eddb2: the API key was not accepted (401); set a current key in File > Settings > eddb2")
                        self.set_status("API key not accepted")
                        pending.pop(cmdr)
                    elif r.status_code == 426:
                        self.set_outdated(True)
                        self.link_changed.set()  # disconnect
                        pending.clear()
                        break
                    elif r.ok:
                        logger.info("eddb2: sent, %s", r.text[:200])
                        last = events[-1]
                        where = {"Docked": last.get("StationName"), "Loadout": last.get("ShipName") or last.get("Ship")}.get(
                            last.get("event"), last.get("StarSystem"))
                        self.set_status(f"sent{': ' + where if where else ''}")
                        pending.pop(cmdr)
                        try:
                            answer = r.json()
                            if isinstance(answer, dict) and answer.get("used") is False:
                                self.set_status("not used: another program\nis your data source")
                                continue
                            # Every address on the way, if the site redirected.
                            self.follow_plan(answer, all(trusted(x.url) for x in [*r.history, r]))
                        except ValueError:
                            pass
                    elif r.status_code < 500 and r.status_code != 429:  # sending it again gives the same answer
                        logger.warning("eddb2: the site refused %d event(s) (%d), dropping them: %s", len(events), r.status_code, r.text[:200])
                        self.set_status(f"error {r.status_code}, see EDMC's log")
                        pending.pop(cmdr)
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


def sse(r: requests.Response) -> Iterator[Tuple[str, str]]:
    """The events of a server-sent event stream, as (event, data)."""
    event, data = "message", ""
    raw = bytearray()
    for byte in r.iter_content(1):  # bigger chunks would wait to fill up
        if byte != b"\n":
            raw += byte
            if len(raw) > LINE_MAX:
                raise requests.RequestException("a line from the site was too long")
            continue
        line = raw.decode("utf-8", "replace").rstrip("\r")
        raw.clear()
        if not line:
            if data:
                yield event, data
            event, data = "message", ""
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data = line[5:].strip()  # the site sends one per event


plugin = Plugin()


@guarded(PLUGIN_NAME)
def plugin_start3(plugin_dir: str) -> str:
    logger.info("eddb2 plugin %s starting; site %s, API key %s; sending: %s", VERSION, plugin.url,
                "set" if plugin.key else "not set", features())
    plugin.thread = threading.Thread(target=plugin.worker, name="eddb2 worker", daemon=True)
    plugin.thread.start()
    plugin.link_thread = threading.Thread(target=plugin.link, name="eddb2 link", daemon=True)
    plugin.link_thread.start()
    return PLUGIN_NAME


@guarded()
def plugin_stop() -> None:
    plugin.stopping = True
    plugin.link_changed.set()
    plugin.queue.put(None)


def open_update(_event: Any = None) -> None:
    # Always the plugin's own page, not one the site names.
    if plugin.outdated:
        webbrowser.open(RELEASES)


@guarded()
def plugin_app(parent: tk.Frame) -> tk.Frame:
    frame = tk.Frame(parent)
    tk.Label(frame, text="eddb2:").grid(row=0, column=0, sticky=tk.W)
    plugin.status = tk.Label(frame, text="ready" if plugin.key else "no API key", anchor=tk.W)
    plugin.status.grid(row=0, column=1, sticky=tk.W)
    plugin.status.bind("<Button-1>", open_update)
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
    label(frame, text=(f"eddb2 plugin {VERSION} no longer works with this site. Update it from\n{RELEASES}\n" if plugin.outdated else
                       f"eddb2 plugin {VERSION}. Connection: {plugin.link_state}.\n") +
                           "Links your commander to your eddb2 account. Choose below what it sends.", justify=tk.LEFT).grid(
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
    plugin.clip_var = tk.IntVar(value=1 if plugin.take_copies else 0)
    check(
        frame, text="Let eddb2's copy buttons copy to this computer (once you turn that on in your eddb2 account)",
        variable=plugin.clip_var,
    ).grid(row=row, column=0, columnspan=2, padx=10, pady=2, sticky=tk.W)
    row += 1
    plugin.id_var, plugin.id_cmdr = None, cmdr or ""
    if cmdr:
        plugin.ensure_id(cmdr)
        plugin.id_var = tk.StringVar(value=plugin.cmdr_ids.get(cmdr, ""))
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
                               ("EDDN messages", plugin.track_eddn), ("copy next stop", plugin.copy_next),
                               ("copies from the site", plugin.take_copies)) if v]
    return ", ".join(on) or "none"


@guarded()
def prefs_changed(cmdr: str, is_beta: bool) -> None:
    if plugin.key_var is not None:
        config.set("eddb2_apikey", plugin.key_var.get().strip())
    if plugin.url_var is not None:
        config.set("eddb2_url", plugin.url_var.get().strip())
    if plugin.copy_var is not None:
        config.set("eddb2_nocopy", 0 if plugin.copy_var.get() else 1)
    if plugin.clip_var is not None:
        config.set("eddb2_noclip", 0 if plugin.clip_var.get() else 1)
    fv = plugin.feature_vars
    for name, key in (("position", "eddb2_noposition"), ("ship", "eddb2_noship"), ("route", "eddb2_noroute")):
        if name in fv:
            config.set(key, 0 if fv[name].get() else 1)
    if "name" in fv:
        config.set("eddb2_share_name", 1 if fv["name"].get() else 0)
    if plugin.id_var is not None:
        new = plugin.id_var.get().strip().lower()
        if new != plugin.cmdr_ids.get(plugin.id_cmdr, ""):
            if re.fullmatch(r"[0-9a-f]{16}", new):
                plugin.set_id(plugin.id_cmdr, new)
            else:
                logger.warning("eddb2: the commander ID must be 16 hexadecimal digits; keeping the old one")
    if "eddn" in fv:
        config.set("eddb2_eddn_tracking", 1 if fv["eddn"].get() else 0)
    logger.info("eddb2: settings saved; site %s, API key %s; sending: %s", plugin.url, "set" if plugin.key else "not set", features())
    plugin.set_status("ready" if plugin.key else "no API key")
    plugin.link_changed.set()  # connect again with these settings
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
    if is_beta or not cmdr or plugin.outdated:
        return
    plugin.ensure_id(cmdr)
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
