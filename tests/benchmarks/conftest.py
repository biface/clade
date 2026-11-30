# =============================================================================
# tests/benchmarks/conftest.py — Benchmark suite configuration (#111).
#
# The suite runs only with `-m benchmark` (tox -e benchmark locally on
# PostgreSQL, tox -e benchmark-mariadb-ci in CI); every other environment
# deselects it. pytest-benchmark is installed only in those environments,
# hence `optionalhook=True` below.
#
# Records the database engine in the JSON report, which pytest-benchmark
# does not do on its own, and drops the machine's host name from it: the
# reference runs are committed to the repository (docs/benchmarks/).
#
# Refs: DD-020 (#107), #111, #112
# =============================================================================

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

import django
import pytest

from tests.benchmarks._support import BENCH_SCHEMA

_ENGINE_KEY = pytest.StashKey[dict]()


def _clade_version() -> str:
    try:
        return version("django-clade")
    except PackageNotFoundError:  # pragma: no cover — tox always installs it
        return ""


def _database_version(connection) -> str:
    try:
        version = connection.get_database_version()
    except NotImplementedError:  # pragma: no cover — every supported backend has it
        return ""
    return ".".join(str(part) for part in version)


@pytest.fixture(scope="session", autouse=True)
def _record_engine(request, django_db_setup, django_db_blocker):
    """Store engine facts for ``pytest_benchmark_update_machine_info``.

    The report is written at session end, after the test database is
    gone, so the facts are read while it still exists.
    """
    from django.db import connection

    with django_db_blocker.unblock():
        vendor = connection.vendor
        if vendor == "mysql" and connection.mysql_is_mariadb:
            vendor = "mariadb"
        request.config.stash[_ENGINE_KEY] = {
            "engine": vendor,
            "server_version": _database_version(connection),
            "django": django.get_version(),
            "clade": _clade_version(),
            "bench_schema": BENCH_SCHEMA,
        }


@pytest.hookimpl(optionalhook=True)
def pytest_benchmark_update_machine_info(config, machine_info):
    machine_info.pop("node", None)
    machine_info["clade"] = config.stash.get(_ENGINE_KEY, {})
