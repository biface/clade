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

Refs: DD-008 (#8), DD-012 (#39), DD-014 (#41), DD-015, DD-020 (#107), #117
"""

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

__all__ = [
    "ADOPT",
    "LtreeField",
    "ConditionalAlterField",
    "AddPathGistIndex",
    "PathLengthError",
    "descent",
    "get_path_field",
    "lineage",
]
