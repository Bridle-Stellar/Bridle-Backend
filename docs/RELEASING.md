# Releasing Bridle Backend and `bridle-sdk`

Bridle Backend and its Python client SDK (`bridle-sdk`) are versioned together
in this repository. Releases are **manual only**: nothing is published on push
or merge.

> **Maintainer approval required:** Never publish a release or trigger
> [`publish-sdk.yml`](../.github/workflows/publish-sdk.yml) without explicit
> maintainer approval. The `pypi` GitHub Actions environment is configured with
> required reviewers so every PyPI upload waits for maintainer sign-off before
> publishing.

---

## One-time setup (maintainers)

Before the first PyPI release, a maintainer must configure Trusted Publishing
(OIDC) — no PyPI API token is stored in this repository:

1. **PyPI:** Add a trusted publisher for the project `bridle-sdk`:
   - **Owner:** `Bridle-Stellar`
   - **Repository:** `Bridle-Backend`
   - **Workflow:** `publish-sdk.yml`
   - **Environment:** `pypi`
2. **GitHub:** In repository **Settings > Environments**, create an environment
   named `pypi` and add **Required reviewers** so the `publish` job pauses for
   maintainer approval before uploading to PyPI.

---

## Release checklist

Follow these steps in order for a release of version `X.Y.Z` (for example,
`0.2.0`):

### 1. Verify CI and local checks on `main`

Ensure `main` is up to date and all checks pass:

```bash
ruff check .
ruff format --check .
mypy
pytest --cov
cd sdk && pip install ".[test]" && python -m pytest tests
```

If the release changes the relay flow, signing, or decoders, also run the opt-in
testnet integration tests (see [INTEGRATION_TESTING.md](INTEGRATION_TESTING.md)).

### 2. Bump versions and update `CHANGELOG.md`

Bridle Backend and `bridle-sdk` share the same version number:

1. Update `version` in [`app/main.py`](../app/main.py) (`FastAPI(..., version="X.Y.Z")`).
2. Update `version` in [`sdk/pyproject.toml`](../sdk/pyproject.toml) (`[project] version = "X.Y.Z"`).
3. Update [`CHANGELOG.md`](../CHANGELOG.md):
   - Change the `## [X.Y.Z] - unreleased` heading to `## [X.Y.Z] - YYYY-MM-DD`.
   - Confirm the comparison link at the bottom points to `...vX.Y.Z`.
   - Note the target Bridle Contract version if applicable.
4. Open a PR for the version/changelog bump, get maintainer review, and merge it
   to `main`.

### 3. Dry run: build, validate, and upload to TestPyPI

Before tagging or publishing to PyPI, verify the SDK distribution locally and
against [TestPyPI](https://test.pypi.org/):

1. Build the sdist and wheel and run strict metadata checks (the same commands
   run by the `build` job in `publish-sdk.yml`):

   ```bash
   cd sdk
   rm -rf dist/
   python -m pip install --upgrade pip build twine
   python -m build
   twine check --strict dist/*
   ```

2. Upload the built artifacts to TestPyPI (requires a TestPyPI API token in
   `~/.pypirc` or `TWINE_USERNAME=__token__` / `TWINE_PASSWORD=<testpypi-token>`):

   ```bash
   twine upload --repository testpypi dist/*
   ```

3. Verify the package installs cleanly from TestPyPI in a fresh virtual
   environment:

   ```bash
   python -m venv /tmp/bridle-testpypi
   source /tmp/bridle-testpypi/bin/activate   # .venv\Scripts\activate on Windows
   pip install --index-url https://test.pypi.org/simple/ \
     --extra-index-url https://pypi.org/simple/ \
     "bridle-sdk==X.Y.Z"
   python -c "import bridle_sdk; print(bridle_sdk.__file__)"
   ```

4. Clean up the temporary environment and local `sdk/dist/` directory.

### 4. Tag the release on `main`

After maintainer approval and a passing dry run, create and push an annotated
git tag on the release commit on `main`:

```bash
git checkout main
git pull origin main
git tag -a vX.Y.Z -m "Release vX.Y.Z"
git push origin vX.Y.Z
```

### 5. Publish `bridle-sdk` via GitHub Actions (`publish-sdk.yml`)

1. Open the repository's **Actions** tab and select the **`publish-sdk`**
   workflow ([`.github/workflows/publish-sdk.yml`](../.github/workflows/publish-sdk.yml)).
2. Click **Run workflow**:
   - **Branch:** `main` (or the `vX.Y.Z` tag).
   - **`version`:** `X.Y.Z` — must match `version` in `sdk/pyproject.toml`
     exactly, or the `Check the version matches` step will fail.
3. The **`build`** job runs on `ubuntu-latest` with Python 3.12:
   - Verifies `sdk/pyproject.toml` matches the `version` input.
   - Runs `python -m build` and `twine check --strict dist/*`.
   - Uploads `sdk/dist/` as the `sdk-dist` workflow artifact.
4. The **`publish`** job waits for maintainer approval on the **`pypi`**
   environment. A maintainer reviews the build logs/artifacts and approves the
   deployment.
5. Once approved, `pypa/gh-action-pypi-publish@release/v1` publishes the
   `sdk-dist` artifacts to PyPI using OIDC trusted publishing.

### 6. Verify the release and create the GitHub Release

1. Confirm `bridle-sdk` `X.Y.Z` is live on
   [PyPI](https://pypi.org/project/bridle-sdk/) and installs cleanly:

   ```bash
   pip install "bridle-sdk==X.Y.Z"
   ```

2. Create a GitHub Release for tag `vX.Y.Z` using the corresponding section of
   [`CHANGELOG.md`](../CHANGELOG.md) as the release notes.
