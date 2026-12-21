"""Validated, inheritable local RP controls. No model calls or persistence."""
import json
import math
import re

from exo.core.config import config

RANGES = {
    "temperature": (0, 2), "top_p": (0.001, 1), "top_k": (0, 1000),
    "min_p": (0, 1), "repeat_penalty": (0.1, 2), "repeat_last_n": (-1, 262144),
    "presence_penalty": (-2, 2), "frequency_penalty": (-2, 2),
    "seed": (-1, 2147483647), "reasoning_budget": (0, 32768),
    "max_tokens": (64, 65536), "context_tokens": (1024, 1000000),
}
INTEGERS = {"top_k", "repeat_last_n", "seed", "reasoning_budget", "max_tokens", "context_tokens"}
ENUMS = {"thinking": {"auto", "on", "off"},
         "reasoning_effort": {"low", "medium", "xhigh"},
         "response_length": {"short", "medium", "long", "free"},
         "full_mode": {"world", "legacy"}}


def validate(value):
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict) or set(value) - (set(RANGES) | set(ENUMS) | {"cast", "viewpoint", "narration"}):
        raise ValueError("Unknown Weave setting")
    result = {}
    for key, val in value.items():
        if val is None:
            continue  # reset this override to inherited defaults
        if key in RANGES:
            lo, hi = RANGES[key]
            if (isinstance(val, bool) or not isinstance(val, (int, float))
                    or not math.isfinite(val) or not lo <= val <= hi
                    or (key in INTEGERS and int(val) != val)):
                raise ValueError(f"Invalid {key}: expected {lo}..{hi}")
            result[key] = int(val) if key in INTEGERS else float(val)
        elif key in ENUMS:
            if not isinstance(val, str) or val not in ENUMS[key]:
                raise ValueError(f"Invalid {key}")
            result[key] = val
        elif key == "cast":
            if not isinstance(val, list) or len(val) > 24:
                raise ValueError("Cast must contain at most 24 characters")
            cast, seen = [], set()
            for entry in val:
                if (not isinstance(entry, dict) or set(entry) - {"id", "name", "controller", "pronouns", "aliases"}
                        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", str(entry.get("id", "")))
                        or entry["id"] in seen or entry.get("controller") not in {"human", "assistant"}
                        or not isinstance(entry.get("name"), str) or not 1 <= len(entry["name"]) <= 120
                        or not isinstance(entry.get("pronouns", ""), str) or len(entry.get("pronouns", "")) > 80
                        or not isinstance(entry.get("aliases", []), list)
                        or len(entry.get("aliases", [])) > 12
                        or any(not isinstance(a, str) or len(a) > 120 for a in entry.get("aliases", []))):
                    raise ValueError("Invalid cast entry (id, name, controller required)")
                cast.append(dict(entry))
                seen.add(entry["id"])
            result[key] = cast
        else:
            if not isinstance(val, str) or len(val) > 120:
                raise ValueError(f"Invalid {key}")
            result[key] = val
    if result.get("viewpoint") and result["viewpoint"] not in {e["id"] for e in result.get("cast", [])}:
        raise ValueError("Viewpoint must name a cast id")
    return result


def resolve(conv, request=None, *, thinking_supported=False):
    saved = validate(conv.get("weave_settings") or {})
    override = validate(request or {})
    # No semantic name inference: only Qwen3.8 gets its named model preset.
    model = (conv.get("local_model") or config.llama_model or "").lower()
    result = {"temperature": config.temperature, "top_p": config.top_p,
              "top_k": config.top_k, "min_p": config.min_p,
              "repeat_penalty": config.repeat_penalty, "presence_penalty": config.presence_penalty,
              "frequency_penalty": 0.0, "repeat_last_n": 64, "seed": -1,
              "max_tokens": config.weave_max_tokens, "context_tokens": config.max_context_tokens,
              "thinking": "auto", "response_length": "short", "full_mode": "world"}
    explicit = set(saved) | set(override)
    # Minimal chat should spend its inherited output budget on the answer.
    # Explicit reasoning controls (including auto) retain the user's choice.
    minimal = conv.get("system_only") in (True, 1, "1", "true", "True")
    default_thinking = "off" if minimal and thinking_supported and not explicit.intersection(
        {"thinking", "reasoning_effort", "reasoning_budget"}) else "auto"
    thinking = override.get("thinking", saved.get("thinking", default_thinking))
    result["thinking"] = thinking
    if re.search(r"qwen3[._-]?8", model):
        result.update(temperature=1.0, top_p=0.95, top_k=20, min_p=0.0,
                      presence_penalty=0.0, repeat_penalty=1.0)
        if thinking == "off":
            result.update(temperature=0.7, top_p=0.8, presence_penalty=1.5)
    elif thinking == "off":
        result.update(temperature=config.nonthinking_temperature,
                      top_p=config.nonthinking_top_p,
                      presence_penalty=config.nonthinking_presence_penalty)
    result.update(saved)
    result.update(override)
    if result.get("reasoning_budget", 0) >= result["max_tokens"]:
        raise ValueError("Thinking budget must leave room within the generation ceiling")
    return result


def writing_contract(settings, character=None, persona=None, minimal=False, explicit=None):
    parts = []
    explicit = set(settings) if explicit is None else set(explicit)
    target = {"short": "Aim for 100-180 words; brief exchanges may be much shorter.",
              "medium": "Aim for 180-320 words.", "long": "Aim for 320-600 words."}.get(settings["response_length"])
    if target and (not minimal or "response_length" in explicit):
        parts.append(target + " Follow an explicit length request in the latest turn instead when present.")
    cast = settings.get("cast", [])
    if not minimal or ("cast" in explicit and any(c["controller"] == "human" for c in cast)):
        parts.append("Write one meaningful response beat. Stop before the human-controlled character must decide, "
                     "speak, feel, or act. Leave their response to the human writer. Do not extend the scene by "
                     "inventing their reaction. No compulsory question or sensory detail is needed.")
    if not cast and not minimal:
        cast = ([{"id": "assistant", "name": character["name"], "controller": "assistant"}] if character else [])
        if persona:
            cast.append({"id": "human", "name": persona["name"], "controller": "human"})
    if cast:
        parts.append("AUTHORSHIP (use names when a pronoun is ambiguous):\n" + json.dumps(cast, ensure_ascii=False))
    if settings.get("viewpoint"):
        parts.append("Viewpoint character id: " + settings["viewpoint"])
    if settings.get("narration"):
        parts.append("Narration preference: " + settings["narration"])
    if minimal and parts:
        parts.insert(0, "Optional writing preferences; the system message above takes precedence when they conflict.")
    return "\n".join(parts)


def with_derived_cast(settings, character=None, persona=None):
    result = dict(settings)
    if not result.get("cast"):
        result["cast"] = []
        if character:
            result["cast"].append({"id": "assistant", "name": character["name"], "controller": "assistant"})
        if persona:
            result["cast"].append({"id": "human", "name": persona["name"], "controller": "human"})
    return result
