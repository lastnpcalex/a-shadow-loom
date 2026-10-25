"""Bound repeated failed requests from normalized child tool events.

Only tool identity/arguments and explicit outcome flags are used. Error prose
is never classified, persisted as public metadata, or treated as authority.
This is a recovery guard for cooperative workers, not an execution sandbox.
"""
from collections import OrderedDict
import hashlib
import json


class ChildToolFailureGuard:
    def __init__(self, repeat_limit=3):
        self.repeat_limit = repeat_limit
        self.pending = OrderedDict()
        self.failures = OrderedDict()

    def observe(self, event):
        kind = event.get("type")
        tool_id = event.get("tool_id")
        if not tool_id:
            return False
        if kind == "tool_start":
            self.pending[tool_id] = {"name": str(event.get("name") or ""), "parts": [], "size": 0}
            if len(self.pending) > 64:
                self.pending.popitem(last=False)
        elif kind == "tool_input_delta" and tool_id in self.pending:
            call = self.pending[tool_id]
            part = event.get("json")
            if isinstance(part, str):
                call["size"] += len(part)
                if call["size"] <= 65536:
                    call["parts"].append(part)
                else:
                    call["parts"].clear()  # oversized/unknown identity cannot trigger a pause
        elif kind == "tool_result":
            # Some adapters emit preliminary output updates before a recorded
            # outcome. Only explicit success/failure can reset/count retries.
            if event.get("outcome_recorded") is False or event.get("provisional") is True:
                return False
            call = self.pending.pop(tool_id, None)
            if event.get("is_error") is False and call:
                self.failures.clear()
            elif event.get("is_error") is True and call and call["name"] and call["parts"] and call["size"] <= 65536:
                try:
                    args = json.loads("".join(call["parts"]))
                    canonical = json.dumps([call["name"], args], sort_keys=True, separators=(",", ":"))
                except (ValueError, RecursionError):
                    return False
                key = hashlib.sha256(canonical.encode()).digest()
                self.failures[key] = self.failures.get(key, 0) + 1
                self.failures.move_to_end(key)
                if len(self.failures) > 128:
                    self.failures.popitem(last=False)
                return self.failures[key] >= self.repeat_limit
        return False
