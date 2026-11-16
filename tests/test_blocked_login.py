import asyncio
import types

import discord
import pytest

import main


def http_error(status):
    resp = types.SimpleNamespace(status=status, reason="x")
    return discord.HTTPException(resp, "blocked")


def run_start(monkeypatch, failures):
    sleeps, calls = [], {"n": 0}

    async def fake_client_start(self, token, *, reconnect=True):
        calls["n"] += 1
        if calls["n"] <= len(failures):
            raise failures[calls["n"] - 1]

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(discord.Client, "start", fake_client_start)
    monkeypatch.setattr(main.asyncio, "sleep", fake_sleep)
    monkeypatch.delenv("PORT", raising=False)

    async def go():
        bot = main.TempVoiceBot()
        await bot.start("token")
        return bot
    bot = asyncio.run(go())
    return bot, calls["n"], sleeps


def test_429_is_retried_with_growing_delay_instead_of_crashing(monkeypatch):
    bot, calls, sleeps = run_start(monkeypatch, [http_error(429), http_error(429), http_error(429)])
    assert calls == 4                                   # three blocked attempts, then success
    assert sleeps == [120, 240, 480]
    assert bot.state == "starting"


def test_backoff_is_capped(monkeypatch):
    _, _, sleeps = run_start(monkeypatch, [http_error(429)] * 7)
    assert sleeps == [120, 240, 480, 960, 1800, 1800, 1800]


def test_other_http_errors_still_fail_fast(monkeypatch):
    with pytest.raises(discord.HTTPException):
        run_start(monkeypatch, [http_error(401)])
