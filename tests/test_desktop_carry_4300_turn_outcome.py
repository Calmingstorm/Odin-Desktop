"""Odin 4.27.0's turn-end pause through Desktop's request binding (real admission).

Odin's tool loop reports how a turn ended: completed pauses an X11 task for the
next visual request, cancelled or failed stops it. Desktop's binding passes that
verdict to the controller, and its request backstop (leave_request) keeps a task
only for a turn that reported a clean end. Every native edge is a stub.
"""

from unittest.mock import call

import pytest

from tests.test_desktop_computer_binding import execute
from tests.test_desktop_computer_binding import graph as binding_graph

graph = binding_graph  # the real request admission and binding, every native edge stubbed


def finish_calls(g):
    return [(c.args, c.kwargs) for c in g.controller.finish_turn.await_args_list]


@pytest.mark.asyncio
async def test_completed_turn_pauses_and_the_backstop_keeps_the_pause(graph):
    g = graph
    seen = {}

    async def hook(message, turn):
        seen["context"] = g.computer._context(turn)
        await g.computer.finish_turn(turn)

    await execute(g, hook)
    context = seen["context"]
    # Both the tool loop's report and the backstop ask for the turn-end pause.
    assert g.controller.finish_turn.await_args_list == [call(context), call(context)]


@pytest.mark.asyncio
async def test_cancelled_turn_stops_and_the_backstop_stops_again(graph):
    g = graph
    seen = {}

    async def hook(message, turn):
        seen["context"] = g.computer._context(turn)
        await g.computer.finish_turn(turn, completed=False)

    await execute(g, hook)
    context = seen["context"]
    assert finish_calls(g) == [((context,), {"completed": False}),
                               ((context,), {"completed": False})]


@pytest.mark.asyncio
async def test_a_cancellation_is_final_even_if_a_clean_end_is_reported_after(graph):
    g = graph
    seen = {}

    async def hook(message, turn):
        seen["context"] = g.computer._context(turn)
        await g.computer.finish_turn(turn, completed=False)
        await g.computer.finish_turn(turn, completed=True)

    await execute(g, hook)
    context = seen["context"]
    assert finish_calls(g) == [((context,), {"completed": False})] * 3


@pytest.mark.asyncio
async def test_a_request_that_never_reported_stops_whatever_it_holds(graph):
    g = graph
    seen = {}

    async def hook(message, turn):
        seen["context"] = g.computer._context(turn)

    await execute(g, hook)
    assert finish_calls(g) == [((seen["context"],), {"completed": False})]


@pytest.mark.asyncio
async def test_a_failed_request_stops_without_a_report(graph):
    g = graph
    seen = {}

    async def hook(message, turn):
        seen["context"] = g.computer._context(turn)
        raise RuntimeError("the turn failed before its report")

    with pytest.raises(RuntimeError, match="before its report"):
        await execute(g, hook)
    assert finish_calls(g) == [((seen["context"],), {"completed": False})]


@pytest.mark.asyncio
async def test_each_request_starts_without_a_verdict(graph):
    g = graph
    contexts = []

    async def completes(message, turn):
        contexts.append(g.computer._context(turn))
        await g.computer.finish_turn(turn)

    async def silent(message, turn):
        contexts.append(g.computer._context(turn))

    await execute(g, completes, sid="one")
    await execute(g, silent, sid="two")
    first, second = contexts
    assert first is not second
    assert finish_calls(g) == [((first,), {}), ((first,), {}),
                               ((second,), {"completed": False})]
