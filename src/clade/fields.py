# =============================================================================
# clade/fields.py — Custom field types for CladeNode.
#
# LtreeField          Stores the materialized path as PostgreSQL ltree on
#                     PostgreSQL, and as VARCHAR on all other backends.
#                     API and query patterns (descends_from, path__in) are
#                     identical across backends — only the DDL differs.
#
#                     Registers two PostgreSQL-native lookups:
#                       - descendant_of  →  path <@ rhs   (inclusive)
#                       - ancestor_of    →  path @> rhs
#                     and one portable, public lookup (#125):
#                       - descends_from  →  strictly below rhs, served by
#                                           the path index on every backend
#
# NLevel              PostgreSQL-native ltree nlevel(path) expression —
#                     returns the number of labels (depth) in a path.
#                     Used exclusively by NodeQuerySet.cousins_of() on
#                     PostgreSQL, to filter candidates at an exact depth.
#                     Internal use only — not re-exported from
#                     clade/__init__.py (same treatment as AncestorOf /
#                     DescendantOf).
#
# ReplacePathPrefix   Rewrites the path prefix of a subtree's descendants in
#                     one UPDATE (#113, shared with #114), with the best form
#                     of each backend. Internal use only — not re-exported.
#
# ConditionalAlterField
#                     Migration operation that executes an AlterField only
#                     on backends that support the target field type.
#                     Used whenever a LtreeField is involved in a migration,
#                     so that SQLite and other backends are unaffected.
#
# AddPathGistIndex    Opt-in, state-less migration operation adding a GiST
#                     index on the path field on PostgreSQL (no-op elsewhere),
#                     which serves the ltree operators @> and <@ (#117).
#
# lineage(), descent()
#                     Field factories returning the canonical path field and
#                     the canonical ``parent`` foreign key of CladeNode. The
#                     defaults deconstruct exactly as the fields CladeNode
#                     declared by hand up to v0.7.0: no migration for a
#                     model that redefines nothing (DT-020).
#
# get_path_field()    Single resolver of a model's path field, cached per
#                     model. Used by NodeQuerySet, the path-maintenance
#                     signals and the checks, so that the path field may be
#                     renamed (DT-020).
#
# PathLengthError     Raised when a computed path exceeds the path field's
#                     max_length (DT-020).
#
# Refs: DT-003 (#3), DD-013 (#40), DT-015 (#51), DD-016 (#56), DT-020 (#107),
#       #113, #116, #117
# =============================================================================

from __future__ import annotations

import functools
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal, TypeAlias

from django.core.exceptions import ImproperlyConfigured
from django.db import DataError, NotSupportedError, migrations, models
from django.db.migrations.operations.base import Operation
from django.db.models import Lookup
from django.db.models.functions import Cast, Concat, Substr

if TYPE_CHECKING:
    from django.contrib.postgres.indexes import GistIndex
    from django.db.backends.base.base import BaseDatabaseWrapper
    from django.db.backends.base.schema import BaseDatabaseSchemaEditor
    from django.db.migrations.state import ProjectState, StateApps
    from django.db.models.sql.compiler import SQLCompiler

# What as_sql() returns: the SQL and its parameters, as django-stubs types
# them (its private alias _AsSqlType).
_SQL: TypeAlias = "tuple[str, tuple[str | int, ...]]"

# Public names (DA-021). The lookup classes (DescendantOf, AncestorOf,
# DescendsFrom) and the functions ReplacePathPrefix and NLevel are internal:
# the lookups are public by their names only.
__all__ = [
    "LtreeField",
    "ConditionalAlterField",
    "AddPathGistIndex",
    "PathLengthError",
    "lineage",
    "descent",
    "get_path_field",
]


