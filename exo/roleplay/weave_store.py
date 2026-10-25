"""Versioned, source-bound RP memory; writes are atomic with the finished prose."""
import hashlib
import json
import re

from exo.core import database as db
from exo.context.context_checkpoints import _branch
from exo.context.continuity_engine import BranchSnapshot, canonical, fingerprint


def entity_id(schema, label):
    return "card_" + hashlib.sha256((schema + "\0" + label).encode()).hexdigest()[:16]


async def _state(connection, snapshot):
    rows = await connection.execute_fetchall(
        "SELECT * FROM state_cards WHERE conversation_id=? ORDER BY id", (snapshot.conversation_id,))
    entities, pinned = {}, set()
    for row in rows:
        eid = entity_id(row["schema_id"], row["label"])
        data = json.loads(row["data"])
        entities[eid] = {"id": eid, "name": row["label"], "kind": row["schema_id"],
                         "facts": {}, "beliefs": {}, "intentions": {}, "attempts": {}}
        for key, value in data.items():
            entities[eid]["facts"][key] = {"value": value, "source_ids": [],
                "known_by": [eid] if key == "secrets" else [], "pinned": bool(row["is_readonly"])}
            if row["is_readonly"]:
                pinned.add((eid, "facts", key))
    events = await connection.execute_fetchall(
        "SELECT * FROM weave_state_events WHERE conversation_id=?", (snapshot.conversation_id,))
    indexed = {r["message_id"]: r for r in events}
    valid = []
    prefix = []
    legacy_rows = await connection.execute_fetchall(
        "SELECT id,state_deltas FROM messages WHERE conversation_id=? AND state_deltas IS NOT NULL",
        (snapshot.conversation_id,))
    legacy = {r["id"]: json.loads(r["state_deltas"]) for r in legacy_rows}
    # Legacy imports are projected, never migrated or overwritten.
    for message in snapshot.messages:
        prefix.append(message)
        for delta in legacy.get(message["id"], []):
            eid = entity_id(delta["schema_id"], delta["label"])
            entities.setdefault(eid, {"id": eid, "name": delta["label"], "kind": delta["schema_id"],
                                      "facts": {}, "beliefs": {}, "intentions": {}, "attempts": {}})
            key = delta["field"]
            if (eid, "facts", key) not in pinned:
                entities[eid]["facts"][key] = {"value": delta["value"], "source_ids": [message["id"]],
                                               "known_by": [eid] if key == "secrets" else []}
        row = indexed.get(message["id"])
        if not row or row["prefix_fingerprint"] != fingerprint(prefix):
            continue
        changes = json.loads(row["payload"])
        valid.append((row["message_id"], row["payload"]))
        for change in changes:
            eid = change["entity_id"]
            entities.setdefault(eid, {"id": eid, "name": change.get("name", eid), "kind": "story",
                                      "facts": {}, "beliefs": {}, "intentions": {}, "attempts": {}})
            key = (eid, change["category"], change["field"])
            if key in pinned and not change.get("pinned"):
                continue
            entities[eid][change["category"]][change["field"]] = change
            if change.get("pinned"):
                pinned.add(key)
    revision = hashlib.sha256(canonical([list(map(dict, rows)), valid]).encode()).hexdigest()
    return {"revision": revision, "entities": entities, "source_ids": [m["id"] for m in snapshot.messages]}


async def state(snapshot):
    return await _state(await db.get_db(), snapshot)


def visible(world, viewpoint=None, max_chars=6500):
    """Secret-bearing fields are hidden unless the fixed viewpoint knows them."""
    result = []
    viewers = set(viewpoint) if isinstance(viewpoint, (set, list, tuple)) else {viewpoint}
    for entity in world["entities"].values():
        entry = {"id": entity["id"], "name": entity["name"]}
        for category in ("facts", "beliefs", "intentions", "attempts"):
            entry[category] = {}
            for key, val in entity[category].items():
                if val.get("known_by") and not viewers.intersection(val["known_by"]):
                    continue
                entry[category][key] = val
                if len(canonical(result + [entry])) > max_chars:
                    del entry[category][key]
        # Never cut JSON in the middle of a value.
        if len(canonical(result + [entry])) <= max_chars:
            result.append(entry)
    return {"revision": world["revision"], "entities": result,
            "omitted_entities": len(world["entities"]) - len(result)}


