# =============================================================================
# tests/test_public_api.py — The public surface of clade, pinned (#137).
#
# DA-021 (#133) defines the public API: the names listed in each public
# module's ``__all__``, the lookup names, the check identifiers, the options
# of ``manage.py clade_rebuild``, and the members of the public classes. This
# file holds that list as literal data: any addition, removal or rename shows
# as a failure here, and as a diff in the change that updates it.
#
# Members of the public classes are pinned by name and shape: ``property``,
# ``field``, ``manager``, ``class``, or the signature of a callable with its
# parameter names, kinds and defaults. Annotations are left out: the type
# checker guards them (#140), this file guards names and call shapes. A
# rename agreed in the consistency review (#138) updates the lists below and
# adds the deprecated alias next to the new name.
#
# Lazy names: ``CladeNode``, ``Affinity``, ``AffinityRule``,
# ``HeterogeneousAffinityError`` and the rebuild tools need the app registry.
# ``clade`` imports them on first access (PEP 562); before the registry is
# ready, the access raises Django's ``AppRegistryNotReady``. That case runs
# in a subprocess, since the registry of this one is already loaded.
#
# Reference documentation (#145): ``docs/source/reference/api.md`` documents
# exactly the public names, through its ``auto*`` directives, with the lookup
# names and the options of ``clade_rebuild``; ``reference/checks.md`` names
# every check identifier. The internals page is free to document anything.
#
# Refs: DA-021 (#133), DQ-022 (#134), #122, #125, #137, #138, #145
# =============================================================================

import ast
import dataclasses
import importlib
import inspect
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from django.core.management.base import BaseCommand
from django.db import models
from django.db.models.manager import ManagerDescriptor

import clade
from clade.fields import LtreeField
from clade.management.commands.clade_rebuild import Command as RebuildCommand

# -----------------------------------------------------------------------------
# Expected surface
# -----------------------------------------------------------------------------

EXPECTED_ALL = {
    "clade": {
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
    },
    "clade.models": {"CladeNode"},
    "clade.managers": {"NodeManager", "NodeQuerySet"},
    "clade.fields": {
        "LtreeField",
        "ConditionalAlterField",
        "AddPathGistIndex",
        "PathLengthError",
        "lineage",
        "descent",
        "get_path_field",
    },
    "clade.affinity": {
        "AffinityRule",
        "Affinity",
        "HeterogeneousAffinityError",
        "affinities_of",
        "affinities_of_grouped",
    },
    "clade.rebuild": {
        "rebuild_paths",
        "rebuild_affinities",
        "PathReport",
        "ChannelReport",
        "AffinityReport",
    },
    # Internal module, apart from ADOPT (DA-021).
    "clade.deletion": {"ADOPT"},
}

# Imported by ``clade`` on first access: they need the app registry.
LAZY_NAMES = {
    "CladeNode": "clade.models",
    "Affinity": "clade.affinity",
    "AffinityRule": "clade.affinity",
    "HeterogeneousAffinityError": "clade.affinity",
    "rebuild_paths": "clade.rebuild",
    "rebuild_affinities": "clade.rebuild",
}

_RULE_INIT = "(self, local_field, *, to, target_field, channel, shared=False)"

# Public members of the public classes: own attributes whose name does not
# start with an underscore, plus ``__init__`` where its parameters are public.
EXPECTED_MEMBERS = {
    "clade.models.CladeNode": {
        "objects": "manager",
        "parent": "field",
        "parent_id": "field",
        "path": "field",
        "Meta": "class",
        "save": "(self, *args, **kwargs)",
        "clean": "(self)",
        "root": "property",
        "is_root": "property",
        "is_leaf": "property",
        "ancestors": "(self)",
        "descendants": "(self)",
        "siblings": "(self)",
        "piblings": "(self)",
        "niblings": "(self)",
        "cousins": "(self, *, degree=2)",
        "affinities": "(self, *, channel=None)",
        "affinities_grouped": "(self, *, channel=None)",
    },
    "clade.managers.NodeQuerySet": {
        "ancestors_of": "(self, node)",
        "descendants_of": "(self, node)",
        "siblings_of": "(self, node)",
        "root_of": "(self, node)",
        "piblings_of": "(self, node)",
        "niblings_of": "(self, node)",
        "cousins_of": "(self, node, *, degree=2)",
    },
    "clade.managers.NodeManager": {
        "get_queryset": "(self)",
        "ancestors_of": "(self, node)",
        "descendants_of": "(self, node)",
        "siblings_of": "(self, node)",
        "root_of": "(self, node)",
        "piblings_of": "(self, node)",
        "niblings_of": "(self, node)",
        "cousins_of": "(self, node, *, degree=2)",
        "affinities_of": "(self, node, *, channel=None)",
        "affinities_of_grouped": "(self, node, *, channel=None)",
    },
    "clade.affinity.AffinityRule": {
        "__init__": _RULE_INIT,
        "get_target_model": "(self)",
    },
    "clade.rebuild.PathReport": {"drift": "property"},
    "clade.rebuild.ChannelReport": {"drift": "property"},
    "clade.rebuild.AffinityReport": {"drift": "property"},
}