class LtreeField(models.CharField):
    """Materialized path field — ltree on PostgreSQL, VARCHAR elsewhere.

    Extends ``CharField`` so that the usual Django ORM lookups (``in``,
    ``exact``) work transparently on every backend. Subtrees are selected
    with the portable ``descends_from`` lookup.

    On PostgreSQL, ``db_type()`` returns ``"ltree"``, enabling:

    - Native ltree indexing: an opt-in GiST index through the
      ``AddPathGistIndex`` migration operation (v0.8.0).
    - Native ltree operators in ``NodeQuerySet`` — introduced at v0.3.0.

    On all other backends (SQLite, MySQL, …), the field behaves as a
    plain ``VARCHAR``.

    Exactly one ``LtreeField`` is allowed per ``CladeNode`` subclass.
    clade locates it through ``get_path_field()``, so the field may be
    renamed in subclasses without breaking clade.

    Usage
    -----
    Declared on ``CladeNode.path`` through ``lineage()``. To change the
    length or the name of the path field, redeclare it with ``lineage()``
    rather than instantiating ``LtreeField`` by hand (``clade.W001``).
    """

    def db_type(self, connection: BaseDatabaseWrapper) -> str:
        """Return the database column type.

        Returns ``"ltree"`` on PostgreSQL; delegates to ``CharField``
        (i.e. ``VARCHAR(max_length)``) on all other backends.
        """
        if connection.vendor == "postgresql":
            return "ltree"
        result = super().db_type(connection)
        assert isinstance(result, str)  # noqa: S101  (CharField always returns str)
        return result

    def get_internal_type(self) -> Literal["CharField"]:
        """Report as CharField for cross-backend compatibility.

        Returning ``"CharField"`` ensures Django can resolve the correct
        SQL column type on every backend via its ``data_types`` registry.
        On non-PostgreSQL backends the field is stored as VARCHAR; on
        PostgreSQL ``db_type()`` overrides this with ``"ltree"``.

        Migration detection (``makemigrations``) relies on ``db_type()``
        returning ``"ltree"`` on PostgreSQL, not on ``get_internal_type()``.
        """
        return "CharField"

    # Without django-stubs, Field.deconstruct() is untyped.
    def deconstruct(  # type: ignore[reportIncompatibleMethodOverride]
        self,
    ) -> tuple[str, str, Sequence[Any], dict[str, Any]]:
        """Return field deconstruction for migration serialisation.

        Overrides the path to ``clade.fields.LtreeField`` so that
        generated migrations import from the correct location.
        """
        name, path, args, kwargs = super().deconstruct()
        path = "clade.fields.LtreeField"
        return name, path, args, kwargs  # type: ignore[reportReturnType]


# =============================================================================
# PostgreSQL-native ltree lookups — used exclusively by NodeQuerySet.
#
# These lookups translate directly to ltree operators and contain no
# Python-level logic. The backend dispatch (when to use them vs the
# fallback strategies) is the sole responsibility of NodeQuerySet.
#
# DescendantOf  path <@ rhs   — "is path a descendant of rhs?"
# AncestorOf    path @> rhs   — "is path an ancestor of rhs?"
# =============================================================================


class DescendantOf(Lookup):
    """PostgreSQL ltree lookup: path <@ rhs (path is rhs or below it).

    Implements the public lookup name ``descendant_of``; the class itself
    is internal (DA-021). Inclusive and PostgreSQL only. Since v0.8.0,
    clade's own subtree filters use the portable, strict ``descends_from``
    lookup instead.
    """

    lookup_name = "descendant_of"

    def as_sql(self, compiler: SQLCompiler, connection: BaseDatabaseWrapper) -> _SQL:
        """Compile to ``lhs <@ rhs``."""
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        # Without django-stubs, process_lhs() and process_rhs() are untyped.
        sql = f"{lhs} <@ {rhs}"
        return sql, lhs_params + rhs_params  # type: ignore[reportReturnType]


class AncestorOf(Lookup):
    """PostgreSQL ltree lookup: path @> rhs (path is rhs or above it).

    Implements the public lookup name ``ancestor_of``; the class itself is
    internal (DA-021). Inclusive and PostgreSQL only; used by
    ``NodeQuerySet.ancestors_of()`` on PostgreSQL.
    """

    lookup_name = "ancestor_of"

    def as_sql(self, compiler: SQLCompiler, connection: BaseDatabaseWrapper) -> _SQL:
        """Compile to ``lhs @> rhs``."""
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        # Without django-stubs, process_lhs() and process_rhs() are untyped.
        sql = f"{lhs} @> {rhs}"
        return sql, lhs_params + rhs_params  # type: ignore[reportReturnType]