def validate_changes(changes, world, settings, allowed_sources, *, human=False):
    if not isinstance(changes, list) or len(changes) > 16:
        raise ValueError("At most 16 changes may be recorded per turn")
    result, seen = [], set()
    controllers = {c["id"]: c["controller"] for c in settings.get("cast", [])}
    for eid, entity in world["entities"].items():
        for character in settings.get("cast", []):
            if entity["name"].casefold() in {n.casefold() for n in [character["name"]] + character.get("aliases", [])}:
                controllers[eid] = character["controller"]
    for item in changes:
        if not isinstance(item, dict) or set(item) - {"entity_id", "name", "category", "field", "value", "source_ids", "known_by", "evidence", "pinned"}:
            raise ValueError("Unknown state field")
        eid, field = item.get("entity_id"), item.get("field")
        category = item.get("category")
        if (not isinstance(eid, str) or not re.fullmatch(r"[\w-]{1,64}", eid)
                or not isinstance(field, str) or not re.fullmatch(r"[\w-]{1,64}", field)
                or category not in {"facts", "beliefs", "intentions", "attempts"}
                or not isinstance(item.get("value"), str) or len(item["value"]) > 1200):
            raise ValueError("Invalid state change")
        if not human and controllers.get(eid) == "human":
            raise ValueError("Only the human may change their controlled character's state")
        if not human and any(c["controller"] == "human" and item.get("name", "").casefold() in
                             {n.casefold() for n in [c["name"]] + c.get("aliases", [])}
                             for c in settings.get("cast", [])):
            raise ValueError("A new id cannot bypass human character ownership")
        if not human and item.get("pinned"):
            raise ValueError("Only the human may pin corrections")
        if eid not in world["entities"] and eid not in controllers and not item.get("name"):
            raise ValueError("New entities require a name")
        if not isinstance(item.get("name", ""), str) or len(item.get("name", "")) > 120:
            raise ValueError("Invalid entity name")
        sources = item.get("source_ids", [])
        if (not isinstance(sources, list) or not sources or len(sources) > 8
                or any(type(s) is not int or s not in allowed_sources for s in sources)):
            raise ValueError("Source messages must belong to this exact branch")
        known = item.get("known_by", [])
        if (not isinstance(known, list) or len(known) > 24
                or any(not isinstance(s, str) or s not in (set(world["entities"]) | set(controllers) | {eid}) for s in known)):
            raise ValueError("Unknown knowledge owner")
        if category != "facts" and not known:
            raise ValueError("Beliefs, intentions and attempts require explicit knowledge owners")
        key = (eid, category, field)
        if key in seen:
            raise ValueError("Duplicate state operation")
        seen.add(key)
        result.append(dict(item, source_ids=sources, known_by=known, pinned=bool(item.get("pinned", False))))
    return result


