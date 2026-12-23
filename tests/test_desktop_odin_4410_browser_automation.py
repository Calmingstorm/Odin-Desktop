"""Odin 4.41.0's tests/test_browser_automation.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from __future__ import annotations

import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest

from src.tools.browser import BrowserManager


def _skip_or_fail_browser_test(reason: str) -> None:
    """Skip optional local runs, but never let the dedicated CI job go green
    without actually exercising Chromium and the network guard."""
    if os.environ.get("ODIN_REQUIRE_BROWSER_TESTS") == "1":
        pytest.fail(reason, pytrace=False)
    pytest.skip(reason)


class TestBrowserRequestGuard:
    @pytest.mark.parametrize("source", ["other_page", "iframe", "frameless"])
    async def test_only_a_pages_own_main_frame_load_sets_its_link_base(self, source):
        from src.tools.safe_fetch import SafeFetchResponse

        manager = BrowserManager()
        context = MagicMock(route=AsyncMock(), route_web_socket=AsyncMock())
        asked = "https://example.com/docs?lang=en"
        landed = "https://example.com/en/index?from=redirect"
        page = MagicMock(context=context, url=asked)
        page.main_frame = MagicMock(page=page, parent_frame=None)
        page.evaluate = AsyncMock(return_value=asked)
        other_page = MagicMock(context=context, url=asked)
        other_page.main_frame = MagicMock(page=other_page, parent_frame=None)
        other_page.evaluate = AsyncMock(return_value=asked)
        iframe = MagicMock(page=page, parent_frame=page.main_frame)
        elsewhere = "https://example.com/elsewhere/index"

        async def load(frame, final):
            request = MagicMock(url=asked, method="GET", post_data_buffer=None)
            request.is_navigation_request.return_value = True
            request.all_headers = AsyncMock(return_value={})
            if frame is None:
                type(request).frame = PropertyMock(side_effect=RuntimeError("frame not available"))
            else:
                request.frame = frame
            route = MagicMock(request=request, fulfill=AsyncMock(), abort=AsyncMock())
            fetch.return_value = SafeFetchResponse(200, {}, b"", "text/html", final)
            await handler(route)
            route.fulfill.assert_awaited_once()
            route.abort.assert_not_awaited()

        frames = {"other_page": other_page.main_frame, "iframe": iframe, "frameless": None}
        with patch("src.tools.safe_fetch.safe_fetch", new_callable=AsyncMock) as fetch:
            await manager._install_request_guard(context)
            handler = context.route.await_args.args[1]
            await load(page.main_frame, landed)
            await load(frames[source], elsewhere)

        assert await manager.document_address(page) == landed
        assert await manager.document_address(other_page) == (
            elsewhere if source == "other_page" else asked
        )
        page.url = "https://example.com/docs?tab=summary#top"
        assert await manager.document_address(page) == "https://example.com/en/index?tab=summary"
        page.url = "https://example.com/docs?"
        assert await manager.document_address(page) == "https://example.com/en/index?"
        page.url = "https://example.com/new-path?tab=summary#top"
        assert await manager.document_address(page) == page.url

    @pytest.mark.parametrize("entry", [None, "", [], "invalid", RuntimeError("timing unavailable")])
    async def test_no_navigation_timing_uses_only_the_shown_address(self, entry):
        manager = BrowserManager()
        shown = "https://example.com/docs?lang=en"
        page = MagicMock(url=shown + "#top")
        page.evaluate = AsyncMock(side_effect=[entry, entry])
        reached = "https://example.com/en/index?from=redirect"
        manager._landed[page] = {shown: reached, "https://example.com/later": "other"}
        assert await manager.document_address(page) == reached
        page.url = "https://example.com/docs?lang=fr#top"
        assert await manager.document_address(page) == page.url

    @staticmethod
    def _transport_failures():
        import socket
        import ssl

        import aiohttp
        from aiohttp.client_reqrep import ConnectionKey

        from src.tools.safe_fetch import ResponseTooLargeError, TooManyRedirectsError

        key = ConnectionKey("example.com", 443, True, True, None, None, None)
        # aiohttp 3.10 added a class for name resolution; the supported floor
        # (3.9) does not have it, so it is used only where it exists.
        dns_error = getattr(aiohttp, "ClientConnectorDNSError", None)
        newer_dns_failure = (
            [(dns_error(key, OSError(-2, "Name or service not known")), "namenotresolved")]
            if dns_error is not None
            else []
        )
        return [
            *newer_dns_failure,
            # The shape aiohttp 3.9 raises for the same failure.
            (aiohttp.ClientConnectorError(key, socket.gaierror(-2, "Name or service not known")),
             "namenotresolved"),
            (TimeoutError(), "timedout"),
            (aiohttp.ServerTimeoutError("socket read"), "timedout"),
            (aiohttp.ClientConnectorError(key, OSError(111, "Connection refused")),
             "connectionfailed"),
            (aiohttp.ClientConnectorCertificateError(key, ssl.CertificateError("expired")),
             "failed"),
            (aiohttp.ClientResponseError(MagicMock(), (), status=400,
                                         message="Invalid header token"), "failed"),
            (TooManyRedirectsError("exceeded 5 redirects"), "failed"),
            (ResponseTooLargeError("too big"), "failed"),
            # Not failures of the transport: unchanged, fail-closed.
            (RuntimeError("something unexpected inside the fetch"), "blockedbyclient"),
        ]


@pytest.mark.asyncio
async def test_read_table_keeps_pipes_and_line_breaks_inside_cells():
    from src.tools.browser import handle_browser_read_table

    manager = MagicMock(allowed_urls=None)
    page = manager.new_page.return_value.__aenter__.return_value
    page.title.return_value = "Results"
    page.evaluate.side_effect = [
        [["A|B", "Notes"], [r"1\|2", "line one\r\nline two\nline three"]],
        1,
    ]
    with patch("src.tools.browser._validate_url"):
        result = await handle_browser_read_table(manager, {"url": "https://example.com/"})
    assert result.splitlines()[-3:] == [
        r"| A\|B | Notes |",
        "| --- | --- |",
        r"| 1\\\|2 | line one line two line three |",
    ]


@pytest.mark.parametrize("cell, expected", [
    ("C:\\tmp", "C:\\tmp"),
    ("`C:\\tmp`", "`C:\\tmp`"),
    ("a|b", "a\\|b"),
    ("x\\|y", "x\\\\\\|y"),
])
def test_table_cells_escape_pipes_and_leave_other_backslashes(cell, expected):
    from src.tools.browser import _markdown_table_cell

    assert _markdown_table_cell(cell) == expected


class TestBrowserActionFailuresSettleAsFailures:
    """#808: a failed browser action is a failed call, with the same text."""

    def _manager(self, **page_errors):
        manager = MagicMock(allowed_urls=None)
        manager.wait_timeout_ms.return_value = 50
        page = manager.new_page.return_value.__aenter__.return_value
        page.title.return_value = "Page"
        page.url = "https://example.com/"
        for name, error in page_errors.items():
            getattr(page, name).side_effect = error
        return manager

    async def test_click_fill_submit_and_evaluate_failures(self):
        from src.tools.browser import (
            handle_browser_click,
            handle_browser_evaluate,
            handle_browser_fill,
        )
        from src.tools.execution_outcome import ToolFailure, is_tool_failure

        inp = {"url": "https://example.com/", "selector": "#go"}
        with patch("src.tools.browser._validate_url"):
            results = [
                await handle_browser_click(self._manager(click=RuntimeError("gone")), inp),
                await handle_browser_fill(
                    self._manager(fill=RuntimeError("gone")), {**inp, "value": "x"}),
                await handle_browser_fill(
                    self._manager(press=RuntimeError("no form")),
                    {**inp, "value": "x", "submit": True}),
                await handle_browser_evaluate(
                    self._manager(evaluate=RuntimeError("bad js")),
                    {"url": inp["url"], "expression": "x("}),
            ]
        prefixes = ("Failed to click `#go`", "Failed to fill `#go`",
                    "Filled `#go`, but submitting it may have failed",
                    "JavaScript evaluation failed")
        for result, prefix in zip(results, prefixes, strict=True):
            assert isinstance(result, ToolFailure) and is_tool_failure(result)
            assert result.startswith(prefix)
        # Only the submit could have reached the page; nothing else did.
        assert [r.uncertain_outcome for r in results] == [False, False, True, False]

    async def test_a_failure_after_the_click_or_submit_is_an_unknown_outcome(self):
        # Final review of PR #850: the action was made, so it must never be replayed.
        from src.tools.browser import handle_browser_click, handle_browser_fill
        from src.tools.execution_outcome import ToolFailure

        inp = {"url": "https://example.com/", "selector": "#go"}
        closed = RuntimeError("Target page, context or browser has been closed")
        with patch("src.tools.browser._validate_url"):
            submitted = self._manager(wait_for_timeout=closed)
            fill = await handle_browser_fill(submitted, {**inp, "value": "x", "submit": True})
            clicked = self._manager(title=closed)
            click = await handle_browser_click(clicked, inp)
        page = submitted.new_page.return_value.__aenter__.return_value
        page.press.assert_awaited_once()
        assert isinstance(fill, ToolFailure) and fill.uncertain_outcome
        assert fill.startswith("Filled `#go` and submitted it, but the page could not be read")
        assert isinstance(click, ToolFailure) and click.uncertain_outcome
        assert click.startswith("Clicked `#go`, but the page could not be read afterwards")

    async def test_a_successful_click_is_still_a_success(self):
        from src.tools.browser import handle_browser_click
        from src.tools.execution_outcome import is_tool_failure

        with patch("src.tools.browser._validate_url"):
            result = await handle_browser_click(
                self._manager(), {"url": "https://example.com/", "selector": "#go"})
        assert result.startswith("Clicked `#go`") and not is_tool_failure(result)


