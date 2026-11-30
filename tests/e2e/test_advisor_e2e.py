"""The Advisor's fixed screen in a real browser: history and offer area on the left, the scenario
information above the always-open chat on the right, no layout menu, a chart in the chat."""

from __future__ import annotations

import pytest

from .conftest import sync_api
from .test_e2e import send_counter, start

expect = sync_api.expect
pytestmark = pytest.mark.e2e


def _page(e2e_browser, url, **kw):
    from .conftest import Page, _context

    ctx = _context(e2e_browser, url, **kw)
    return ctx, Page(ctx.new_page(), url)


def test_the_advisor_screen_is_fixed_and_the_chat_shows_a_chart(e2e_browser, advisor_server):
    ctx, p = _page(e2e_browser, advisor_server, viewport={"width": 1440, "height": 900})
    try:
        p.goto("/play")
        screen = p.locator("[data-advisor-screen=columns]")
        expect(screen).to_be_visible()
        tools = screen.locator("[data-region=tools]")
        tabs = tools.get_by_role("tab")
        expect(tabs.first).to_be_visible()
        assert set(tabs.all_inner_texts()) <= {"Preferences", "Scenario Info", "My Results"}
        assistant = screen.locator("aside[aria-label=Assistant]")
        expect(assistant).to_be_visible()  # open from the start, without the header button
        expect(assistant.get_by_role("button", name="Close assistant")).to_have_count(0)
        banner = p.get_by_role("banner")
        expect(banner.get_by_role("button", name="Layout")).to_have_count(0)
        expect(banner.get_by_role("button", name="Assistant", exact=True)).to_have_count(0)
        # the chat sits right of the history, below the scenario information
        assert tools.bounding_box()["y"] < assistant.bounding_box()["y"]
        assert p.locator("[data-region=dock]").bounding_box()["x"] < assistant.bounding_box()["x"]
        start(p)
        send_counter(p, "Here is my offer.")
        p.get_by_role("button", name="Counter-offer").or_(p.get_by_role("button", name="Send offer")).first.wait_for()
        box = assistant.locator("textarea")
        box.fill("How are their offers moving?")
        assistant.get_by_role("button", name="Send").click()
        expect(assistant.locator("[data-chat-media] .js-plotly-plot")).to_be_visible(timeout=20000)
        expect(assistant.get_by_text("Rising means they are conceding.")).to_be_visible()
    finally:
        ctx.close()


def test_the_advisor_screen_on_a_phone_has_three_tabs(e2e_browser, advisor_server):
    ctx, p = _page(e2e_browser, advisor_server, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    try:
        p.goto("/play")
        nav = p.get_by_role("navigation", name="Sections")
        expect(nav).to_be_visible()
        expect(nav.get_by_role("button")).to_have_count(3)
        nav.get_by_role("button", name="Scenario").click()
        expect(p.locator("[data-region=tools]").get_by_role("tab").first).to_be_visible()
        nav.get_by_role("button", name="Advisor").click()
        expect(p.locator("aside[aria-label=Assistant]")).to_be_visible()
    finally:
        ctx.close()


def test_the_advisor_goes_full_height_pops_out_and_pins_back(e2e_browser, advisor_server):
    ctx, p = _page(e2e_browser, advisor_server, viewport={"width": 1440, "height": 900})
    try:
        p.goto("/play")
        screen = p.locator("[data-advisor-screen=columns]")
        expect(screen).to_have_attribute("data-advisor-place", "below")
        assistant = p.locator("aside[aria-label=Assistant]")
        tools = screen.locator("[data-region=tools]")
        assistant.get_by_role("button", name="Full height").click()
        expect(screen).to_have_attribute("data-advisor-place", "side")
        # the chat has its own full-height column right of the scenario information
        box, tbox = assistant.bounding_box(), tools.bounding_box()
        assert box["x"] >= tbox["x"] + tbox["width"] - 2 and box["height"] > 700 and tbox["height"] > 700
        assistant.get_by_role("button", name="Pop out").click()
        window = p.get_by_test_id("advisor-window")
        expect(window).to_be_visible()
        expect(screen).to_have_attribute("data-advisor-place", "window")
        window.get_by_role("button", name="Pin back").click()
        expect(window).to_have_count(0)
        expect(screen).to_have_attribute("data-advisor-place", "side")  # back where it was
        assistant.get_by_role("button", name="Under the scenario information").click()
        expect(screen).to_have_attribute("data-advisor-place", "below")
        assistant.get_by_role("button", name="Pop out").click()
        p.get_by_test_id("advisor-window").get_by_role("button", name="Pin back").click()
        expect(screen).to_have_attribute("data-advisor-place", "below")
        p.reload()
        expect(p.locator("[data-advisor-screen=columns]")).to_have_attribute("data-advisor-place", "below")
    finally:
        ctx.close()