async def finalize(snapshot, expected_revision, draft_id, content, changes, settings, metadata, **fields):
    """No side effect occurs until prose and all deltas can commit together."""
    async with db.write_transaction() as connection:
        live = await _branch(connection, snapshot.messages[-1]["id"])
        if fingerprint(live.messages) != fingerprint(snapshot.messages):
            raise ValueError("Story changed during generation; memory was not committed")
        world = await _state(connection, live)
        if world["revision"] != expected_revision:
            raise ValueError("Memory changed during generation; regenerate against the correction")
        if "source_settings" in metadata:
            convs = await connection.execute_fetchall("SELECT * FROM conversations WHERE id=?", (snapshot.conversation_id,))
            if any(dict(convs[0]).get(k) != v for k, v in metadata["source_settings"].items()):
                raise ValueError("Roleplay settings changed before commit")
        drafts = await connection.execute_fetchall("SELECT * FROM messages WHERE id=?", (draft_id,))
        if (not drafts or drafts[0]["conversation_id"] != snapshot.conversation_id
                or drafts[0]["parent_id"] != snapshot.messages[-1]["id"]
                or drafts[0]["role"] != "assistant"
                or drafts[0]["turn_lifecycle_state"] in {"cancelled", "user_stopped", "failed"}):
            raise ValueError("Draft is no longer eligible to commit")
        existing = await connection.execute_fetchall("SELECT * FROM weave_state_events WHERE message_id=?", (draft_id,))
        if existing:
            raise ValueError("This turn has already committed")
        # Changes may cite only the turn's input, or earlier exact source messages.
        changes = validate_changes(changes, world, settings, set(world["source_ids"]) | {0})
        for change in changes:
            evidence = change.get("evidence")
            source_text = "\n".join(m["content"] for m in snapshot.messages if m["id"] in change["source_ids"])
            if 0 in change["source_ids"]:
                source_text += "\n" + content
            if not evidence or not isinstance(evidence, str) or len(evidence) > 500 or evidence not in source_text:
                raise ValueError("Memory changes require an exact quote from their source messages")
            change["source_ids"] = [draft_id if source == 0 else source for source in change["source_ids"]]
        await connection.execute("""UPDATE messages SET content=?, token_estimate=?, content_blocks=?,
            turn_input_tokens=?, turn_output_tokens=?, cc_model_used=?, generation_ms=?, generation_metadata=? WHERE id=?""",
            (content, len(content) // 3, fields.get("content_blocks"), fields.get("turn_input_tokens", 0),
             fields.get("turn_output_tokens", 0), fields.get("cc_model_used"), fields.get("generation_ms"),
             canonical(metadata), draft_id))
        final = await _branch(connection, draft_id)
        await connection.execute("INSERT INTO weave_state_events VALUES (?, ?, ?, ?, 1)",
                                 (draft_id, snapshot.conversation_id, fingerprint(final.messages), canonical(changes)))


async def correct(snapshot, revision, changes, settings):
    """Human corrections are attached to a chosen branch anchor and pinned."""
    async with db.write_transaction() as connection:
        live = await _branch(connection, snapshot.messages[-1]["id"])
        if fingerprint(live.messages) != fingerprint(snapshot.messages):
            raise ValueError("Story changed")
        world = await _state(connection, live)
        if world["revision"] != revision:
            raise ValueError("Memory changed; refresh before correcting it")
        changes = validate_changes([dict(c, pinned=True) for c in changes], world, settings,
                                   set(world["source_ids"]), human=True)
        rows = await connection.execute_fetchall("SELECT payload FROM weave_state_events WHERE message_id=?", (live.messages[-1]["id"],))
        previous = json.loads(rows[0]["payload"]) if rows else []
        await connection.execute("INSERT OR REPLACE INTO weave_state_events VALUES (?, ?, ?, ?, 1)",
            (live.messages[-1]["id"], live.conversation_id, fingerprint(live.messages), canonical(previous + changes)))


async def copy_fork_state(old_conv, new_conv, id_map):
    if not id_map:
        return
    async with db.write_transaction() as connection:
        cards = await connection.execute_fetchall("SELECT * FROM state_cards WHERE conversation_id=?", (old_conv,))
        for card in cards:
            await connection.execute("""INSERT OR IGNORE INTO state_cards
                (conversation_id,schema_id,label,data,is_readonly,updated_at) VALUES (?,?,?,?,?,?)""",
                (new_conv, card["schema_id"], card["label"], card["data"], card["is_readonly"], card["updated_at"]))
        rows = await connection.execute_fetchall("SELECT * FROM weave_state_events WHERE conversation_id=?", (old_conv,))
        for row in rows:
            if row["message_id"] not in id_map:
                continue
            old = await _branch(connection, row["message_id"])
            if fingerprint(old.messages) != row["prefix_fingerprint"]:
                continue
            changes = json.loads(row["payload"])
            for change in changes:
                change["source_ids"] = [id_map[s] for s in change["source_ids"] if s in id_map]
            new = await _branch(connection, id_map[row["message_id"]])
            await connection.execute("INSERT INTO weave_state_events VALUES (?,?,?,?,1)",
                (id_map[row["message_id"]], new_conv, fingerprint(new.messages), canonical(changes)))
