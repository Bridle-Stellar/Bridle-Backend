# Dependency updates

Dependabot checks dependencies weekly. Review its pull requests weekly for
all configured targets: Python dependencies at `/` and `/sdk`, Docker, and
GitHub Actions.

## Review process

- A repository maintainer reviews and approves each dependency update PR.
- Check release notes, compatibility, and relevant security advisories.
- Require the relevant CI checks to pass before merging.
- The backend dependency-audit job must pass for changes to its Python
  lock files. Resolve compatibility or security concerns before merging.

## Lock files

The backend lock files, `requirements.lock` and
`requirements-dev.lock`, are generated from `requirements.txt` and
`requirements-dev.txt`; never edit them by hand. When `requirements.txt`
changes, regenerate `requirements.lock`; when `requirements-dev.txt` changes,
regenerate `requirements-dev.lock` using the `uv pip compile` commands in the
[README's Dependencies section](../README.md#dependencies).
Preserve hash pinning and the generated-file comments.

The `/sdk` target has its own dependency declarations and CI tests; review
SDK updates against the SDK and integration jobs. For Docker base-image
updates, inspect upstream release notes and verify the image builds with
`docker build -t bridle-backend .`; this repository has no dedicated Docker
build job. Review GitHub Actions updates in the context of the workflows
they affect and require repository CI to pass. These updates do not change
the backend lock files.
