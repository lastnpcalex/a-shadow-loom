"""Explicit bounded probes for reasoning-budget API variants.

An unsupported JSON parameter may be silently ignored by llama-server. Verify
observed behavior and bind the result to endpoint, model, build and template.
GET settings never triggers inference. No process lifecycle changes occur.
"""
import hashlib

from exo.core import database as db
from exo.context.continuity_engine import canonical


def identity(endpoint, model, props):
    return hashlib.sha256(canonical([endpoint, model, props.get("build_info"),
                                    props.get("chat_template")]).encode()).hexdigest()


async def saved(endpoint, model, props):
    rows = await (await db.get_db()).execute_fetchall(
        "SELECT payload FROM weave_backend_capabilities WHERE identity=?",
        (identity(endpoint, model, props),))
    import json
    return json.loads(rows[0]["payload"]) if rows else {}


async def verify(client, endpoint, model):
    response = await client.get(endpoint + "/props", params={"model": model}, timeout=10)
    response.raise_for_status()
    props = response.json()
    failures = []
    for parameter in ("reasoning_budget_tokens", "thinking_budget_tokens"):
        counts = []
        for budget in (16, 0):
            payload = {"model": model, "stream": False, "max_tokens": 256,
                       "temperature": 0, "chat_template_kwargs": {"enable_thinking": True},
                       parameter: budget, "messages": [{"role": "user", "content":
                       "Privately examine several approaches to checking whether 137 is prime, then answer only yes or no."}]}
            response = await client.post(endpoint + "/v1/chat/completions", json=payload, timeout=120)
            response.raise_for_status()
            data = response.json()
            if data.get("model") and data["model"] != model:
                raise ValueError("Reasoning probe returned a different model")
            choice = (data.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
            tokenized = await client.post(endpoint + "/tokenize", json={"content": reasoning, "add_special": False})
            tokenized.raise_for_status()
            count = len(tokenized.json()["tokens"]) if reasoning else 0
            counts.append(count)
            if (not message.get("content") or choice.get("finish_reason") != "stop"
                    or count > budget + (2 if budget else 0)):
                break
        if len(counts) == 2 and counts[0] > 0 and counts[1] == 0:
            result = {"reasoning_budget_parameter": parameter, "probe_tokens": counts,
                      "build": props.get("build_info"), "verified": True}
            async with db.write_transaction() as connection:
                await connection.execute("INSERT OR REPLACE INTO weave_backend_capabilities VALUES (?,?)",
                    (identity(endpoint, model, props), canonical(result)))
            return result
        failures.append({"parameter": parameter, "reasoning_tokens": counts})
    raise ValueError("Reasoning budget did not pass the bounded local probe: " + canonical(failures))
