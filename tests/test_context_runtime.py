from unittest.mock import AsyncMock

import pytest

from exo.context import context_runtime
from exo.core import database as db
from exo.context import local_context_guard
from exo.context.replay_budget import PayloadBudget
from tests.test_continuity_launch_matrix import SyntheticSummary


async def test_million_token_destination_keeps_fresh_replay_bounded(monkeypatch):
    conv = await db.create_conversation('Large cross-harness handoff')
    user = await db.add_message(conv['id'], 'user', 'original task ' * 50000)
    reply = await db.add_message(conv['id'], 'assistant', 'recorded evidence ' * 50000,
                                 parent_id=user['id'])
    current = await db.add_message(conv['id'], 'user', 'Continue the unfinished task',
                                   parent_id=reply['id'])
    monkeypatch.setattr(context_runtime, 'DestinationSummarizer', lambda **kwargs: None)
    monkeypatch.setattr(context_runtime, 'assess_payload', AsyncMock(return_value=PayloadBudget(
        1_000_000, 'million-token fixture', 0, 0, 8192, 0, 8192, 100000)))
    branch = await db.get_branch_to_root(current['id'])
    prompt = await context_runtime.prepare_branch(branch, model='fixture', harness='claude')
    assert context_runtime.estimate_tokens(prompt) <= context_runtime.MAX_FRESH_REPLAY_TOKENS
    assert 'Continue the unfinished task' in prompt
    assert 'retrieve_context' in prompt
    # The bound changes delivery, never the original records or their ownership.
    assert (await db.get_message(user['id']))['content'] == user['content']
    assert (await db.get_message(reply['id']))['content'] == reply['content']


async def test_local_preparation_counts_with_destination_tokenizer(monkeypatch):
    conv = await db.create_conversation('Synthetic tokenizer disagreement')
    user = await db.add_message(conv['id'], 'user', 'KEEP_KEY_PRIVATE ' + ' x' * 8000)
    old = await db.add_message(conv['id'], 'assistant', 'Saved key.md', parent_id=user['id'])
    current = await db.add_message(conv['id'], 'user', 'Next task', parent_id=old['id'])
    counters = []
    class Counter:
        def __init__(self, *args):
            self.closed = False
            self.counts = []
            counters.append(self)
        async def count(self, payload):
            count = len(payload['messages'][0]['content'])
            self.counts.append(count)
            return count
        async def close(self):
            self.closed = True
    monkeypatch.setattr(local_context_guard, 'LocalContextGuard', Counter)
    monkeypatch.setattr(context_runtime, 'ConfiguredLocalSummarizer', SyntheticSummary)
    monkeypatch.setattr(context_runtime, 'assess_payload', AsyncMock(return_value=PayloadBudget(
        15000, 'test-local', 0, 0, 1000, 0, 1000, 1000)))
    # A byte/3 estimate fits; the exact counter does not. The shared planner
    # must checkpoint BEFORE invoking the destination harness.
    prompt = await context_runtime.prepare_branch(await db.get_branch_to_root(current['id']),
                                                  model='synthetic.gguf', harness='goose', backend='llama')
    assert len(counters) == 1 and counters[0].closed
    assert max(counters[0].counts) > 10000
    assert 'old detail' not in prompt and ' x x x' not in prompt
    assert 'KEEP_KEY_PRIVATE' in prompt and 'Next task' in prompt
    assert '"checkpoint"' in prompt


async def test_local_counter_failure_is_not_an_estimate_fallback(monkeypatch):
    conv = await db.create_conversation('Synthetic unavailable tokenizer')
    user = await db.add_message(conv['id'], 'user', 'Task')
    class Counter:
        closed = False
        def __init__(self, *args):
            pass
        async def count(self, payload):
            raise ValueError('Tokenizer unavailable')
        async def close(self):
            Counter.closed = True
    monkeypatch.setattr(local_context_guard, 'LocalContextGuard', Counter)
    monkeypatch.setattr(context_runtime, 'assess_payload', AsyncMock(return_value=PayloadBudget(
        15000, 'test-local', 0, 0, 1000, 0, 1000, 1000)))
    with pytest.raises(ValueError, match='Tokenizer unavailable'):
        await context_runtime.prepare_branch(await db.get_branch_to_root(user['id']),
                                             model='synthetic.gguf', harness='claude', backend='llama')
    assert Counter.closed


async def test_final_rendered_admission_replans_for_smaller_runtime(monkeypatch):
    conv = await db.create_conversation('Final request overhead')
    user = await db.add_message(conv['id'], 'user', 'source evidence ' * 8000)
    reply = await db.add_message(conv['id'], 'assistant', 'Work remains unfinished',
                                 parent_id=user['id'])
    current = await db.add_message(conv['id'], 'user', 'Continue exactly here',
                                   parent_id=reply['id'])
    monkeypatch.setattr(context_runtime, 'DestinationSummarizer', lambda **kwargs: None)
    branch = await db.get_branch_to_root(current['id'])
    model = 'claude-sonnet-5-5[1m]'
    prompt = await context_runtime.prepare_branch(branch, model=model, harness='claude')
    prefix, suffix = 'Exact adapter notice\n', '\nExact adapter suffix'
    rendered = prefix + prompt + suffix
    admitted = await context_runtime.admit_rendered(
        rendered, model=model, harness='claude', runtime_context=40_000,
        instructions='Additional system instructions')
    assert admitted != rendered
    assert admitted.startswith(prefix) and admitted.endswith(suffix)
    assert 'Continue exactly here' in admitted and 'retrieve_context' in admitted
    budget = await context_runtime.assess_payload(
        admitted, model=model, harness='claude', runtime_context=40_000,
        instructions='Additional system instructions')
    assert budget.total_tokens <= budget.context_tokens


@pytest.mark.parametrize('history_words', [1, 6000])
async def test_destination_rejection_strictly_reduces_replay_budget(monkeypatch, history_words):
    import asyncio
    conv = await db.create_conversation('Actual request rejected after estimated admission')
    first = await db.add_message(conv['id'], 'user', 'Historical detail ' * history_words)
    prior = await db.add_message(conv['id'], 'assistant', 'Unfinished work', parent_id=first['id'])
    current = await db.add_message(conv['id'], 'user', 'Continue', parent_id=prior['id'])
    branch = await db.get_branch_to_root(current['id'])
    monkeypatch.setattr(context_runtime, 'DestinationSummarizer', lambda **kwargs: None)
    model = 'claude-sonnet-5-5[1m]'
    initial = await context_runtime.prepare_branch(branch, model=model, harness='claude')
    await context_runtime.admit_rendered(initial, model=model, harness='claude')
    task = asyncio.current_task()
    previous = task._context_plan['budget']['prompt_tokens']
    if history_words == 1:
        # Hidden overhead can exhaust a destination even for a short replay.
        # If a strictly smaller retrieval envelope cannot fit, fail closed;
        # a minimum allowance must not quietly resend the rejected prompt.
        with pytest.raises(context_runtime.ContextLimit):
            await context_runtime.prepare_branch(branch, model=model, harness='claude',
                reason='context_exhausted_at_recorded_boundary')
        assert (await db.get_message(first['id']))['content'] == first['content']
        return
    recovered = await context_runtime.prepare_branch(branch, model=model, harness='claude',
        reason='context_exhausted_at_recorded_boundary')
    assert task._context_plan['input_budget'] <= previous // 2
    assert recovered != initial and len(recovered) < len(initial)
    assert 'Continue' in recovered and 'retrieve_context' in recovered
    assert (await db.get_message(first['id']))['content'] == first['content']