# Fields of the report dataclasses, in constructor order.
EXPECTED_REPORT_FIELDS = {
    "clade.rebuild.PathReport": [
        "model",
        "nodes",
        "drifted",
        "written",
        "unreached",
        "too_long",
        "depth",
        "headroom",
    ],
    "clade.rebuild.ChannelReport": [
        "direct_missing",
        "direct_stale",
        "derived_missing",
        "derived_stale",
        "orphans",
    ],
    "clade.rebuild.AffinityReport": ["channels", "pruned"],
}

EXPECTED_LOOKUPS = {"descendant_of", "ancestor_of", "descends_from"}

EXPECTED_CHECK_IDS = {
    "clade.E001",
    "clade.E002",
    "clade.E003",
    "clade.E004",
    "clade.E005",
    "clade.E006",
    "clade.W001",
}

# ``--model`` is public as well: documented since #122, left out of DA-021's
# list by an oversight in the writing.
EXPECTED_REBUILD_OPTIONS = {"--model", "--check", "--prune"}


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------


def _resolve(dotted: str):
    """The class named by *dotted* (``module.Class``)."""
    module, _, name = dotted.rpartition(".")
    return getattr(importlib.import_module(module), name)


def _signature(func) -> str:
    """*func*'s signature without annotations: names, kinds and defaults."""
    sig = inspect.signature(func)
    params = [p.replace(annotation=p.empty) for p in sig.parameters.values()]
    return str(sig.replace(parameters=params, return_annotation=sig.empty))


def _shape(cls, name: str) -> str:
    """What the member *name* of *cls* is, in the terms of EXPECTED_MEMBERS."""
    raw = inspect.getattr_static(cls, name)
    if isinstance(raw, property):
        return "property"
    if isinstance(raw, ManagerDescriptor):
        return "manager"
    if inspect.isclass(raw):
        return "class"
    if issubclass(cls, models.Model):
        attnames = {f.name for f in cls._meta.get_fields()} | {
            getattr(f, "attname", f.name) for f in cls._meta.get_fields()
        }
        if name in attnames:
            return "field"
    member = getattr(cls, name)
    if inspect.isfunction(member) or inspect.ismethod(member):
        return _signature(member)
    return f"attribute ({type(raw).__name__})"


def _public_members(cls) -> dict[str, str]:
    """Own public members of *cls*, with their shape.

    Dataclass fields are left to EXPECTED_REPORT_FIELDS: a field with a
    default also appears as a class attribute.
    """
    skip = (
        {f.name for f in dataclasses.fields(cls)}
        if dataclasses.is_dataclass(cls)
        else set()
    )
    names = {n for n in vars(cls) if not n.startswith("_")} - skip
    if "__init__" in vars(cls) and not dataclasses.is_dataclass(cls):
        names.add("__init__")
    return {name: _shape(cls, name) for name in names}


# -----------------------------------------------------------------------------
# Module exports
# -----------------------------------------------------------------------------


@pytest.mark.parametrize("module_name", sorted(EXPECTED_ALL))
def test_all_is_pinned(module_name):
    """Each public module's ``__all__`` is exactly the expected list."""
    module = importlib.import_module(module_name)
    assert set(module.__all__) == EXPECTED_ALL[module_name]
    assert len(module.__all__) == len(set(module.__all__)), "duplicate name"


@pytest.mark.parametrize("module_name", sorted(EXPECTED_ALL))
def test_all_names_resolve(module_name):
    """Every name of ``__all__`` is an attribute of its module."""
    module = importlib.import_module(module_name)
    missing = [n for n in module.__all__ if not hasattr(module, n)]
    assert missing == []


def test_top_level_names_are_the_submodule_objects():
    """``clade.X`` is the very object its submodule defines."""
    sources = {
        name: module
        for module, names in EXPECTED_ALL.items()
        if module != "clade"
        for name in names
    }
    for name in clade.__all__:
        module = importlib.import_module(sources[name])
        assert getattr(clade, name) is getattr(module, name), name


def test_lazy_names_are_listed_by_dir():
    """``dir(clade)`` shows the names imported on first access."""
    assert set(clade.__all__) <= set(dir(clade))


def test_unknown_top_level_name_raises_attribute_error():
    """A name clade does not define raises the usual AttributeError."""
    with pytest.raises(AttributeError, match="no attribute 'NotAName'"):
        getattr(clade, "NotAName")


def test_star_import_gives_the_public_names():
    """``from clade import *`` binds exactly ``clade.__all__``."""
    namespace: dict = {}
    exec("from clade import *", namespace)
    namespace.pop("__builtins__")
    assert set(namespace) == EXPECTED_ALL["clade"]