# =============================================================================
# DescendsFrom — portable, index-friendly strict-descendant lookup (#125).
#
# The strict, portable mirror of ``descendant_of``: ``path__descends_from=P``
# selects every node strictly below P, P itself excluded.
#
#   SQLite, MariaDB  path >= 'P.' AND path < 'P/'
#   PostgreSQL       path <@ P AND path <> P
#
# '/' is the character right after '.', so the half-open range holds exactly
# the paths that start with 'P.': a key sharing P's digits ('10' for '1') is
# outside. Unlike ``LIKE 'P.%'``, which no engine served from the index, a
# range is an index search on SQLite and an index range scan on MariaDB, with
# the same result under MariaDB's case- and accent-insensitive collations
# (paths hold digits and dots only). On PostgreSQL, ``<@`` is served by the
# GiST index of #117.
# =============================================================================


class DescendsFrom(Lookup):
    """Lookup ``descends_from``: the path lies strictly below *rhs*.

    The lookup name is public; the class itself is internal (DA-021).

    Portable across backends and served by the path field's index. The
    right-hand side is a path (``"1.2"``) or an expression yielding one
    (``OuterRef("path")``, ``F(...)``)::

        Department.objects.filter(path__descends_from="1.2")

    ``NodeQuerySet.descendants_of()`` and every subtree filter of clade use
    it. It is the strict mirror of ``descendant_of`` (PostgreSQL only,
    inclusive).
    """

    lookup_name = "descends_from"

    def as_sql(self, compiler: SQLCompiler, connection: BaseDatabaseWrapper) -> _SQL:
        """Compile to ``<@`` and ``<>`` on PostgreSQL, to a half-open range
        on the path elsewhere (see the comment above this class)."""
        lhs, lhs_params = self.process_lhs(compiler, connection)
        if connection.vendor == "postgresql":
            rhs, rhs_params = self.process_rhs(compiler, connection)
            # Without django-stubs, process_lhs() and process_rhs() are untyped.
            return (  # type: ignore[reportReturnType]
                f"({lhs} <@ {rhs} AND {lhs} <> {rhs})",
                (*lhs_params, *rhs_params, *lhs_params, *rhs_params),
            )
        if hasattr(self.rhs, "as_sql"):
            # Expression: build both bounds in SQL. A plain value takes the
            # branch below, so the planner sees two constants.
            lower, lower_params = compiler.compile(
                Concat(self.rhs, models.Value("."), output_field=self.lhs.output_field)
            )
            upper, upper_params = compiler.compile(
                Concat(self.rhs, models.Value("/"), output_field=self.lhs.output_field)
            )
        else:
            path = str(self.rhs)
            lower, lower_params = "%s", (path + ".",)
            upper, upper_params = "%s", (path + "/",)
        return (
            f"({lhs} >= {lower} AND {lhs} < {upper})",
            (*lhs_params, *lower_params, *lhs_params, *upper_params),
        )


LtreeField.register_lookup(DescendantOf)
LtreeField.register_lookup(AncestorOf)
LtreeField.register_lookup(DescendsFrom)


# =============================================================================
# ReplacePathPrefix — rewrite the path prefix of a subtree's descendants
# (#113, shared with #114).
#
# Every descendant of the node at <old> has a path <old>.<suffix>; after the
# node moves to <new>, it must read <new>.<suffix>. One expression, evaluated
# by the engine on every row of a single UPDATE, with each backend's best
# form chosen in as_sql():
#
#   PostgreSQL       '<new>'::ltree || subpath(path, nlevel('<old>'))
#   SQLite, MariaDB  CONCAT('<new>', SUBSTR(path, length('<old>') + 1))
#
# An empty <new> removes the prefix: the ancestor was a root deleted under
# ADOPT (#114), and its descendants keep only their suffix:
#
#   PostgreSQL       subpath(path, nlevel('<old>'))
#   SQLite, MariaDB  SUBSTR(path, length('<old>') + 2)
#
# nlevel('<old>') is a constant, computed here (number of dots + 1). The
# expression applies to strict descendants only: on the node's own row,
# subpath() would fail with "invalid positions" and SUBSTR would assume the
# stored path is <old>. On a reparent, the caller gives the node its exact
# value through a CASE in the same UPDATE, which also keeps that row right
# when <old> came from a stale in-memory instance. Under ADOPT, the node's
# row is already deleted when the rewrite runs.
#
# Internal use only — not re-exported from clade/__init__.py.
#
# Refs: DD-013 (#40), DT-020 (#107), #113, #114
# =============================================================================


