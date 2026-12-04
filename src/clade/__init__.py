"""django-clade — hierarchical data models for Django.

Public API
----------
CladeNode               Abstract base class for hierarchical models.
ADOPT                   Custom on_delete callable — re-parents children on
                        deletion.
LtreeField              Path field — ltree on PostgreSQL, VARCHAR elsewhere.
ConditionalAlterField   Migration operation — AlterField on supported backends
                        only.
AddPathGistIndex        Migration operation — opt-in GiST index on the path
                        field, PostgreSQL only.
lineage                 Factory of the path field (length per model).
descent                 Factory of the ``parent`` foreign key (``on_delete``).
get_path_field          Resolver of a model's path field, whatever its name.
PathLengthError         Raised when a computed path exceeds ``max_length``.
rebuild_paths           Recompute a model's paths from its parent keys.
rebuild_affinities      Recompute the Affinity rows of the declared rules.

The two rebuild tools live in ``clade.rebuild`` with their reports; they
are imported on first access, since ``clade.rebuild`` needs the app
registry (``Affinity`` is a model).

Refs: DD-008 (#8), DD-012 (#39), DD-014 (#41), DD-015, DD-020 (#107), #117,
      #122
"""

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
    from clade.rebuild import rebuild_affinities, rebuild_paths

__all__ = [
    "ADOPT",
    "LtreeField",
    "ConditionalAlterField",
    "AddPathGistIndex",
    "PathLengthError",
    "descent",
    "get_path_field",
    "lineage",
    "rebuild_affinities",
    "rebuild_paths",
]

_LAZY = {"rebuild_affinities", "rebuild_paths"}


def __getattr__(name: str) -> Any:
    """Import the rebuild tools on first access (PEP 562)."""
    if name in _LAZY:
        from clade import rebuild

        return getattr(rebuild, name)
    raise AttributeError(f"module 'clade' has no attribute {name!r}")
