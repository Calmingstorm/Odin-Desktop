"""Odin 4.27.0's stroke batches through Desktop's call-bound computer authority.

Desktop authorizes computer input only from the admitted call's own task (or a controller
recovery). Odin's sequence runner checks authority before each step through `_bounded`,
which runs the check in a controller-owned child task; Desktop refused it, so every batch
ended `not_found` before dispatch (found by the 1.10.0 candidate's live check). The
controller's own bounded work for the live call is now accepted; an arbitrary child task of
the call, and anything after the call, stay refused.
"""
import asyncio

import pytest

from src.computer.controller import _bounded
from tests.test_desktop_computer_binding import call, execute
from tests.test_desktop_computer_binding import graph as binding_graph

graph = binding_graph  # the real request admission and binding, every native edge stubbed


@pytest.mark.asyncio
async def test_the_controllers_bounded_work_is_authorized_only_for_its_live_call(graph):
    g = graph
    seen = {}

    async def hook(_message, st):
        with g.computer.foreground(st, call()):
            context = g.computer._context(st)

            async def check():
                return g.computer._authorize(context)

            seen["call"] = g.computer._authorize(context)
            seen["bounded"] = await _bounded(check(), 1.0)
            seen["plain_child"] = await asyncio.create_task(check())
            seen["context"] = context
        # The call's grant is gone once the foreground call ends.
        seen["bounded_after"] = await _bounded(check(), 1.0)

    await execute(g, hook)
    assert (seen["call"], seen["bounded"], seen["plain_child"], seen["bounded_after"]) == (
        True, True, False, False)
