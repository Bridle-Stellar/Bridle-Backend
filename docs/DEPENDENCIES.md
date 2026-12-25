# Dependency update policy

Dependabot opens update pull requests weekly for the Python dependencies
in the repository root and in `sdk/` (at most five open pull requests
each), the Docker base image, and the GitHub Actions used in workflows.
A maintainer reviews and approves every dependency update, as with any
other pull request; CI must be green before it merges.

`requirements.txt` and `requirements-dev.txt` hold readable version
ranges. `requirements.lock` and `requirements-dev.lock` are the exact,
hash-pinned sets CI installs, and are never edited by hand. Dependabot
bumps the ranges, so after any range change — including a Dependabot
bump — regenerate both locks before merging, keeping the two-line
generated comment at the top of each file:

```bash
uv pip compile requirements.txt --universal --python-version 3.11 --generate-hashes --no-header -o requirements.lock
uv pip compile requirements-dev.txt --universal --python-version 3.11 --generate-hashes --no-header -o requirements-dev.lock
```

When reviewing an update, check the release notes for breaking changes
and any security advisories. Python lock changes must pass the
dependency audit, which runs `pip-audit` against both lock files.
SDK updates are reviewed against the SDK and integration CI jobs and
do not change the backend locks. Docker base-image updates are verified
by the CI `docker image` job, which builds the image and smoke-tests
`/health` and `/ready`, and by the Trivy image scan. GitHub Actions
updates are reviewed against the workflows they touch.
