# =============================================================================
# tests/test_typing.py — clade ships its type information (#140).
#
# DA-021 (#133) makes clade a typed package: the ``py.typed`` marker of
# PEP 561 tells a type checker to read clade's own annotations instead of
# treating the package as untyped. The annotations themselves are guarded by
# basedpyright (``tox -e basedpyright`` and ``basedpyright-nostubs``), not by
# this file; it pins the marker, which no checker run over ``src/`` would
# notice missing.
#
# Refs: DA-021 (#133), #140
# =============================================================================

from importlib.resources import files


def test_package_ships_py_typed_marker():
    """``clade`` carries the PEP 561 marker next to its ``__init__``."""
    marker = files("clade").joinpath("py.typed")
    assert marker.is_file()


def test_py_typed_marker_is_empty():
    """An empty marker declares the whole package typed (PEP 561).

    The marker may otherwise hold ``partial\\n``, which declares a partial
    stub package: clade is not one.
    """
    marker = files("clade").joinpath("py.typed")
    assert marker.read_text(encoding="utf-8") == ""
