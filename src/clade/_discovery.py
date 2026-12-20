# =============================================================================
# clade/_discovery.py — Shared concrete-subclass discovery helper.
#
# Factored out of clade/apps.py (originally a local function inside
# CladeConfig.ready()) so that clade/affinity.py can reuse the same
# traversal for Meta.affinity_rules discovery, without duplicating the
# logic or importing apps.py at module level.
#
# Internal use only — not re-exported from clade/__init__.py.
#
# cls.__subclasses__() also holds classes declared outside the project's
# app registry — typically under django.test.utils.isolate_apps() — until
# the garbage collector frees them, which depends on the interpreter
# (observed with Python 3.14). The system checks want them (their tests
# declare faulty models that way); the Affinity registry and clade_rebuild
# must not see them: iter_installed_subclasses() (#122).
#
# Refs: DD-005 (#5), DD-013 (#40), #122
# =============================================================================

from __future__ import annotations

from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from django.db.models import Model


def iter_concrete_subclasses(cls: type[Model]) -> Iterator[type[Model]]:
    """Yield every concrete (non-abstract) subclass of *cls*, recursively.

    Used to discover already-loaded concrete models at ``AppConfig.ready()``
    time — complements ``class_prepared`` for models declared afterwards
    (dynamic models, test factories).
    """
    for sub in cls.__subclasses__():
        # Without django-stubs, Model has no _meta (the metaclass sets it).
        if not sub._meta.abstract:  # type: ignore[reportAttributeAccessIssue]
            yield sub
        yield from iter_concrete_subclasses(sub)


def iter_installed_subclasses(cls: type[Model]) -> Iterator[type[Model]]:
    """Yield the concrete subclasses of *cls* installed in the project.

    The subclasses registered in Django's app registry (``django.apps.apps``),
    proxies left out: the models whose tables the project has. A class
    declared in another registry (``isolate_apps()``) is skipped, whether
    or not the garbage collector has freed it yet.
    """
    from django.apps import apps

    for model in iter_concrete_subclasses(cls):
        # Without django-stubs, Model has no _meta (the metaclass sets it).
        meta = model._meta  # type: ignore[reportAttributeAccessIssue]
        if meta.apps is apps and not meta.proxy:
            yield model