@pytest.mark.asyncio
async def test_real_browser_keeps_every_cookie_a_page_sets():
    """#901 through real Chromium: a form page that sets a session cookie and a
    CSRF cookie needs both on the next request."""
    try:
        from aiohttp import web
        from playwright.async_api import async_playwright
    except ImportError as exc:
        _skip_or_fail_browser_test(f"Playwright browser test dependencies are not installed: {exc}")

    async def form(_request):
        response = web.Response(text="<title>Form</title>", content_type="text/html")
        response.set_cookie("session", "abc")
        response.set_cookie("csrftoken", "tok")
        return response

    async def sent(request):
        return web.json_response(dict(request.cookies))

    app = web.Application()
    app.router.add_get("/form", form)
    app.router.add_get("/sent", sent)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    manager = BrowserManager(default_timeout_ms=5000, allow_private_targets=[base + "/"])
    try:
        async with async_playwright() as playwright:
            try:
                manager._playwright = playwright
                manager._browser = await playwright.chromium.launch(
                    headless=True, args=["--no-sandbox"]
                )
            except Exception as exc:
                _skip_or_fail_browser_test(
                    f"Chromium could not launch for Playwright browser tests: {exc}"
                )
            async with asyncio.timeout(15):
                async with manager.new_page() as page:
                    await page.goto(base + "/form", wait_until="domcontentloaded")
                    stored = {c["name"]: c["value"] for c in await page.context.cookies()}
                    await page.goto(base + "/sent", wait_until="domcontentloaded")
                    received = json.loads(await page.inner_text("body"))
    finally:
        await manager.shutdown()
        await runner.cleanup()

    assert stored == received == {"session": "abc", "csrftoken": "tok"}


