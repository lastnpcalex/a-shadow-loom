"""Instance-owned media preferences and jobs in Loom's existing WAL database.

All multi-statement writes use database.write_transaction; lease fencing and
events are committed together. Authorization belongs to MediaService.
"""
from __future__ import annotations

import json
import time
import uuid

from exo.core.media_contract import MediaError

SCHEMA = """
CREATE TABLE IF NOT EXISTS media_pins (
    scope TEXT NOT NULL, name TEXT NOT NULL, revision INTEGER NOT NULL,
    body TEXT NOT NULL, PRIMARY KEY(scope, name)
);
CREATE TABLE IF NOT EXISTS media_capabilities (
    backend TEXT NOT NULL, model TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(backend, model)
);
CREATE TABLE IF NOT EXISTS media_assets (
    asset_id TEXT PRIMARY KEY, conversation_id INTEGER NOT NULL
      REFERENCES conversations(id) ON DELETE CASCADE,
    workspace_key TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS media_jobs (
    job_id TEXT PRIMARY KEY, conversation_id INTEGER NOT NULL
      REFERENCES conversations(id) ON DELETE CASCADE,
    workspace_key TEXT NOT NULL, idempotency_key TEXT NOT NULL,
    input_digest TEXT NOT NULL, state TEXT NOT NULL,
    fence INTEGER NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0,
    body TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
    UNIQUE(conversation_id, workspace_key, idempotency_key)
);
CREATE INDEX IF NOT EXISTS media_jobs_dispatch ON media_jobs(state, lease_until);
CREATE TABLE IF NOT EXISTS media_events (
    job_id TEXT NOT NULL REFERENCES media_jobs(job_id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(job_id, sequence)
);
"""


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def unpack(row):
    if row is None:
        return None
    value = json.loads(row["body"])
    for key in ("state", "fence", "lease_until", "created_at", "updated_at"):
        if key in row.keys():
            value[key] = row[key]
    return value