_BEFORE_REGISTRY = """
import clade
from clade import ADOPT, LtreeField, lineage, descent  # need no registry
for name in {names!r}:
    try:
        getattr(clade, name)
    except Exception as error:
        print(name, type(error).__name__)
    else:
        print(name, "imported")
"""


def test_lazy_names_need_the_app_registry():
    """Before ``django.setup()``, a lazy name raises AppRegistryNotReady.

    The rest of the top level imports without the registry, as Django
    needs when it imports the application package during setup.
    """
    names = sorted(LAZY_NAMES)
    root = Path(__file__).resolve().parent.parent
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "tests.settings",
        "PYTHONPATH": os.pathsep.join(p for p in sys.path if p),
    }
    result = subprocess.run(
        [sys.executable, "-c", _BEFORE_REGISTRY.format(names=names)],
        capture_output=True,
        text=True,
        cwd=root,
        env=env,
        check=True,
    )
    assert result.stdout.split("\n")[:-1] == [
        f"{name} AppRegistryNotReady" for name in names
    ]


# -----------------------------------------------------------------------------
# Members of the public classes
# -----------------------------------------------------------------------------


@pytest.mark.parametrize("dotted", sorted(EXPECTED_MEMBERS))
def test_public_members_are_pinned(dotted):
    """Names and shapes of a public class's own public members."""
    assert _public_members(_resolve(dotted)) == EXPECTED_MEMBERS[dotted]


@pytest.mark.parametrize("dotted", sorted(EXPECTED_REPORT_FIELDS))
def test_report_fields_are_pinned(dotted):
    """Fields of the rebuild reports, in constructor order."""
    fields = [f.name for f in dataclasses.fields(_resolve(dotted))]
    assert fields == EXPECTED_REPORT_FIELDS[dotted]


# -----------------------------------------------------------------------------
# Lookups, check identifiers, command options
# -----------------------------------------------------------------------------


def test_lookup_names_are_pinned():
    """The lookups clade adds to the path field."""
    added = set(LtreeField.get_lookups()) - set(models.CharField.get_lookups())
    assert added == EXPECTED_LOOKUPS


def _check_ids_in_source() -> set[str]:
    """Every literal ``id="clade.…"`` keyword in the package's sources."""
    found = set()
    for path in Path(clade.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.keyword)
                and node.arg == "id"
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                and node.value.value.startswith("clade.")
            ):
                found.add(node.value.value)
    return found


def test_check_ids_are_pinned():
    """The system check identifiers clade can emit."""
    assert _check_ids_in_source() == EXPECTED_CHECK_IDS


def _option_strings(command: BaseCommand) -> set[str]:
    """Long option strings of *command*'s parser."""
    parser = command.create_parser("manage.py", "command")
    return {
        option
        for action in parser._actions
        for option in action.option_strings
        if option.startswith("--")
    }


def test_rebuild_command_options_are_pinned():
    """Options of ``clade_rebuild`` beyond those every command has."""
    own = _option_strings(RebuildCommand()) - _option_strings(BaseCommand())
    assert own == EXPECTED_REBUILD_OPTIONS


# -----------------------------------------------------------------------------
# Reference documentation (#145)
# -----------------------------------------------------------------------------

_REFERENCE = Path(__file__).resolve().parent.parent / "docs" / "source" / "reference"

_AUTODOC = re.compile(
    r"^\.\. auto(?:class|function|data|exception):: +(\S+)", re.MULTILINE
)


def _documented_objects() -> set[str]:
    """Dotted names of the objects ``api.md`` documents through autodoc."""
    return set(_AUTODOC.findall((_REFERENCE / "api.md").read_text(encoding="utf-8")))


def test_api_reference_documents_exactly_the_public_names():
    """``api.md`` documents each public name once, from its submodule, and
    nothing internal. The names of ``clade`` itself are those of its
    submodules (``test_top_level_names_are_the_submodule_objects``)."""
    expected = {
        f"{module}.{name}"
        for module, names in EXPECTED_ALL.items()
        if module != "clade"
        for name in names
    }
    assert _documented_objects() == expected


def test_api_reference_names_the_lookups_and_command_options():
    """The lookup names and the options of ``clade_rebuild`` appear in
    ``api.md``, between backquotes."""
    text = (_REFERENCE / "api.md").read_text(encoding="utf-8")
    for name in EXPECTED_LOOKUPS | EXPECTED_REBUILD_OPTIONS:
        assert f"`{name}" in text, name


def test_checks_reference_names_every_check_id():
    """``checks.md`` describes every check identifier clade can emit."""
    text = (_REFERENCE / "checks.md").read_text(encoding="utf-8")
    for check_id in EXPECTED_CHECK_IDS:
        assert f"`{check_id}`" in text, check_id