class ReplacePathPrefix(models.Func):
    """Path of a descendant once its ancestor moved from *old* to *new*.

    ``ReplacePathPrefix(F("path"), "1.2", "7.2")`` turns ``1.2.3.4`` into
    ``7.2.3.4``; with an empty *new*, it turns it into ``3.4``. Valid on
    strict descendants of *old* only (see the module comment above). The
    output field is the wrapped path field.
    """

    def __init__(self, expression: Any, old: str, new: str, **extra: Any) -> None:
        super().__init__(expression, **extra)
        self.old = old
        self.new = new

    # Without django-stubs, Func.as_sql() and compile() are untyped.
    def as_sql(  # type: ignore[reportIncompatibleMethodOverride]
        self,
        compiler: SQLCompiler,
        connection: BaseDatabaseWrapper,
        function: str | None = None,
        template: str | None = None,
        arg_joiner: str | None = None,
        **extra_context: Any,
    ) -> _SQL:
        """Compile the rewritten path: ``subpath()`` on PostgreSQL, a
        substring of the path on the other backends."""
        # Func's signature, kept for type checkers. Both branches compose
        # Django expressions and compile them, whatever the backend.
        (path,) = self.get_source_expressions()
        field = self.output_field
        rewritten: models.Func
        if connection.vendor == "postgresql":
            # subpath(path, levels), behind (new)::ltree || unless new is empty
            rewritten = models.Func(
                path,
                models.Value(self.old.count(".") + 1),
                function="subpath",
                output_field=field,
            )
            if self.new:
                rewritten = models.Func(
                    Cast(models.Value(self.new), output_field=field),
                    rewritten,
                    template="(%(expressions)s)",
                    arg_joiner=" || ",
                    output_field=field,
                )
        elif self.new:
            rewritten = Concat(
                models.Value(self.new),
                Substr(path, len(self.old) + 1),
                output_field=field,
            )
        else:
            # Skip the separator after <old> as well.
            rewritten = Substr(path, len(self.old) + 2, output_field=field)
        return compiler.compile(rewritten)  # type: ignore[reportReturnType]


# =============================================================================
# NLevel — PostgreSQL-native ltree depth expression, used exclusively by
# NodeQuerySet.cousins_of() to filter candidates at an exact depth.
#
# nlevel(path) returns the number of labels in an ltree value, e.g.
# nlevel('1.2.4.6') == 4. There is no fallback branch here: on non-ltree
# backends, NodeQuerySet computes depth via Length()/Replace() dot-counting
# directly in managers.py — no field-level code is required for that path.
#
# Refs: DD-016 (#56)
# =============================================================================


class NLevel(models.Func):
    """PostgreSQL ltree ``nlevel(path)`` — number of labels in the path.

    Used exclusively by ``NodeQuerySet.cousins_of()`` on PostgreSQL to
    filter candidates at an exact depth relative to a common ancestor.

    Never call this directly outside ``NodeQuerySet`` — it assumes the
    wrapped expression resolves to a column typed ``ltree`` on the current
    backend. On non-PostgreSQL backends, depth filtering is handled
    separately via ``Length``/``Replace`` dot-counting in ``managers.py``.
    """

    function = "nlevel"

    def __init__(self, *expressions: Any, **extra: Any) -> None:
        # output_field is set via Func's own constructor parameter rather
        # than as a class attribute: Expression.output_field is a
        # cached_property in django-stubs, and a plain-attribute override
        # is rejected by basedpyright (reportAssignmentType) even though
        # it is valid at runtime and is how Django's own Length/Concat
        # do it. Passing it through **extra avoids the conflict entirely.
        extra.setdefault("output_field", models.IntegerField())
        super().__init__(*expressions, **extra)