class MediaStore:
    def __init__(self, database):
        self.db = database

    async def pins(self, workspace_key):
        rows = await (await self.db.get_db()).execute_fetchall(
            "SELECT * FROM media_pins WHERE scope IN ('global', ?) AND COALESCE(json_extract(body,'$.deleted'),0)=0", (workspace_key,))
        return [unpack(row) for row in rows]

    async def save_pin(self, scope, name, body, revision):
        async with self.db.write_transaction() as conn:
            now = time.time()
            rows = await conn.execute_fetchall(
                "SELECT * FROM media_pins WHERE scope=? AND name=?", (scope, name))
            current = unpack(rows[0]) if rows else None
            creating = revision == 0 and (current is None or current.get("deleted"))
            if creating:
                count = await conn.execute_fetchall("SELECT COUNT(*) FROM media_pins WHERE scope=? AND COALESCE(json_extract(body,'$.deleted'),0)=0", (scope,))
                if count[0][0] >= 100:
                    raise MediaError("invalid_request", "At most 100 media pins are allowed in each scope")
            if not creating and ((current or {}).get("deleted") or (current or {}).get("revision", 0) != revision):
                raise MediaError("invalid_request", "Pin revision conflict; reload before editing", status=409)
            next_revision = (current or {}).get("revision", 0) + 1
            saved = {**body, "pin_id": (current or {}).get("pin_id") if not creating else "media_pin_" + uuid.uuid4().hex,
                     "scope": "global" if scope == "global" else "workspace", "name": name,
                     "revision": next_revision, "created_at": (current or {}).get("created_at", now) if not creating else now,
                     "updated_at": now}
            await conn.execute("INSERT INTO media_pins VALUES (?, ?, ?, ?) ON CONFLICT(scope, name)"
                               " DO UPDATE SET revision=excluded.revision, body=excluded.body",
                               (scope, name, next_revision, dump(saved)))
            return saved

    async def delete_pin(self, scope, name, revision):
        async with self.db.write_transaction() as conn:
            cursor = await conn.execute("UPDATE media_pins SET revision=revision+1,"
                                        "body=json_set(body,'$.deleted',json('true'),'$.revision',revision+1)"
                                        " WHERE scope=? AND name=? AND revision=? AND COALESCE(json_extract(body,'$.deleted'),0)=0",
                                        (scope, name, revision))
            if cursor.rowcount != 1:
                raise MediaError("invalid_request", "Pin revision conflict or pin unavailable", status=409)
        return {"deleted": True}

    async def capabilities(self):
        rows = await (await self.db.get_db()).execute_fetchall("SELECT body FROM media_capabilities")
        return [unpack(row) for row in rows]

    async def save_capability(self, document):
        async with self.db.write_transaction() as conn:
            await conn.execute("INSERT INTO media_capabilities VALUES (?, ?, ?)"
                               " ON CONFLICT(backend, model) DO UPDATE SET body=excluded.body",
                               (document["backend"], document["model"], dump(document)))

    async def asset(self, asset_id, ctx):
        rows = await (await self.db.get_db()).execute_fetchall(
            "SELECT body FROM media_assets WHERE asset_id=? AND conversation_id=? AND workspace_key=?",
            (asset_id, ctx.conversation_id, ctx.workspace_key))
        return unpack(rows[0]) if rows else None

    async def save_asset(self, ctx, body):
        async with self.db.write_transaction() as conn:
            await conn.execute("INSERT INTO media_assets VALUES (?, ?, ?, ?)",
                               (body["asset_id"], ctx.conversation_id, ctx.workspace_key, dump(body)))
        return body

    async def duplicate(self, ctx, key):
        rows = await (await self.db.get_db()).execute_fetchall(
            "SELECT * FROM media_jobs WHERE conversation_id=? AND workspace_key=? AND idempotency_key=?",
            (ctx.conversation_id, ctx.workspace_key, key))
        if not rows:
            return None
        return {**unpack(rows[0]), "_input_digest": rows[0]["input_digest"]}

    async def admit(self, ctx, body, input_digest, authorize_existing):
        async with self.db.write_transaction() as conn:
            rows = await conn.execute_fetchall(
                "SELECT * FROM media_jobs WHERE conversation_id=? AND workspace_key=? AND idempotency_key=?",
                (ctx.conversation_id, ctx.workspace_key, body["idempotency_key"]))
            if rows:
                await authorize_existing(unpack(rows[0]))
                if rows[0]["input_digest"] != input_digest:
                    raise MediaError("invalid_request", "Idempotency key conflict", status=409)
                return unpack(rows[0])
            now = time.time()
            await conn.execute("INSERT INTO media_jobs(job_id,conversation_id,workspace_key,idempotency_key,"
                               "input_digest,state,body,created_at,updated_at) VALUES(?,?,?,?,?,'queued',?,?,?)",
                               (body["job_id"], ctx.conversation_id, ctx.workspace_key, body["idempotency_key"],
                                input_digest, dump(body), now, now))
            await self._event(conn, body["job_id"], {"state": "queued", "at": now})
        return await self.job(body["job_id"])

    async def job(self, job_id):
        rows = await (await self.db.get_db()).execute_fetchall("SELECT * FROM media_jobs WHERE job_id=?", (job_id,))
        return unpack(rows[0]) if rows else None

    async def jobs(self, ctx, limit=50, offset=0):
        rows = await (await self.db.get_db()).execute_fetchall(
            "SELECT * FROM media_jobs WHERE conversation_id=? AND workspace_key=? ORDER BY created_at DESC,job_id LIMIT ? OFFSET ?",
            (ctx.conversation_id, ctx.workspace_key, limit, offset))
        return [unpack(row) for row in rows]

    async def events(self, job_id, after=0):
        rows = await (await self.db.get_db()).execute_fetchall(
            "SELECT sequence,body FROM media_events WHERE job_id=? AND sequence>? ORDER BY sequence LIMIT 100",
            (job_id, after))
        return [{"sequence": row["sequence"], **json.loads(row["body"])} for row in rows]

    async def pending_rejections(self, evidences, *, limit=25):
        if not evidences:
            return []
        by_json = {dump(evidence): status for status, evidence in evidences.items()}
        placeholders = ",".join("json(?)" for _ in by_json)
        rows = await (await self.db.get_db()).execute_fetchall(
            "SELECT job_id,state,json_extract(body,'$.error') AS err FROM media_jobs"
            " WHERE state IN ('failed','submission_unknown')"
            " AND json_extract(body,'$.selection.backend')='openrouter'"
            " AND json_extract(body,'$.submission_started')=1"
            " AND json_extract(body,'$.cost_status')='reserved'"
            " AND json_extract(body,'$.actual_cost_usd') IS NULL"
            " AND json_extract(body,'$.provider_id') IS NULL AND json_extract(body,'$.child_id') IS NULL"
            f" AND json_extract(body,'$.error') IN ({placeholders}) ORDER BY created_at LIMIT ?",
            (*by_json.keys(), limit))
        matched = []
        for row in rows:
            err = row["err"]
            key = dump(json.loads(err)) if isinstance(err, str) else None
            if key in by_json:
                matched.append((row["job_id"], row["state"], by_json[key]))
        return matched

    async def finish_rejection(self, job_id, state):
        # Correct legacy terminal records while preserving their event history.
        # This accounting repair never returns a job to the dispatch queue.
        from exo.runtime.media_state import rejection_repair
        target = state if state == "failed" else rejection_repair(state, True)
        if target == "none":
            return
        async with self.db.write_transaction() as conn:
            now = time.time()
            changed = await conn.execute(
                "UPDATE media_jobs SET state=?,updated_at=?,"
                "body=json_set(body,'$.cost_status','rejection_released')"
                " WHERE job_id=? AND state=? AND json_extract(body,'$.cost_status')='reserved'",
                (target, now, job_id, state))
            if changed.rowcount and target != state:
                await self._event(conn, job_id, {"state": target, "at": now})

    @staticmethod
    async def _event(conn, job_id, event):
        await conn.execute("INSERT INTO media_events SELECT ?,COALESCE(MAX(sequence),0)+1,? FROM media_events WHERE job_id=?",
                           (job_id, dump(event), job_id))

    async def claim(self, *, now=None, ttl=45):
        from exo.runtime.media_state import recovery_action
        now = time.time() if now is None else now
        async with self.db.write_transaction() as conn:
            rows = await conn.execute_fetchall(
                "SELECT * FROM media_jobs WHERE state IN ('queued','submitting','running','collecting','cancel_requested')"
                " AND lease_until<=? ORDER BY created_at LIMIT 1", (now,))
            if not rows:
                return None
            job = unpack(rows[0])
            # An expired lease after the submission boundary is not permission
            # to submit again. Known durable provider/child IDs are recoverable.
            if recovery_action(job["state"], bool(job.get("provider_id") or job.get("child_id"))) == "submission_unknown":
                job.update(error={"category": "submission_unknown", "message": "Worker lost after submission boundary; do not resubmit",
                                  "duplicate_risk": True, "retryable": False})
                await conn.execute("UPDATE media_jobs SET state='submission_unknown',fence=fence+1,body=?,updated_at=? WHERE job_id=?",
                                   (dump(job), now, job["job_id"]))
                await self._event(conn, job["job_id"], {"state": "submission_unknown", "at": now})
                return None
            await conn.execute("UPDATE media_jobs SET fence=fence+1,lease_until=? WHERE job_id=?",
                               (now + ttl, job["job_id"]))
            job.update(fence=job["fence"] + 1, lease_until=now + ttl)
            return job

    async def renew(self, job_id, fence, ttl=45):
        cursor = await (await self.db.get_db()).execute(
            "UPDATE media_jobs SET lease_until=? WHERE job_id=? AND fence=? AND lease_until>?",
            (time.time() + ttl, job_id, fence, time.time()))
        return cursor.rowcount == 1

    async def change(self, job_id, fence, state=None, **patch):
        from exo.runtime.media_state import transition_allowed, fenced_write
        async with self.db.write_transaction() as conn:
            rows = await conn.execute_fetchall("SELECT * FROM media_jobs WHERE job_id=? AND fence=? AND lease_until>?",
                                                (job_id, fence, time.time()))
            if not rows:
                raise MediaError("internal_error", "Media worker lease expired", status=409)
            job = unpack(rows[0])
            if not fenced_write(job["fence"], fence, job["lease_until"] > time.time()):
                raise MediaError("internal_error", "Media worker lease expired", status=409)
            target = state or job["state"]
            if target != job["state"] and not transition_allowed(job["state"], target):
                raise MediaError("internal_error", "Illegal media transition", status=409)
            job.update(patch)
            if target == "completed" and (not job.get("artifacts") or not all(a.get("verified") for a in job["artifacts"])):
                raise MediaError("collection_failed", "Completion requires verified artifacts")
            now = time.time()
            await conn.execute("UPDATE media_jobs SET state=?,body=?,updated_at=? WHERE job_id=? AND fence=?",
                               (target, dump(job), now, job_id, fence))
            if target != job["state"]:
                await self._event(conn, job_id, {"state": target, "at": now})
            job.update(state=target, updated_at=now)
            return job

    async def cancel(self, job_id):
        from exo.runtime.media_state import TERMINAL
        async with self.db.write_transaction() as conn:
            rows = await conn.execute_fetchall("SELECT * FROM media_jobs WHERE job_id=?", (job_id,))
            job = unpack(rows[0])
            if job["state"] in TERMINAL or job["state"] == "submission_unknown":
                return {**job, "cancellation": "too_late" if job["state"] in TERMINAL else "outcome_unknown"}
            if job["state"] != "cancel_requested":
                job["cancellation"] = "requested"
                await conn.execute("UPDATE media_jobs SET state='cancel_requested', body=?,updated_at=? WHERE job_id=?", (dump(job), time.time(), job_id))
                await self._event(conn, job_id, {"state": "cancel_requested", "at": time.time()})
        return await self.job(job_id)

    async def release(self, job_id, fence):
        job = await self.job(job_id)
        delay = min(60, 2 ** min(6, (job or {}).get("poll_failures", 0))) if (job or {}).get("poll_failures") else 2
        await (await self.db.get_db()).execute("UPDATE media_jobs SET lease_until=? WHERE job_id=? AND fence=?",
                                             (time.time() + delay, job_id, fence))
