"""Odin's zone-preview cases over the local owner API, not an HTTP route."""
from datetime import UTC, datetime

import pytest

from src.scheduler.scheduler import Scheduler
from tests.test_desktop_schedule_recovery import _freeze
from tests.test_desktop_schedule_recovery import graph as graph


@pytest.fixture
def preview(graph, monkeypatch):
    _, service, owner, _ = graph
    _freeze(monkeypatch, datetime(2026, 12, 30, tzinfo=UTC))

    async def validate(expression="0 9 * * *", **params):
        return await service.invoke("schedules.validate_cron", {
            "expression": expression, **params}, owner=owner)

    return validate


async def test_the_runs_are_on_the_clock_of_the_given_zone(preview):
    body = await preview(timezone="America/New_York")
    assert body["valid"] and len(body["next_runs"]) == 5
    assert [value[11:] for value in body["next_runs"]] == ["09:00:00-05:00"] * 5


@pytest.mark.parametrize("zone", [{}, {"timezone": None}, {"timezone": "UTC"}])
async def test_without_a_zone_the_clock_is_utc(preview, zone):
    body = await preview(**zone)
    assert [value[11:] for value in body["next_runs"]] == ["09:00:00+00:00"] * 5


@pytest.mark.parametrize("zone", ["Mars/Olympus", "", "../../etc/hostname", 5, ["UTC"]])
async def test_a_zone_that_create_refuses_is_refused_here(preview, zone):
    with pytest.raises(ValueError):
        Scheduler._validate_timezone(zone)
    with pytest.raises(ValueError, match="Unknown time zone|timezone must be"):
        await preview(timezone=zone)


@pytest.mark.parametrize("zone", [{}, {"timezone": "America/New_York"}])
@pytest.mark.parametrize("expression", ["0 0 30 2 *", "0 0 31 4,6 *", "0 0 1 1 * 0 2020"])
async def test_an_expression_that_never_runs_is_said_so(preview, expression, zone):
    assert await preview(expression, **zone) == {"valid": False, "next_runs": []}


async def test_an_expression_that_ends_lists_what_is_left(preview):
    assert await preview("0 0 1 1 * 0 2027,2028") == {"valid": True, "next_runs": [
        "2027-01-01T00:00:00+00:00", "2028-01-01T00:00:00+00:00"]}