class ConditionalAlterField(migrations.AlterField):
    """Migration operation that alters a field only on supported backends.

    Wraps Django's ``AlterField`` and skips the DDL entirely on backends
    that do not support the target field type (e.g. SQLite when the target
    is ``LtreeField``).

    The migration graph remains consistent on all backends — Django records
    the operation as applied — but only the supported backends receive the
    actual schema change.

    This is the correct operation to use whenever a ``LtreeField`` appears
    in a migration, ensuring that:

    - PostgreSQL receives ``ALTER COLUMN path TYPE ltree USING path::ltree``.
    - SQLite and other backends skip the DDL without error or table recreation.

    Usage
    -----
    In any migration involving a ``LtreeField``::

        from clade.fields import ConditionalAlterField, LtreeField

        class Migration(migrations.Migration):
            operations = [
                ConditionalAlterField(
                    model_name="department",
                    name="path",
                    field=LtreeField(
                        max_length=255,
                        blank=True,
                        editable=False,
                        db_index=True,
                    ),
                ),
            ]

    Parameters
    ----------
    vendors : tuple[str, ...]
        Database vendor names on which the operation is executed.
        Defaults to ``("postgresql",)``.
        Pass additional vendors if future backends gain ltree support.
    """

    def __init__(
        self, *args: Any, vendors: tuple[str, ...] = ("postgresql",), **kwargs: Any
    ) -> None:
        self.vendors = vendors
        super().__init__(*args, **kwargs)

    def database_forwards(
        self,
        app_label: str,
        schema_editor: BaseDatabaseSchemaEditor,
        from_state: ProjectState,
        to_state: ProjectState,
    ) -> None:
        """Execute the AlterField only on supported backends."""
        if schema_editor.connection.vendor in self.vendors:
            super().database_forwards(app_label, schema_editor, from_state, to_state)

    def database_backwards(
        self,
        app_label: str,
        schema_editor: BaseDatabaseSchemaEditor,
        from_state: ProjectState,
        to_state: ProjectState,
    ) -> None:
        """Reverse the AlterField only on supported backends."""
        if schema_editor.connection.vendor in self.vendors:
            super().database_backwards(app_label, schema_editor, from_state, to_state)

    # Without django-stubs, Operation.deconstruct() is untyped.
    def deconstruct(  # type: ignore[reportIncompatibleMethodOverride]
        self,
    ) -> tuple[str, Sequence[Any], dict[str, Any]]:
        """Return operation deconstruction for migration serialisation."""
        name, args, kwargs = super().deconstruct()
        if self.vendors != ("postgresql",):
            kwargs["vendors"] = self.vendors
        return name, args, kwargs

    # Without django-stubs, AlterField.describe() returns an untyped value.
    def describe(self) -> str:  # type: ignore[reportIncompatibleMethodOverride]
        """Return a human-readable description for ``showmigrations``."""
        vendors = ", ".join(self.vendors)
        return f"{super().describe()} (conditional on: {vendors})"


