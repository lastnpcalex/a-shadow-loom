"""Token-only, deletion-safe projection of durable child attempts."""
import json


async def ensure_schema(conn):
    await conn.execute('''CREATE TABLE IF NOT EXISTS usage_activity_children (
        run_id TEXT NOT NULL, attempt INTEGER NOT NULL, created_at REAL NOT NULL,
        provider TEXT NOT NULL, harness TEXT NOT NULL, input_tokens INTEGER,
        output_tokens INTEGER, last_sequence INTEGER NOT NULL,
        PRIMARY KEY(run_id, attempt))''')
    await conn.execute('CREATE INDEX IF NOT EXISTS idx_usage_children_time ON usage_activity_children(created_at)')
    await conn.execute('CREATE INDEX IF NOT EXISTS idx_agent_usage_events ON agent_events(event_kind,run_id,sequence)')


def counter(value):
    return value if type(value) is int and value >= 0 else None


async def retain(conn):
    from exo.metrics.usage_activity_store import footer_harness, footer_provider
    await ensure_schema(conn)
    # Each run's cursor avoids replaying cumulative observations on refresh.
    async with conn.execute('''SELECT e.run_id,e.sequence,e.event_kind,
            CASE WHEN e.event_kind='agent_started' THEN '{}' ELSE e.payload END,e.created_at,
            COALESCE(a.effective_harness,a.requested_harness),COALESCE(a.effective_model,a.requested_model)
        FROM agent_events e JOIN agent_runs a ON a.run_id=e.run_id
        WHERE e.event_kind IN ('agent_started','usage','model_attestation')
          AND e.sequence > COALESCE((SELECT MAX(c.last_sequence)
              FROM usage_activity_children c WHERE c.run_id=e.run_id),0)
        ORDER BY e.run_id,e.sequence''') as cursor:
        events = await cursor.fetchall()
    states = {}
    for run_id, sequence, kind, raw, created, mode, model in events:
        if run_id not in states:
            async with conn.execute('''SELECT attempt,created_at,provider,harness,input_tokens,
                output_tokens,last_sequence FROM usage_activity_children
                WHERE run_id=? ORDER BY attempt DESC LIMIT 1''', (run_id,)) as cursor:
                row = await cursor.fetchone()
            states[run_id] = list(row) if row else None
        state = states[run_id]
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if state is None or kind == 'agent_started':
            state = [sequence, created, footer_provider(mode, model, None),
                     footer_harness(mode, None), None, None, sequence]
            states[run_id] = state
        if kind == 'model_attestation':
            evidence = payload.get('model_attestation') or payload
            state[2] = footer_provider(mode, model, evidence)
            state[3] = footer_harness(mode, evidence)
        elif kind == 'usage':
            incoming, outgoing = counter(payload.get('input_tokens')), counter(payload.get('output_tokens'))
            if incoming is not None:
                state[4] = (state[4] or 0) + incoming if state[3] == 'goose' else incoming
            if outgoing is not None:
                # The child CLI adapters emit output deltas (Codex converts
                # native cumulative snapshots before emitting these events).
                state[5] = (state[5] or 0) + outgoing
        state[6] = sequence
        await conn.execute('''INSERT INTO usage_activity_children VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(run_id,attempt) DO UPDATE SET provider=excluded.provider,
                harness=excluded.harness,input_tokens=excluded.input_tokens,
                output_tokens=excluded.output_tokens,last_sequence=excluded.last_sequence''',
            (run_id, *state))
