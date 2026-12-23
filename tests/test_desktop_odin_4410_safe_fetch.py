"""Odin 4.41.0's tests/test_safe_fetch.py: the cases his 4.37.0 to 4.41.0 changed or added."""

from __future__ import annotations

import pytest
from aiohttp import web

from src.tools.safe_fetch import SafeFetchResponse, safe_fetch


@pytest.fixture
async def server():
    """Start a loopback server exposing redirect/echo/size endpoints.

    Yields ``(base_url, state)`` where base_url uses 127.0.0.1 and state
    records what the echo endpoint saw.
    """
    state: dict = {"echo_headers": {}, "chain": 0}

    async def ok(_req):
        return web.Response(text="HELLO-OK")

    async def redir_safe(_req):
        raise web.HTTPFound("/ok")

    async def redir_meta(_req):
        raise web.HTTPFound("http://169.254.169.254/latest/meta-data/")

    async def redir_priv(_req):
        raise web.HTTPFound("http://10.0.0.5/internal")

    async def redir_scheme(_req):
        raise web.HTTPFound("file:///etc/passwd")

    async def big(_req):
        return web.Response(body=b"x" * 5000)

    async def echo(req):
        state["echo_headers"] = dict(req.headers)
        return web.Response(text="ECHO")

    async def loop_redir(_req):
        state["chain"] += 1
        raise web.HTTPFound("/loop")

    async def post_target(req):
        state["method"] = req.method
        body = await req.text()
        state["body"] = body
        return web.Response(text="POSTED")

    async def redir_303(_req):
        raise web.HTTPSeeOther("/post-target")

    async def redir_307(_req):
        raise web.HTTPTemporaryRedirect("/post-target")

    async def redir_cross(req):
        # 127.0.0.1 -> localhost is a cross-origin hop (different hostname).
        raise web.HTTPFound(f"http://localhost:{req.url.port}/echo")

    async def set_cookie_cross(req):
        # Set a cookie, then redirect cross-origin — the cookie must NOT be
        # resent to the new origin (DummyCookieJar isolates it).
        resp = web.HTTPFound(f"http://localhost:{req.url.port}/echo")
        resp.set_cookie("secret", "leaked")
        raise resp

    async def two_cookies(_req):
        resp = web.Response(text="ok", headers={"X-Kept": "1"})
        resp.set_cookie("session", "abc")
        resp.set_cookie("csrftoken", "tok")
        return resp

    async def one_cookie(_req):
        resp = web.Response(text="ok")
        resp.set_cookie("session", "abc")
        return resp

    app = web.Application()
    app.router.add_route("*", "/two-cookies", two_cookies)
    app.router.add_route("*", "/one-cookie", one_cookie)
    app.router.add_route("*", "/ok", ok)
    app.router.add_route("*", "/redir-safe", redir_safe)
    app.router.add_route("*", "/redir-meta", redir_meta)
    app.router.add_route("*", "/redir-priv", redir_priv)
    app.router.add_route("*", "/redir-scheme", redir_scheme)
    app.router.add_route("*", "/big", big)
    app.router.add_route("*", "/echo", echo)
    app.router.add_route("*", "/loop", loop_redir)
    app.router.add_route("*", "/post-target", post_target)
    app.router.add_route("*", "/redir-303", redir_303)
    app.router.add_route("*", "/redir-307", redir_307)
    app.router.add_route("*", "/redir-cross", redir_cross)
    app.router.add_route("*", "/set-cookie-cross", set_cookie_cross)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    base = f"http://127.0.0.1:{port}"
    # Allowlist the loopback host so the resolver permits the connection; the
    # redirect-target tests still reject metadata/private hops unconditionally.
    yield base, port, state
    await runner.cleanup()


async def test_every_cookie_of_a_response_is_kept(server):
    """#901: a dict kept only the first Set-Cookie, so forms that need a
    session cookie and a CSRF cookie failed in the browser tools."""
    base, _port, _state = server
    two = await safe_fetch(base + "/two-cookies", allowed_urls=[base])
    assert two.headers["Set-Cookie"] == "session=abc; Path=/\ncsrftoken=tok; Path=/"
    assert two.headers["X-Kept"] == "1"
    one = await safe_fetch(base + "/one-cookie", allowed_urls=[base])
    assert one.headers["Set-Cookie"] == "session=abc; Path=/"
    assert "Set-Cookie" not in (await safe_fetch(base + "/ok", allowed_urls=[base])).headers


JAPANESE = "天気予報は晴れです"


@pytest.mark.parametrize("content_type, body, expected", [
    # The page declares its own encoding, and the header does not (#904).
    ("text/html", f'<meta charset="shift_jis">{JAPANESE}'.encode("shift_jis"),
     f'<meta charset="shift_jis">{JAPANESE}'),
    ("text/html", '<meta charset="windows-1251">Привет'.encode("cp1251"),
     '<meta charset="windows-1251">Привет'),
    # A byte-order mark decides before the page.
    ("text/html", '<meta charset="shift_jis">Привет'.encode("utf-16"),
     '<meta charset="shift_jis">Привет'),
    ("text/plain", "Name: läuft".encode("utf-16"), "Name: läuft"),
    ("application/json", "\ufeff{}".encode(), "{}"),
    # The header still decides when it names a charset.
    ("text/html; charset=windows-1251", '<meta charset="shift_jis">Привет'.encode("cp1251"),
     '<meta charset="shift_jis">Привет'),
    ('text/html; charset="windows-1251"', "Привет".encode("cp1251"), "Привет"),
    # UTF-8 pages are as before, whatever they declare; so is text that is not HTML.
    ("text/html", '<meta charset="iso-8859-1">Café'.encode(), '<meta charset="iso-8859-1">Café'),
    ("text/html", '<meta charset="iso-2022-jp">日本語'.encode(),
     '<meta charset="iso-2022-jp">日本語'),
    ("text/html", '<meta charset="iso-2022-jp">日本語'.encode("iso2022_jp"),
     '<meta charset="iso-2022-jp">日本語'),
    ("text/html", "Café".encode(), "Café"),
    ("text/html", "Café".encode("latin-1"), "Caf\ufffd"),
    ("text/html; charset=no-such", "Café".encode(), "Café"),
    ("text/plain", '<meta charset="latin-1">é'.encode("latin-1"),
     '<meta charset="latin-1">\ufffd'),
])
def test_text_uses_the_encoding_the_page_declares(content_type, body, expected):
    assert SafeFetchResponse(200, {}, body, content_type, "http://x").text() == expected
