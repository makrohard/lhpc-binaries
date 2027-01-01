"""The smoke's decisions, without a browser. It sets the client's HTTPS switch as a user does: one
flip makes the choice the user's (upstream's later local-address default no longer applies); a
second flip only if the first left HTTP; a switch the client disabled is never clicked. It opens
the connection dialog from either client's entry button, and it judges "connected" on the label of
the page's device button. The browser itself runs only in the lab smoke; these drive the decisions
with a fake switch and accessible names as Playwright writes them."""
import importlib.util
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "smoke_web_https", Path(__file__).resolve().parents[1] / "builders" / "smoke_web.py")
sw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sw)


class Switch:
    """`stale` = the first read after a click still shows the old value (React not rendered yet)."""

    def __init__(self, checked, default_flips_before_click=False, stale=False, disabled=False):
        self.checked, self.flip, self.stale, self.clicks = checked, default_flips_before_click, stale, 0
        self.shown, self.disabled = checked, disabled

    def is_disabled(self, timeout=None):
        return self.disabled

    def click(self):
        if self.disabled:                 # Playwright waits for an enabled switch until the deadline
            raise AssertionError("clicked a disabled switch")
        if self.flip:                     # upstream's default lands between our read and our click
            self.checked, self.flip = False, False
        self.checked = not self.checked
        self.clicks += 1
        if not self.stale:
            self.shown = self.checked

    def changed_within(self, value, ms):
        self.shown = self.checked         # the render lands while we wait for a change

    def is_https_within(self, ms):
        return self.shown


@pytest.mark.parametrize("checked, flip, stale, clicks", [
    (False, False, False, 1),             # the default already chose HTTP: one flip -> HTTPS
    (True, False, False, 2),              # HTTPS untouched: off, then on (the user's choice now)
    (True, True, False, 1),               # the default flips to HTTP just before our click
    (True, False, True, 2),               # a stale read right after the click still says HTTPS
])
def test_the_switch_ends_on_https_as_the_users_choice(checked, flip, stale, clicks):
    s = Switch(checked, flip, stale)
    read = "true" if checked else "false"
    assert sw.set_https(s, read, s.changed_within, s.is_https_within) == clicks
    assert s.checked and s.clicks == clicks


@pytest.mark.parametrize("checked", [True, False])
def test_a_switch_the_client_disabled_is_never_clicked(checked):
    # A release client served over HTTPS shows the switch on and disabled; the caller judges the value.
    s = Switch(checked, disabled=True)
    assert sw.set_https(s, "true" if checked else "false", s.changed_within, s.is_https_within) == 0
    assert s.clicks == 0 and s.checked is checked


@pytest.mark.parametrize("label", ["Add Connection", "Connect a radio", "add connection"])
def test_the_entry_button_of_a_release_client_and_of_upstream_main_opens_the_dialog(label):
    assert sw.ENTRY.fullmatch(label)


@pytest.mark.parametrize("label", ["Add connection to a group", "Please add connection", "Connect", "Close connections"])
def test_other_buttons_are_not_the_entry(label):
    assert not sw.ENTRY.search(label)


NAME = "Meshtastic 1a2b"


@pytest.mark.parametrize("aria, shown", [
    (f'- banner:\n  - button "Device {NAME}, Connected":\n    - img', True),
    (f'- button "Device {NAME}, Not connected"', False),                # loaded, never connected
    (f'- button "Device {NAME}, Not Connected"', False),
    (f'- button "Device {NAME}, Connecting…"', False),
    (f'- button "Device {NAME}, Connection error"', False),
    (f'- button "Device {NAME}, Syncing with device…"', False),
    (f'- button "Device {NAME}, Connected once"', False),               # the label has to end there
    ('- button "Device Other node, Connected"', False),
    (f'- button "Forget Device {NAME}, Connected"', False),             # another button's label
    (f'- heading "{NAME}"\n- status "Connected"', False),               # name and word apart
    (f'- text: Device {NAME}, Connected', False),                       # a text, no label
])
def test_connected_is_the_device_buttons_whole_label(aria, shown):
    assert sw.shows_connected(NAME, aria) is shown


class FakePlaywright:
    """sync_playwright()'s context; `fail` = where the browser start breaks: "enter" (Playwright does not start),
    "launch" (no browser), "page" (a browser but no page). `events` records the start and the cleanup order."""

    def __init__(self, fail, events):
        self.fail, self.events, self.chromium = fail, events, self

    def __enter__(self):
        self.events.append("enter")
        if self.fail == "enter":
            raise OSError("driver missing")
        return self

    def __exit__(self, *exc):
        self.events.append("exit")
        return False

    def launch(self, **kw):
        if self.fail == "launch":
            raise OSError("no browser")
        self.events.append("launch")
        return self

    def new_page(self, **kw):
        raise OSError("no page")

    def close(self):
        self.events.append("close")


@pytest.mark.parametrize("fail, events", [
    pytest.param("enter", ["enter"], id="playwright-start"),
    pytest.param("launch", ["enter", "exit"], id="control-launch"),               # green before the fix too
    pytest.param("page", ["enter", "launch", "close", "exit"], id="control-page"),  # green before the fix too
])
def test_a_browser_that_does_not_start_is_named_and_cleaned_up(monkeypatch, fail, events):
    """Every failure before the client opens is reported "at 'start the browser'", Playwright's own start
    included; a browser that started is closed before Playwright stops, and only that one."""
    seen = []
    api = type(sys)("playwright.sync_api")
    api.expect, api.sync_playwright = None, lambda: FakePlaywright(fail, seen)
    monkeypatch.setitem(sys.modules, "playwright", type(sys)("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    with pytest.raises(Exception) as info:
        sw.run("https://127.0.0.1:1/", "127.0.0.1:1", "unused.log", 5)
    assert str(info.value).startswith("at 'start the browser': OSError")
    assert seen == events
