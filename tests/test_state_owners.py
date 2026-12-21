"""Main's process-wide state lives on owner objects.

Legacy ``server._name`` attributes must stay live aliases: tests and tools
replace them with ``monkeypatch.setattr(server, name, ...)`` and helpers read
the state at call time.
"""
import asyncio
import io
import tokenize
from pathlib import Path

import pytest

import server
from exo.runtime.application_state import (
    LEGACY_ATTRIBUTES as APPLICATION_LEGACY_ATTRIBUTES,
    ApplicationState,
)
from exo.runtime.background_tasks import BackgroundTasks
from exo.runtime.generation_state import LEGACY_ATTRIBUTES, GenerationState
from exo.runtime.model_config_helpers import MODEL_CACHE_LEGACY_ATTRIBUTES, ModelCacheState

OWNERS = [
    ("_generation_state", GenerationState, LEGACY_ATTRIBUTES),
    ("_model_cache_state", ModelCacheState, MODEL_CACHE_LEGACY_ATTRIBUTES),
    ("_application_state", ApplicationState, APPLICATION_LEGACY_ATTRIBUTES),
]


@pytest.mark.parametrize("owner_attr,owner_type,legacy_map", OWNERS)
def test_legacy_names_are_aliases_not_module_globals(owner_attr, owner_type, legacy_map):
    state = getattr(server, owner_attr)
    assert isinstance(state, owner_type)
    for legacy, field in legacy_map.items():
        assert legacy not in vars(server), legacy
        assert getattr(server, legacy) is getattr(state, field), legacy


def test_legacy_names_are_unique_across_owners():
    seen = [name for _, _, legacy_map in OWNERS for name in legacy_map]
    assert len(seen) == len(set(seen))


def test_monkeypatch_replacement_reaches_state_and_restores(monkeypatch):
    state = server._generation_state
    original = state.active_generations
    replacement = {}
    monkeypatch.setattr(server, "_active_generations", replacement)
    assert state.active_generations is replacement
    monkeypatch.undo()
    assert state.active_generations is original


def test_counter_and_lock_route_through_state(monkeypatch):
    state = server._generation_state
    monkeypatch.setattr(server, "_gen_seq", 41)
    assert server._next_generation_seq() == 42
    assert state.gen_seq == 42 and server._gen_seq == 42
    lock = asyncio.Lock()
    monkeypatch.setattr(server, "_queued_generation_dispatch_lock", lock)
    assert server._dispatch_deps().dispatch_lock is lock


def test_dispatch_bundle_reads_replaced_registries(monkeypatch):
    active, snapshots = {}, {}
    monkeypatch.setattr(server, "_active_generations", active)
    monkeypatch.setattr(server, "_generation_snapshots", snapshots)
    deps = server._dispatch_deps()
    assert deps.active_generations is active
    assert deps.generation_snapshots is snapshots


def test_model_cache_writes_and_clear_route_through_state(monkeypatch):
    state = server._model_cache_state
    monkeypatch.setattr(server, "_ALL_ENGINES_CACHE", {"models": [], "fetched_at": 0})
    assert state.all_engines == {"models": [], "fetched_at": 0}
    server._clear_all_engines_cache()
    assert state.all_engines is None and server._ALL_ENGINES_CACHE is None
    lock = asyncio.Lock()
    monkeypatch.setattr(server, "_ALL_ENGINES_REFRESH_LOCK", lock)
    assert state.all_engines_refresh_lock is lock


async def test_admission_and_supervisor_route_through_state(monkeypatch):
    state = server._application_state
    tasks = BackgroundTasks()
    monkeypatch.setattr(server, "_application_tasks", tasks)
    assert state.tasks is tasks
    lock = asyncio.Lock()
    monkeypatch.setattr(server, "_generation_admission_lock", lock)
    await server._close_generation_admission()
    assert tasks.stopping is True and not lock.locked()
    supervisor = object()
    monkeypatch.setattr(server, "_agent_supervisor", None)
    server._set_agent_supervisor(supervisor)
    assert state.agent_supervisor is supervisor and server._agent_supervisor is supervisor


@pytest.mark.parametrize("owner_attr,owner_type,legacy_map", OWNERS)
def test_server_has_no_bare_reads_of_legacy_names(owner_attr, owner_type, legacy_map):
    # A bare-name read inside server.py would bypass the alias and see a
    # NameError at runtime; only attribute access (``x._name``) is allowed.
    source = Path(server.__file__).read_text(encoding="utf-8")
    previous = None
    offenders = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type in (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT,
                          tokenize.INDENT, tokenize.DEDENT):
            continue
        if (token.type == tokenize.NAME and token.string in legacy_map
                and not (previous and previous.string == ".")):
            offenders.append(f"{token.start[0]}: {token.string}")
        previous = token
    assert offenders == []


def test_alias_install_refuses_a_shadowing_global(monkeypatch):
    import sys
    import types
    from exo.runtime.generation_state import install_module_aliases

    module = types.ModuleType("generation_state_probe")
    module._generation_state = GenerationState()
    module._active_generations = {}
    monkeypatch.setitem(sys.modules, module.__name__, module)
    with pytest.raises(RuntimeError, match="shadow"):
        install_module_aliases(module.__name__)


def test_alias_installs_compose_and_refuse_double_alias(monkeypatch):
    import sys
    import types
    from exo.runtime.generation_state import install_module_aliases
    from exo.runtime.state_aliases import install_state_aliases

    module = types.ModuleType("state_owner_probe")
    module._generation_state = GenerationState()
    module._model_cache_state = ModelCacheState()
    monkeypatch.setitem(sys.modules, module.__name__, module)
    install_module_aliases(module.__name__)
    install_state_aliases(module.__name__, "_model_cache_state", ModelCacheState,
                          MODEL_CACHE_LEGACY_ATTRIBUTES)
    module._ALL_ENGINES_CACHE = {"x": 1}
    module._active_generations = {}
    assert module._model_cache_state.all_engines == {"x": 1}
    assert module._generation_state.active_generations == {}
    with pytest.raises(RuntimeError, match="already aliased"):
        install_module_aliases(module.__name__)


def _recovers_main(tree):
    """Yield line numbers where a module reaches Main's module object."""
    import ast
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name == "server" for a in node.names):
            yield node.lineno
        elif isinstance(node, ast.ImportFrom) and node.module == "server" and not node.level:
            yield node.lineno
        elif (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute)
              and node.value.attr == "modules"
              and isinstance(node.slice, (ast.Constant, ast.Name))
              and getattr(node.slice, "value", getattr(node.slice, "id", None)) in ("server", "__name__")):
            yield node.lineno


def test_no_exo_module_recovers_collaborators_from_main():
    # Collaborators are passed in by Main; an exo module that imports
    # ``server`` (or is handed ``sys.modules[__name__]``) hides its real
    # dependencies behind Main's global namespace.
    import ast
    root = Path(server.__file__).parent
    offenders = []
    for path in sorted((root / "exo").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        offenders += [f"{path.relative_to(root)}:{line}" for line in _recovers_main(tree)]
    main_tree = ast.parse(Path(server.__file__).read_text(encoding="utf-8"))
    offenders += [f"server.py:{line}" for line in _recovers_main(main_tree)]
    assert offenders == []


def test_main_recovery_scan_detects_each_shape():
    import ast
    source = ("import server\nfrom server import app\n"
              "import sys\nsys.modules['server']\nsys.modules[__name__]\n"
              "from . import server_ref\nimport serverless\n")
    assert sorted(_recovers_main(ast.parse(source))) == [1, 2, 4, 5]