class AddPathGistIndex(Operation):
    """Add a GiST index on a model's path field, on PostgreSQL only.

    The B-tree index of the path field (``db_index=True``) serves equality
    and ordering, but ``ltree``'s B-tree operator class has neither ``@>``
    (``ancestors_of()``) nor ``<@`` (``descendants_of()``, the
    ``descends_from`` lookup): on PostgreSQL these filters read the whole
    table. A GiST index (``ltree``'s default ``gist_ltree_ops``) serves
    them. It is opt-in: add the operation to one of your own migrations::

        from clade.fields import AddPathGistIndex

        class Migration(migrations.Migration):
            dependencies = [("orgs", "0003_department")]
            operations = [AddPathGistIndex(model_name="department")]

    The operation is state-less: the index is not recorded in the migration
    state nor in ``Meta.indexes``, so ``makemigrations`` never proposes to
    remove it. It runs on PostgreSQL only and emits no SQL elsewhere, so the
    same migration applies on every backend. It is reversible.

    Parameters
    ----------
    model_name : str
        Name of the ``CladeNode`` model, as in Django's operations. Its
        path field is found by ``get_path_field()``, renamed or not.
    name : str, optional
        Name of the index. Defaults to the name Django gives a ``GistIndex``
        on that table and column (deterministic, suffix ``_gist``).
    concurrently : bool
        Build and drop the index with ``CONCURRENTLY``, without locking
        writes. PostgreSQL cannot do it inside a transaction: the migration
        must declare ``atomic = False``, otherwise ``NotSupportedError`` is
        raised.
    """

    reversible = True
    reduces_to_sql = True

    def __init__(
        self, model_name: str, name: str | None = None, concurrently: bool = False
    ) -> None:
        self.model_name = model_name
        self.name = name
        self.concurrently = concurrently

    def state_forwards(self, app_label: str, state: ProjectState) -> None:
        """Leave the migration state untouched (state-less operation)."""

    def database_forwards(
        self,
        app_label: str,
        schema_editor: BaseDatabaseSchemaEditor,
        from_state: ProjectState,
        to_state: ProjectState,
    ) -> None:
        """Create the index on PostgreSQL; do nothing elsewhere."""
        if schema_editor.connection.vendor != "postgresql":
            return
        self._ensure_not_in_transaction(schema_editor)
        model, index = self._index(app_label, to_state)
        # What the PostgreSQL editor's add_index(concurrently=...) runs; the
        # base editor's signature has no such argument.
        sql = index.create_sql(model, schema_editor, concurrently=self.concurrently)
        schema_editor.execute(sql, params=None)

    def database_backwards(
        self,
        app_label: str,
        schema_editor: BaseDatabaseSchemaEditor,
        from_state: ProjectState,
        to_state: ProjectState,
    ) -> None:
        """Drop the index on PostgreSQL; do nothing elsewhere."""
        if schema_editor.connection.vendor != "postgresql":
            return
        self._ensure_not_in_transaction(schema_editor)
        model, index = self._index(app_label, from_state)
        sql = index.remove_sql(model, schema_editor, concurrently=self.concurrently)
        schema_editor.execute(sql)

    def _index(
        self, app_label: str, state: ProjectState
    ) -> tuple[type[models.Model], GistIndex]:
        """The model of *state* and the GiST index on its path field."""
        # Imported here: projects off PostgreSQL never load contrib.postgres.
        from django.contrib.postgres.indexes import GistIndex

        # Without django-stubs, ProjectState.apps reads as a cached_property
        # and Field.name as str | None.
        apps: StateApps = state.apps  # type: ignore[reportAssignmentType]
        model = apps.get_model(app_label, self.model_name)
        path_field = get_path_field(model)
        field_name: str = path_field.name  # type: ignore[reportAssignmentType]
        index = GistIndex(fields=[field_name], name=self.name or "")
        if not self.name:
            index.set_name_with_model(model)
        return model, index

    def _ensure_not_in_transaction(
        self, schema_editor: BaseDatabaseSchemaEditor
    ) -> None:
        """Refuse ``concurrently=True`` inside a transaction, where
        PostgreSQL cannot build an index concurrently."""
        if self.concurrently and schema_editor.connection.in_atomic_block:
            raise NotSupportedError(
                "AddPathGistIndex(concurrently=True) cannot run inside a "
                "transaction: set atomic = False on the Migration."
            )

    def deconstruct(self) -> tuple[str, list[Any], dict[str, Any]]:
        """Return operation deconstruction for migration serialisation.

        Django's migration writer imports the class from its module
        (``clade.fields``) and calls it by the name returned here.
        """
        kwargs: dict[str, Any] = {"model_name": self.model_name}
        if self.name:
            kwargs["name"] = self.name
        if self.concurrently:
            kwargs["concurrently"] = True
        return self.__class__.__name__, [], kwargs

    def describe(self) -> str:
        """Return a human-readable description for ``showmigrations``."""
        how = " concurrently" if self.concurrently else ""
        return f"Add a GiST index{how} on the path of {self.model_name} (PostgreSQL)"


# =============================================================================
# Field factories, path field resolver and path-length error (DT-020, #116).
#
# The path length is the setting, per model, never the depth: depth capacity
# depends on the width of the primary keys, while the database constrains
# the length. With L characters and d-digit keys a path holds
# (L + 1) // (d + 1) levels: 64 up to key 999 and 12 at the BigAutoField
# ceiling with the default 255.
# =============================================================================

_PATH_HELP_TEXT = (
    "Dot-separated ancestor PK chain (e.g. '1.2.4'). "
    "Managed by the module — do not write directly."
)


