"""django-clade — hierarchical data models for Django.

Public API
----------
ADOPT                       Custom on_delete callable — re-parents children
                            on deletion.
LtreeField                  Path field — ltree on PostgreSQL, VARCHAR
                            elsewhere.
ConditionalAlterField       Migration operation — AlterField on supported
                            backends only.
AddPathGistIndex            Migration operation — opt-in GiST index on the
                            path field, PostgreSQL only.
PathLengthError             Raised when a computed path exceeds
                            ``max_length``.
lineage                     Factory of the path field (length per model).
descent                     Factory of the ``parent`` foreign key
                            (``on_delete``).
get_path_field              Resolver of a model's path field, whatever its
                            name.
rebuild_paths               Recompute a model's paths from its parent keys.
rebuild_affinities          Recompute the Affinity rows of the declared rules.
CladeNode                   Abstract base class for hierarchical models.
Affinity                    One stored Affinity relationship between two
                            nodes.
AffinityRule                Declaration of an affinity, in
                            ``Meta.affinity_rules``.
HeterogeneousAffinityError  Raised by ``affinities_of()`` when partners span
                            more than one model.

The last six names need the app registry (``CladeNode`` and ``Affinity``
are models, the rebuild tools read them): ``clade`` imports them on first
access, from ``clade.models``, ``clade.affinity`` and ``clade.rebuild``.
Before the registry is ready, that access raises Django's
``AppRegistryNotReady``, as importing those modules would.

The public submodules (``clade.models``, ``clade.managers``,
``clade.fields``, ``clade.affinity``, ``clade.rebuild``) each list their
public names in ``__all__``; ``ADOPT`` is also public in
``clade.deletion``. Everything else is internal and may change without
notice.

Refs: DT-008 (#8), DA-012 (#39), DD-014 (#41), DT-015, DT-020 (#107),
      DA-021 (#133), #117, #122, #137
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

from clade.deletion import ADOPT
from clade.fields import (
    AddPathGistIndex,
    ConditionalAlterField,
    LtreeField,
    PathLengthError,
    descent,
    get_path_field,
    lineage,
)

if TYPE_CHECKING:
    from clade.affinity import Affinity, AffinityRule, HeterogeneousAffinityError
    from clade.models import CladeNode
    from clade.rebuild import rebuild_affinities, rebuild_paths

__all__ = [
    "ADOPT",
    "LtreeField",
    "ConditionalAlterField",
    "AddPathGistIndex",
    "PathLengthError",
    "lineage",
    "descent",
    "get_path_field",
    "rebuild_paths",
    "rebuild_affinities",
    "CladeNode",
    "Affinity",
    "AffinityRule",
    "HeterogeneousAffinityError",
]

# Names imported on first access, with the module that defines them.
_LAZY = {
    "CladeNode": "clade.models",
    "Affinity": "clade.affinity",
    "AffinityRule": "clade.affinity",
    "HeterogeneousAffinityError": "clade.affinity",
    "rebuild_paths": "clade.rebuild",
    "rebuild_affinities": "clade.rebuild",
}


def __getattr__(name: str) -> Any:
    """Import a name that needs the app registry on first access (PEP 562).

    The value is then cached in the module namespace, so later accesses do
    not come back here.
    """
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module 'clade' has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """The module's names, including those imported on first access."""
    return sorted(set(globals()) | set(_LAZY))
