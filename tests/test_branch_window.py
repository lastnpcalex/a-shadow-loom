"""Long threads: one recursive walk, and a window that keeps the visible end."""

from exo.core import database as db


async def _chain(count: int, label: str = "Branch window"):
    conv = await db.create_conversation(label)
    parent = None
    messages = []
    for index in range(count):
        message = await db.add_message(conv["id"], "user", f"message {index}", parent_id=parent)
        messages.append(message)
        parent = message["id"]
    return conv, messages


async def test_branch_walk_returns_root_to_leaf_in_order(tmp_database):
    conv, messages = await _chain(24)
    branch = await db.get_branch_to_root(messages[-1]["id"])
    assert [m["id"] for m in branch] == [m["id"] for m in messages]
    assert [m["content"] for m in branch] == [f"message {i}" for i in range(24)]
    assert branch[0]["parent_id"] is None


async def test_tail_window_returns_the_newest_messages_still_root_to_leaf(tmp_database):
    conv, messages = await _chain(40)
    branch = await db.get_branch_to_root(messages[-1]["id"], tail=10)
    assert [m["id"] for m in branch] == [m["id"] for m in messages[-10:]]
    assert branch[-1]["id"] == messages[-1]["id"], "the window must end at the leaf"
    assert await db.count_branch_to_root(messages[-1]["id"]) == 40


async def test_tail_larger_than_branch_returns_everything(tmp_database):
    conv, messages = await _chain(5)
    branch = await db.get_branch_to_root(messages[-1]["id"], tail=50)
    assert [m["id"] for m in branch] == [m["id"] for m in messages]
    assert await db.count_branch_to_root(messages[-1]["id"]) == 5


async def test_branch_walk_costs_one_query_not_one_per_message(tmp_database, monkeypatch):
    """The old walk issued a SELECT per ancestor; a 40-message thread cost 40."""
    conv, messages = await _chain(40)
    calls = []
    connection = await db.get_db()
    original = connection.execute_fetchall

    async def counted(sql, *args, **kwargs):
        calls.append(sql)
        return await original(sql, *args, **kwargs)

    monkeypatch.setattr(connection, "execute_fetchall", counted)
    branch = await db.get_branch_to_root(messages[-1]["id"])
    assert len(branch) == 40
    assert len(calls) == 1, f"expected one recursive query, saw {len(calls)}"


async def test_branch_survives_a_corrupted_parent_cycle(tmp_database):
    conv, messages = await _chain(3)
    connection = await db.get_db()
    await connection.execute(
        "UPDATE messages SET parent_id = ? WHERE id = ?", (messages[-1]["id"], messages[0]["id"])
    )
    await connection.commit()
    branch = await db.get_branch_to_root(messages[-1]["id"])
    assert branch, "a cycle must return a bounded branch, not hang"
    assert len(branch) <= 10001


async def test_before_pages_the_older_slice_in_root_to_leaf_order(tmp_database):
    conv, messages = await _chain(40)
    branch = await db.get_branch_to_root(messages[-1]["id"], tail=5, before=messages[20]["id"])
    assert [m["id"] for m in branch] == [m["id"] for m in messages[15:20]]
    assert messages[20]["id"] not in [m["id"] for m in branch]


async def test_before_at_the_root_returns_nothing_older(tmp_database):
    conv, messages = await _chain(12)
    branch = await db.get_branch_to_root(messages[-1]["id"], tail=5, before=messages[0]["id"])
    assert branch == []


async def test_branch_depth_is_none_for_a_message_off_the_path(tmp_database):
    conv, messages = await _chain(4)
    sibling = await db.add_message(conv["id"], "user", "sibling", parent_id=messages[1]["id"])
    assert await db.get_branch_depth(messages[-1]["id"], messages[1]["id"]) == 2
    assert await db.get_branch_depth(messages[-1]["id"], sibling["id"]) is None


async def test_branch_route_before_reports_truncated_at_the_boundary(tmp_database, client):
    conv, messages = await _chain(12)
    url = f"/api/conversations/{conv['id']}/branch/{messages[-1]['id']}"

    middle = (await client.get(url, params={"tail": 4, "before": messages[8]["id"], "meta": 1})).json()
    assert [m["id"] for m in middle["messages"]] == [m["id"] for m in messages[4:8]]
    assert middle["total"] == 12
    assert middle["truncated"] is True, "messages 0-3 are still older than the window"

    edge = (await client.get(url, params={"tail": 4, "before": messages[4]["id"], "meta": 1})).json()
    assert [m["id"] for m in edge["messages"]] == [m["id"] for m in messages[0:4]]
    assert edge["truncated"] is False, "the window reaches the root"


async def test_branch_route_before_at_the_root_is_empty_and_not_truncated(tmp_database, client):
    conv, messages = await _chain(6)
    url = f"/api/conversations/{conv['id']}/branch/{messages[-1]['id']}"
    response = await client.get(url, params={"tail": 3, "before": messages[0]["id"], "meta": 1})
    assert response.status_code == 200
    assert response.json() == {"messages": [], "total": 6, "truncated": False}


async def test_branch_route_before_off_the_path_is_404(tmp_database, client):
    conv, messages = await _chain(4)
    sibling = await db.add_message(conv["id"], "user", "sibling", parent_id=messages[1]["id"])
    url = f"/api/conversations/{conv['id']}/branch/{messages[-1]['id']}"
    response = await client.get(url, params={"tail": 2, "before": sibling["id"]})
    assert response.status_code == 404


async def test_branch_route_pages_back_from_the_oldest_held_message(tmp_database, client):
    # The client pages with the oldest message it holds as both leaf and cursor.
    conv, messages = await _chain(12)
    oldest = messages[7]["id"]
    url = f"/api/conversations/{conv['id']}/branch/{oldest}"
    body = (await client.get(url, params={"tail": 4, "before": oldest, "meta": 1})).json()
    assert [m["id"] for m in body["messages"]] == [m["id"] for m in messages[3:7]]
    assert body["truncated"] is True
    single = (await client.get(url, params={"tail": 1, "meta": 1})).json()
    assert [m["id"] for m in single["messages"]] == [oldest]


async def test_branch_route_without_before_is_unchanged(tmp_database, client):
    conv, messages = await _chain(12)
    url = f"/api/conversations/{conv['id']}/branch/{messages[-1]['id']}"
    body = (await client.get(url, params={"tail": 4, "meta": 1})).json()
    assert [m["id"] for m in body["messages"]] == [m["id"] for m in messages[-4:]]
    assert body == {"messages": body["messages"], "total": 12, "truncated": True}
    headers = (await client.get(url, params={"tail": 4})).headers
    assert headers["X-Loom-Branch-Total"] == "12"
    assert headers["X-Loom-Branch-Truncated"] == "true"
