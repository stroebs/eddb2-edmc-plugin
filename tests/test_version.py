"""What the plugin does when the site no longer supports its version."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import drain
from test_link import window  # noqa: F401


@pytest.fixture
def site(load, config):
    """A site that answers the check with .check and everything else with .other."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def answer(self):
            self.rfile.read(int(self.headers.get("content-length") or 0))
            srv.asked.append((self.path, self.headers["User-Agent"], self.headers["Authorization"]))
            status, body = srv.check if self.path.endswith("/check") else srv.other
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

        do_GET = do_POST = answer

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.asked, srv.check, srv.other = [], (200, {"supported": True}), (426, {"error": "old"})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    config.set("eddb2_url", f"http://127.0.0.1:{srv.server_port}")
    config.set("eddb2_apikey", "k")
    yield srv
    srv.shutdown()


def settle(load):
    done = threading.Event()
    load.plugin.ui.put(done.set)
    assert done.wait(2)


def jump(load):
    load.journal_entry("T", False, "Lave", "", {"event": "FSDJump", "timestamp": "t", "StarSystem": "Lave", "SystemAddress": 1}, {})


def test_supported(load, site, window):  # noqa: F811
    assert load.plugin.check_version()
    assert site.asked == [("/api/v1/plugin/check", f"eddb2-edmc/{load.VERSION}", None)]  # without the key
    jump(load)
    assert drain(load)


def test_unsupported_stops_everything(load, site, window):  # noqa: F811
    site.check = (200, {"supported": False})
    assert not load.plugin.check_version()
    load.plugin.set_status("sent")  # doesn't hide the message
    settle(load)
    assert "no longer works" in window.text and load.VERSION in window.text
    jump(load)
    assert not drain(load)

    class S:
        def post(self, url, json, timeout):
            assert json["ok"] is False

    load.plugin.copy_from_site(S(), "https://x", '{"id": "1", "text": "Lave"}')
    assert window.clip is None


def test_supported_again(load, site, window):  # noqa: F811
    site.check = (200, {"supported": False})
    load.plugin.check_version()
    load.plugin.sent_position = True
    site.check = (200, {"supported": True})
    assert load.plugin.check_version()
    settle(load)
    assert window.text == "ready"
    assert not load.plugin.sent_position


@pytest.mark.parametrize("answer", [(500, {}), (200, b"<html>"), (200, []), (200, {}), (200, {"supported": "no"}), (403, {"supported": False})])
def test_other_answers_change_nothing(load, site, answer):
    site.check = answer
    assert load.plugin.check_version()
    load.plugin.outdated = True
    assert not load.plugin.check_version()


def test_unreachable_changes_nothing(load, config):
    config.set("eddb2_url", "http://127.0.0.1:1")
    assert load.plugin.check_version()


def test_a_site_without_the_check(load, site):
    site.check = (404, {})
    assert load.plugin.check_version()


def test_refused_connection(load, site):
    assert load.plugin.link_once() == 60
    assert load.plugin.outdated


def test_refused_events(load, site, monkeypatch):
    monkeypatch.setattr(load.time, "sleep", lambda _: None)
    jump(load)
    load.plugin.queue.put({"cmdr": "Other", "event": {"event": "Docked"}})
    t = threading.Thread(target=load.plugin.worker)
    t.start()
    assert load.plugin.link_changed.wait(5)
    load.plugin.queue.put(None)
    t.join(5)
    assert load.plugin.outdated and not t.is_alive()
    assert len(site.asked) == 1  # it didn't try again


@pytest.mark.parametrize("status, again", [(400, False), (403, False), (429, True), (500, True)])
def test_events_sent_again(load, site, monkeypatch, status, again):
    site.other = (status, {"error": "no"})
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if seconds == 30:  # it's about to put them back in the queue
            load.plugin.queue.put(None)

    monkeypatch.setattr(load.time, "sleep", sleep)
    jump(load)
    t = threading.Thread(target=load.plugin.worker)
    t.start()
    if not again:
        while not site.asked:
            threading.Event().wait(0.01)
        load.plugin.queue.put(None)
    t.join(5)
    assert not t.is_alive()
    assert (30 in waits) is again


def test_the_link_does_not_connect(load, site):
    site.check = (200, {"supported": False})
    t = threading.Thread(target=load.plugin.link)
    t.start()
    while not load.plugin.outdated:
        load.time.sleep(0.01)
    load.plugin.stopping = True
    load.plugin.link_changed.set()
    t.join(5)
    assert not t.is_alive()
    assert [p for p, _, _ in site.asked] == ["/api/v1/plugin/check"]


def test_the_message_opens_the_release_page(load, monkeypatch):
    opened = []
    monkeypatch.setattr(load.webbrowser, "open", opened.append)
    load.open_update()
    assert opened == []
    load.plugin.outdated = True
    load.open_update()
    assert opened == ["https://github.com/stroebs/eddb2-edmc-plugin/releases/latest"]


@pytest.mark.parametrize("answer, text", [({"used": False}, "not used"), ({"used": True}, "sent: Lave"), ({"ok": True}, "sent: Lave")])
def test_says_when_reports_are_not_used(load, site, window, monkeypatch, answer, text):  # noqa: F811
    monkeypatch.setattr(load.time, "sleep", lambda _: None)
    site.other = (200, answer)
    jump(load)
    t = threading.Thread(target=load.plugin.worker)
    t.start()
    while not site.asked:
        threading.Event().wait(0.01)
    load.plugin.queue.put(None)
    t.join(5)
    settle(load)
    assert window.text.startswith(text)
