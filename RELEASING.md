# Releasing

This repository publishes the Python SDK (`bridle-sdk`, in `sdk/`) and keeps
the backend deployable from the same commit. Publishing uses PyPI trusted
publishing (OIDC), so no API token is stored in GitHub.

Both publish workflows are **manual** (`workflow_dispatch`). Nothing publishes
on push, merge, or tag creation. A maintainer starts a run from the Actions
tab and approves the protected environment before upload.

## Workflows

| Workflow | Target | Environment | Purpose |
|---|---|---|---|
| `.github/workflows/testpypi-dry-run.yml` | [TestPyPI](https://test.pypi.org/) | `testpypi` | Rehearse a release candidate; real PyPI is never touched |
| `.github/workflows/publish-sdk.yml` | [PyPI](https://pypi.org/) | `pypi` | Publish the real SDK release |

## Rehearse a release on TestPyPI

Do a TestPyPI dry-run before every real release, and for every release
candidate tag.

### One-time setup (owners)

1. On TestPyPI, add a trusted publisher for the project `bridle-sdk`. If the
   project does not exist there yet, add a pending publisher with the same
   values:
   - Owner: `Bridle-Stellar`
   - Repository: `Bridle-Backend`
   - Workflow: `testpypi-dry-run.yml`
   - Environment: `testpypi`
2. In this repository, create the environment `testpypi` (Settings >
   Environments) and add required reviewers. Every dry-run then waits for a
   maintainer's approval before it uploads.

### Procedure

1. Pick the candidate version. Use a PEP 440 pre-release version in
   `sdk/pyproject.toml`, for example `0.2.0rc1`, so a rehearsal can never
   collide with the final `0.2.0` on TestPyPI or PyPI:

   ```bash
   # edit sdk/pyproject.toml: version = "0.2.0rc1"
   ```

   TestPyPI and PyPI reject re-uploading the same version. Bump the
   pre-release number (`rc1` → `rc2`) for a new attempt, or rely on the
   workflow's `skip-existing: true` when only checking an existing upload.
   Do not edit a version that was already published to real PyPI.

2. Push the candidate commit/tag and let CI pass.
3. In GitHub, open **Actions → testpypi-dry-run → Run workflow**. Select the
   candidate tag or branch in **Use workflow from**, enter the version
   (for example `0.2.0rc1`), and run it.
4. Approve the `testpypi` environment deployment when prompted. The workflow
   checks that the input matches `sdk/pyproject.toml`, builds the sdist and
   wheel, runs `twine check --strict`, and uploads only to
   `https://test.pypi.org/legacy/`.
5. Verify the upload by installing the wheel from TestPyPI in a clean
   environment. TestPyPI does not host the dependencies, so keep PyPI as the
   extra index:

   ```bash
   python -m venv /tmp/bridle-sdk-test
   /tmp/bridle-sdk-test/bin/pip install \
     --index-url https://test.pypi.org/simple/ \
     --extra-index-url https://pypi.org/simple/ \
     bridle-sdk==0.2.0rc1
   /tmp/bridle-sdk-test/bin/python -c "import bridle_sdk; print(bridle_sdk.__all__)"
   ```

6. Record the result on the release issue or PR. If the rehearsal fails, fix
   it, bump the pre-release version if needed, and repeat.

This workflow never receives PyPI credentials and hardcodes the TestPyPI
repository URL, so it cannot publish to real PyPI.

## Publish the real release

Only after the TestPyPI rehearsal passes for the exact code you mean to ship:

1. Set the final version in `sdk/pyproject.toml` (for example `0.2.0`),
   update `CHANGELOG.md` (move the section out of "unreleased"), and open and
   merge a PR with those changes. CI must be green.
2. Tag the release commit and push the tag:

   ```bash
   git tag v0.2.0
   git push origin v0.2.0
   ```

3. One-time setup (owners): on PyPI, add a trusted publisher for
   `bridle-sdk` with owner `Bridle-Stellar`, repository `Bridle-Backend`,
   workflow `publish-sdk.yml`, environment `pypi`. In this repository,
   create the `pypi` environment with required reviewers.
4. In GitHub, open **Actions → publish-sdk → Run workflow** on the release
   tag and enter the version (`0.2.0`). Approve the `pypi` environment
   deployment.
5. Verify the published package:

   ```bash
   pip install --no-deps --index-url https://pypi.org/simple/ bridle-sdk==0.2.0
   ```

The publish workflows do not run the test suite themselves; CI (`.github/
workflows/ci.yml`) runs on the PR and must pass before you start either
workflow. See `CONTRIBUTING.md` for the local equivalents (`ruff check .`,
`ruff format --check .`, `mypy`, `pytest --cov`, and
`cd sdk && python -m pytest tests`).
