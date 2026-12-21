"""Legacy module attributes as live aliases over a state owner.

Main's process-wide state lives on owner objects (``GenerationState``,
``ModelCacheState``, ``ApplicationState``).  Tests and tools still replace the
historical ``server._name`` attributes with ``monkeypatch.setattr``, so each
legacy name becomes a data descriptor on the module's class that reads and
writes the owner's field.  The names must be absent from the module namespace:
a bare-name read inside the module would bypass the descriptor.
"""
from __future__ import annotations

import sys


def _alias(owner_attr: str, field_name: str, owner_name: str) -> property:
    def get(module):
        return getattr(getattr(module, owner_attr), field_name)

    def set_(module, value):
        setattr(getattr(module, owner_attr), field_name, value)

    return property(get, set_, doc=f"Alias of {owner_name}.{field_name}.")


def install_state_aliases(module_name: str, owner_attr: str, owner_type: type,
                          legacy_attributes: dict[str, str]) -> None:
    """Expose ``legacy_attributes`` on ``module_name`` as descriptors over
    ``module.<owner_attr>``.  Repeated calls for different owners compose."""
    module = sys.modules[module_name]
    if not isinstance(module.__dict__.get(owner_attr), owner_type):
        raise RuntimeError(f"{module_name} has no {owner_attr}")
    existing = type(module)
    for legacy in legacy_attributes:
        if legacy in module.__dict__:
            raise RuntimeError(f"{module_name}.{legacy} would shadow its {owner_type.__name__} alias")
        if isinstance(getattr(existing, legacy, None), property):
            raise RuntimeError(f"{module_name}.{legacy} is already aliased")
    namespace = {legacy: _alias(owner_attr, name, owner_type.__name__)
                 for legacy, name in legacy_attributes.items()}
    namespace["__module__"] = __name__
    module.__class__ = type(f"{existing.__name__}With{owner_type.__name__}", (existing,), namespace)
