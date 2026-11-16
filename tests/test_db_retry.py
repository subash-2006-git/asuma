import asyncio

import asyncpg
import pytest

from tempvoice.db import _PostgresBackend


class FakePool:
    expired = 0

    async def expire_connections(self):
        FakePool.expired += 1


def backend():
    b = _PostgresBackend("postgresql://x")
    b.pool = FakePool()
    return b


def flaky(failures, exc):
    state = {"calls": 0}

    async def fn():
        state["calls"] += 1
        if state["calls"] <= failures:
            raise exc
        return "ok"
    return fn, state


@pytest.mark.parametrize("exc", [asyncio.TimeoutError(), asyncpg.ConnectionDoesNotExistError("closed"),
                                 asyncpg.InterfaceError("pool closed"), ConnectionResetError()])
def test_recovers_from_dead_connection(exc):
    fn, state = flaky(2, exc)
    assert asyncio.run(backend()._retry(fn)) == "ok"
    assert state["calls"] == 3


def test_gives_up_after_three_attempts_and_non_connection_errors_are_not_retried():
    fn, state = flaky(5, asyncio.TimeoutError())
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(backend()._retry(fn))
    assert state["calls"] == 3

    fn, state = flaky(5, asyncpg.UniqueViolationError("dup"))   # real SQL error: fail fast
    with pytest.raises(asyncpg.UniqueViolationError):
        asyncio.run(backend()._retry(fn))
    assert state["calls"] == 1
