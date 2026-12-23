"""Odin 4.41.0's tests/test_output_delivery_retention.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

import json

from src.tools.output_delivery import deliver, render_page
from src.tools.output_retention import OutputStore


def store_at(tmp_path, **kwargs):
    return OutputStore(tmp_path / "evidence.sqlite3", **kwargs)


def read(store, cursor, **kwargs):
    return store.read(cursor, owner=kwargs.get("owner", "alice"),
                      channel=kwargs.get("channel", "room"),
                      authorize=kwargs.get("authorize", lambda tool, hosts: True))


def test_a_link_list_after_a_long_page_is_reachable_and_whole(tmp_path):
    """#770: the list follows the text, so for a long page it is in the retained part."""
    from src.tools.page_links import link_list

    links = [(f"Item {n}", f"https://example.com/items/{n}?from=list#top") for n in range(120)]
    body = "a paragraph of the page\n" * 2_000 + "\n" + link_list(links)
    store = store_at(tmp_path)
    page = json.loads(deliver(body, store=store, owner="alice", channel="room", tool="fetch_url"))
    assert page["tail"]["text"].endswith(f"{links[99][1]}\n(20 more not shown)")
    text = page["head"]
    while page["cursor"]:
        snapshot, offset = read(store, page["cursor"])
        page = json.loads(render_page(snapshot, offset=offset))
        text += page["text"]
    assert text == body and all(address in text for _, address in links[:100])
