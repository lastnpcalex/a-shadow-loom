"""Real SQLite contention regressions, confined to the per-test database."""

import asyncio

import pytest

from exo.core import database as db


async def test_message_save_succeeds_while_shared_reader_has_old_wal_snapshot():
    conv = await db.create_conversation("contention")
    first = await db.add_message(conv["id"], "user", "first")
    await db.add_message(conv["id"], "user", "second", parent_id=first["id"])
    shared = await db.get_db()
    async with shared.execute("SELECT * FROM messages ORDER BY id") as reader:
        assert await reader.fetchone() is not None
        # A concurrent committed write makes the shared reader's snapshot stale.
        async with db.write_transaction() as writer:
            await writer.execute("UPDATE conversations SET title='changed' WHERE id=?", (conv["id"],))
        await db.update_message_content(first["id"], content="preserved final content")
    assert (await db.get_message(first["id"]))["content"] == "preserved final content"


async def test_concurrent_open_publishes_only_one_fully_configured_connection(monkeypatch):
    await db.close_db()
    connect = db.aiosqlite.connect
    gate = asyncio.Event()
    opened = []

    async def delayed_connect(*args, **kwargs):
        await gate.wait()
        connection = await connect(*args, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(db.aiosqlite, "connect", delayed_connect)
    tasks = [asyncio.create_task(db.get_db()) for _ in range(8)]
    await asyncio.sleep(0.05)
    gate.set()
    try:
        connections = await asyncio.gather(*tasks)
        assert len(opened) == 1
        assert all(connection is connections[0] for connection in connections)
        assert connections[0].isolation_level is None
        assert (await connections[0].execute_fetchall("PRAGMA foreign_keys"))[0][0] == 1
    finally:
        await db.close_db()
        for connection in opened:
            await connection.close()


async def test_cancel_can_discard_context_while_shared_reader_has_stale_snapshot():
    conv = await db.create_conversation('cancel contention')
    draft = await db.add_message(conv['id'], 'assistant', 'partial')
    await db.add_message(conv['id'], 'user', 'continuation', parent_id=draft['id'])
    await db.update_message_content(draft['id'], cc_session_id='fixture-session', content_blocks='[]')
    shared = await db.get_db()
    async with shared.execute('SELECT * FROM messages ORDER BY id') as reader:
        assert await reader.fetchone()
        async with db.write_transaction() as writer:
            await writer.execute('UPDATE conversations SET title=? WHERE id=?', ('changed', conv['id']))
        await db.discard_message_partial_context(draft['id'])
    saved = await db.get_message(draft['id'])
    assert saved['turn_lifecycle_state'] == 'cancelled'
    assert saved['cc_session_id'] is None and saved['content_blocks'] is None
