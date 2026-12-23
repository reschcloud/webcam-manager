# 0044 – The Python version of the image is the tested one

- Status: accepted
- Date: 2026-12-23

## Context

ADR 0002 names Python 3.12, and the CI tested 3.12 and 3.13 with the newest dependencies.
Dependabot had moved the image to Python 3.15 on its own. Thus, the image contained a
combination of Python and locked packages that no test had used.

## Decision

- The code supports Python 3.12 and newer (`requires-python`, Ruff target).
- The image uses one version, now 3.15. The CI runs all tests on this version with
  `requirements.lock`, and on 3.12 with the newest dependencies. It fails if `Dockerfile` and
  `ci.yml` name different versions.
- The CI starts the image and checks it with `scripts/smoke-test.sh`.
- Dependabot proposes new digests of the same Python version, but no new minor or major
  version. Such a step is a deliberate change of `Dockerfile` and `ci.yml`.

## Consequences

- A package without a wheel for the Python version of the image, or a change in the standard
  library, fails in the CI and not on the server of a user.
- PyYAML 6.0.3 has no wheel with C code for 3.15. pip builds the pure Python variant. It is
  slower, but the app does not read YAML: only Uvicorn can use it for a log configuration.

## Alternatives

- Go back to 3.12: it gets security fixes only until 2028, and all current installations
  already run 3.15 without a known problem.
- Test each version from 3.12 to 3.15: more CI time without a user of the versions in between.