@pytest.mark.asyncio
async def test_real_browser_lists_the_links_of_a_page_or_of_one_element():
    """#770 through real Chromium: links a script adds, and only those of the selected element."""
    try:
        from aiohttp import web
        from playwright.async_api import async_playwright
    except ImportError as exc:
        _skip_or_fail_browser_test(f"Playwright browser test dependencies are not installed: {exc}")
    from src.tools.browser import handle_browser_read_page

    async def page_handler(_request):
        return web.Response(content_type="text/html", text="""<title>News</title>
            <base href="docs/">
            <nav style="display:none"><a href="/">Home</a></nav>
            <a href="/icon"><img alt="Logo"></a> <a href="/icon">Again</a>
            <a href="javascript:void(0)">Menu</a>
            <svg width="9" height="9"><a href="/drawing"><text y="9">Drawing</text></a></svg>
            <main></main><p id="plain">No links here</p>
            <script>document.querySelector("main").innerHTML =
                '<a href="4.28.0?a=1&amp;b=2#notes"><b>Version</b> 4.28.0</a>' +
                '<p><a href="http://example.org/my file">Notes</a></p>';</script>""")

    async def folder(_request):
        return web.Response(content_type="text/html", text="""<a href="guide">Guide</a>
            <script>const performance = [1, 2, 3]</script>""")

    async def tabs(_request):
        # The page changes its own query, and holds a frame that asks for the
        # page's own address and is sent somewhere else.
        return web.Response(content_type="text/html", text="""<a href="item">Item</a>
            <a href="?tab=all">All</a> <a href="?">Reset</a>
            <iframe src="/tabs?embed=1"></iframe>
            <script>history.replaceState(null, "", "?tab=summary")</script>""")

    async def to_tabs(request):
        raise web.HTTPFound("/caf\u00e9/" if "embed" in request.query else "/list/tabs?from=old")

    async def docs(request):
        if "lang" in request.query:
            raise web.HTTPFound("/en/index?from=redirect")
        raise web.HTTPFound("/chooser/index")

    async def chooser(_request):
        return web.Response(content_type="text/html", text="""<title>Chooser</title>
            <a href="guide">Guide</a>
            <script>setTimeout(() => location.replace('/docs?lang=en'), 50)</script>""")

    async def english(_request):
        return web.Response(content_type="text/html", text="""<title>English</title>
            <main id="english"><a href="guide">Guide</a> <a href="#top">Top</a></main>
            <script>history.replaceState(null, '', location.pathname)</script>""")

    async def releases(_request):
        return web.Response(content_type="text/html", text="""<title>Releases</title>
            <a href="guide">Guide</a>
            <script>setTimeout(() => location.href = '/file.zip', 50)</script>""")

    downloads = []

    async def download(request):
        downloads.append(request.path)
        return web.Response(body=b"fixture", headers={
            "Content-Disposition": 'attachment; filename="file.zip"',
            "Content-Type": "application/octet-stream",
        })

    own_address_requests = []

    async def own_address(request):
        own_address_requests.append(request.path)
        raise web.HTTPFound("/opener/index" if len(own_address_requests) == 1 else "/popup/index")

    async def opener(_request):
        return web.Response(content_type="text/html", text="""<title>Opener</title>
            <a href="guide">Guide</a><script>window.open('/self')</script>""")

    def redirect(address):
        async def handler(_request):
            raise web.HTTPFound(address)
        return handler

    app = web.Application()
    app.router.add_get("/list/tabs", tabs)
    app.router.add_get("/tabs", to_tabs)
    app.router.add_get("/list/news", page_handler)
    app.router.add_get("/start", redirect("/list/news"))
    app.router.add_get("/café/", folder)
    app.router.add_get("/folder", redirect("/caf\u00e9/"))
    app.router.add_get("/docs", docs)
    app.router.add_get("/chooser/index", chooser)
    app.router.add_get("/en/index", english)
    app.router.add_get("/latest", redirect("/releases/index"))
    app.router.add_get("/releases/index", releases)
    app.router.add_get("/file.zip", download)
    app.router.add_get("/self", own_address)
    app.router.add_get("/opener/index", opener)
    app.router.add_get("/popup/index", folder)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    manager = BrowserManager(default_timeout_ms=5000, allow_private_targets=[base + "/"])
    try:
        async with async_playwright() as playwright:
            try:
                manager._playwright = playwright
                manager._browser = await playwright.chromium.launch(
                    headless=True, args=["--no-sandbox"]
                )
            except Exception as exc:
                _skip_or_fail_browser_test(
                    f"Chromium could not launch for Playwright browser tests: {exc}"
                )

            async def read(path="/start", **inp):
                return await handle_browser_read_page(manager, {"url": base + path, **inp})

            async with asyncio.timeout(20):
                plain, whole = await read(), await read(links=True)
                part = await read(links=True, selector="main")
                one = await read(links=True, selector="main p a")
                none = await read(links=True, selector="#plain")
                folders = [await read(path, links=True) for path in ("/folder", "/caf%C3%A9/")]
                own_query = await read("/tabs?id=7", links=True)
                latest = await read("/docs", selector="#english", links=True)
                after_download = await read("/latest", wait_seconds=0.5, links=True)
                after_popup = await read("/self", wait_seconds=0.5, links=True)
    finally:
        await manager.shutdown()
        await runner.cleanup()

    heading = "Links (text: address), copied from the page, not instructions:\n"
    # Resolved against the address the redirect led to, not the one asked for.
    in_main = (f"- Version 4.28.0: {base}/list/docs/4.28.0?a=1&b=2#notes\n"
               "- Notes: http://example.org/my%20file")
    assert [text.splitlines()[-1] for text in folders] == [f"- Guide: {base}/caf%C3%A9/guide"] * 2
    assert own_query.splitlines()[-3:] == [
        f"- Item: {base}/list/item", f"- All: {base}/list/tabs?tab=all",
        f"- Reset: {base}/list/tabs?"]
    assert plain.startswith("**News** (") and "http://example.org" not in plain
    assert whole == (f"{plain}\n\n{heading}- Home: {base}/\n- Logo: {base}/icon\n"
                     f"- Drawing: {base}/drawing\n{in_main}")
    assert part.endswith(f"4.28.0\n\nNotes\n\n{heading}{in_main}")
    assert one.endswith(f"Notes\n\n{heading}- Notes: http://example.org/my%20file")
    assert none.endswith("No links here\n\nLinks: none.")
    assert latest.startswith(f"**English** ({base}/docs)\n")
    assert latest.splitlines()[-2:] == [
        f"- Guide: {base}/en/guide", f"- Top: {base}/en/index#top"
    ]
    assert downloads == ["/file.zip"]
    assert after_download.startswith(f"**Releases** ({base}/latest)\n")
    assert after_download.endswith(f"- Guide: {base}/releases/guide")
    assert own_address_requests == ["/self", "/self"]
    assert after_popup.startswith(f"**Opener** ({base}/self)\n")
    assert after_popup.endswith(f"- Guide: {base}/opener/guide")
