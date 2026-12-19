# Compatibility, support and deprecation

This page states which Python and Django versions clade supports, how long
it supports them, and how a public name changes. The rules come from
[DQ-022](https://gitlab.com/open-works/clade/-/work_items/134); versions
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
([DQ-007](https://gitlab.com/open-works/clade/-/work_items/7)).

(support-table)=
## Supported versions

| Version | Status | End of support in clade |
|---|---|---|
| Python 3.11 | Supported | October 2027 (announced in 0.9.0) |
| Python 3.12 | Supported | Not announced |
| Python 3.13 | Supported | Not announced |
| Python 3.14 | Supported | Not announced |
| Django 5.2 (long-term support) | Supported | Not announced |
| Django 6.1 (latest feature release) | Tested | — |

Python 3.14 needs Django 5.2.8 or later. The package requires Python 3.11
or later and Django 5.2 or later, with no upper bound. Its classifiers name the Django releases actually tested.

### What "supported" and "tested" mean

- **Supported**: the test suite runs on it, and a bug reported against it
  is fixed. Django support follows the long-term support release.
- **Tested**: the latest Django feature release runs the whole test suite
  in CI, on every merge request and release, so that clade is ready for
  the next long-term support release. A failure found there during
  development is fixed at once; a bug reported against it by a user is
  welcome but carries no commitment until the series it belongs to has its
  long-term support release.

The Django 6 series becomes supported with Django 6.2, its long-term
support release; clade already runs its tests on Django 6.

### Ending support

The end of support of a Python or Django version is announced at least 12
months ahead, in the CHANGELOG and in the table above. Support for a
version does not outlast the support of its own project: see the
[Python release schedule](https://devguide.python.org/versions/) and
[Django's supported versions](https://www.djangoproject.com/download/#supported-versions).

(deprecation-policy)=
## Deprecation policy

The policy covers the public API as defined in {ref}`api-public`. Internal
code may change in any release.

- A public name is never removed, nor changed in an incompatible way,
  without first emitting Python's `DeprecationWarning` for at least 12
  months.
- The removal happens in a minor release while clade is below 1.0, and in
  a major release from 1.0 on.
- Each deprecation is listed under *Deprecated* in the CHANGELOG, with the
  replacement and the earliest release that may remove the old name.
- A renamed name keeps the old one as a deprecated alias for the whole
  period.
- clade does not use Django's `RemovedInDjango…Warning` classes: they name
  Django releases, not clade's.

Python hides `DeprecationWarning` outside `__main__` by default. pytest
shows it; elsewhere, run with `-W default::DeprecationWarning` (or set
`PYTHONWARNINGS`) to see the warnings your project triggers.

The policy applies to every change from version 0.10.0, the first stable
release, changes made to follow Django included. Version 0.9.0, which
defined the public API, changed some signatures and refused some
configurations without a deprecation period; its upgrade notes in the
CHANGELOG list them.