def lineage(*, max_length: int = 255) -> LtreeField:
    """Return the canonical path field of a ``CladeNode`` model.

    ``CladeNode`` declares ``path = lineage()``. A model that needs longer
    paths redeclares the field with another length; nothing else about the
    field can be changed::

        class Department(CladeNode):
            path = lineage(max_length=1024)

    The field may also be renamed: remove the inherited one and declare the
    factory under another name, then order on that name::

        class Department(CladeNode):
            path = None
            trail = lineage()

            class Meta(CladeNode.Meta):
                ordering = ["trail"]

    With the default length the field deconstructs exactly as the field
    ``CladeNode`` declared up to v0.7.0, so existing models get no
    migration.

    Args:
        max_length: Maximum path length in characters. Enforced by clade on
            every engine (see ``PathLengthError``), including PostgreSQL
            where the ``ltree`` column itself ignores it.

    Returns:
        A new, unbound ``LtreeField``.
    """
    return LtreeField(
        max_length=max_length,
        blank=True,
        editable=False,
        db_index=True,
        verbose_name="materialized path",
        help_text=_PATH_HELP_TEXT,
    )


def descent(
    *,
    on_delete: Any = models.CASCADE,
    related_name: str = "children",
) -> models.ForeignKey:
    """Return the canonical ``parent`` foreign key of a ``CladeNode`` model.

    ``CladeNode`` declares ``parent = descent()``. A model that re-parents
    children on deletion redeclares it with ``ADOPT``::

        from clade.deletion import ADOPT

        class Department(CladeNode):
            parent = descent(on_delete=ADOPT)

    ``PROTECT`` and ``RESTRICT`` refuse to delete a node with children
    (``RESTRICT`` accepts it when the children are deleted too).

    The field keeps the name ``parent``. With the defaults it deconstructs
    exactly as the field ``CladeNode`` declared up to v0.7.0.

    Args:
        on_delete: ``CASCADE`` (default), ``clade.deletion.ADOPT``,
            ``PROTECT`` or ``RESTRICT``. Any other value is refused by the
            check ``clade.E005``.
        related_name: Reverse accessor of the children (default
            ``"children"``).

    Returns:
        A new, unbound nullable ``ForeignKey`` to the model itself.
    """
    return models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=on_delete,
        related_name=related_name,
        verbose_name="parent",
    )


@functools.cache
def get_path_field(model: type[models.Model]) -> LtreeField:
    """Return the path field of a ``CladeNode`` model.

    The path field is the model's only ``LtreeField``, whatever its name.
    The result is cached per model class; call it once the app registry is
    ready.

    Args:
        model: A concrete ``CladeNode`` subclass.

    Returns:
        The model's ``LtreeField``.

    Raises:
        ImproperlyConfigured: The model has no ``LtreeField``, or more than
            one.
    """
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = model._meta  # type: ignore[reportAttributeAccessIssue]
    ltree_fields = [f for f in meta.fields if isinstance(f, LtreeField)]
    if not ltree_fields:
        raise ImproperlyConfigured(
            f"{model.__name__} has no LtreeField. "
            "CladeNode subclasses must not remove the path field."
        )
    if len(ltree_fields) > 1:
        raise ImproperlyConfigured(
            f"{model.__name__} has multiple LtreeField instances. "
            "Only one LtreeField is allowed per CladeNode subclass."
        )
    return ltree_fields[0]


class PathLengthError(DataError):
    """A computed path is longer than the path field's ``max_length``.

    Raised by clade before any path is written, on every engine: SQLite
    would store the path, MariaDB in strict mode would refuse it, MariaDB
    in non-strict mode would truncate it, and PostgreSQL's ``ltree`` column
    ignores ``max_length`` altogether. ``CladeNode.save()`` runs inside a
    transaction, so the node's own write is rolled back with the refusal.

    A subclass of ``django.db.DataError``, the error Django raises when an
    engine refuses a value too long for its column.

    Attributes:
        model: The model of the node whose path is too long.
        pk: Primary key of that node.
        path: The refused path.
        max_length: The path field's ``max_length``.
        field_name: The path field's name.
    """

    def __init__(
        self, model: type[models.Model], pk: Any, path: str, field: LtreeField
    ) -> None:
        self.model = model
        self.pk = pk
        self.path = path
        self.max_length = field.max_length
        self.field_name = field.name
        depth = path.count(".") + 1
        # Without django-stubs, Model has no _meta (the metaclass sets it).
        label = model._meta.label  # type: ignore[reportAttributeAccessIssue]
        super().__init__(
            f"The path of {label} pk={pk} would be {len(path)} "
            f"characters at depth {depth}, over max_length={field.max_length} "
            f"of its path field {field.name!r}. Declare a longer path field on "
            f"{model.__name__}: {field.name} = lineage(max_length=...) "
            "(clade.fields.lineage)."
        )
