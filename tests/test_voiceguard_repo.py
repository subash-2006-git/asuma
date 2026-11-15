import asyncio

from tempvoice.db import Database
from voiceguard.repo import MEMBER, ROLE, Repository

G1, G2 = 111, 222


def run(coro_fn, tmp_path):
    async def go():
        db = Database(str(tmp_path / "t.db"))
        await db.connect()
        try:
            await coro_fn(Repository(db))
        finally:
            await db.close()
    asyncio.run(go())


def test_admins_unique_scoped_and_removable(tmp_path):
    async def t(repo):
        assert await repo.add_admin(G1, 5, added_by=1) is True
        assert await repo.add_admin(G1, 5, added_by=1) is False        # duplicate rejected
        assert await repo.is_admin(G1, 5) and not await repo.is_admin(G2, 5)  # guild scoped
        assert await repo.list_admins(G1) == [5]
        assert await repo.remove_admin(G1, 5) is True
        assert await repo.remove_admin(G1, 5) is False
        assert await repo.list_admins(G1) == []
    run(t, tmp_path)


def test_exclusions_member_and_role_scoped(tmp_path):
    async def t(repo):
        assert await repo.add_exclusion(G1, 7, MEMBER, 1) is True
        assert await repo.add_exclusion(G1, 7, MEMBER, 1) is False
        assert await repo.add_exclusion(G1, 7, ROLE, 1) is True       # same id, different type is allowed
        assert await repo.add_exclusion(G1, 9, ROLE, 1) is True
        assert await repo.get_exclusions(G1) == ({7}, {7, 9})
        assert await repo.get_exclusions(G2) == (set(), set())
        assert await repo.remove_exclusion(G1, 7, MEMBER) is True
        assert await repo.get_exclusions(G1) == (set(), {7, 9})
    run(t, tmp_path)


def test_log_action_and_persistence_across_reconnect(tmp_path):
    async def go():
        path = str(tmp_path / "p.db")
        db = Database(path); await db.connect()
        repo = Repository(db)
        await repo.add_admin(G1, 5, 1)
        await repo.log_action(G1, 1, "Server Mute", 15, 12, 1)
        await db.close()
        db = Database(path); await db.connect()                        # simulated restart
        repo = Repository(db)
        assert await repo.is_admin(G1, 5)
        rows = await db.b.fetch("SELECT action, target_count, success_count, failure_count FROM moderation_logs")
        assert rows == [{"action": "Server Mute", "target_count": 15, "success_count": 12, "failure_count": 1}]
        await db.close()
    asyncio.run(go())
