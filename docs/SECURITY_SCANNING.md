# Security Scanning

This document describes the Docker image vulnerability scanning process and policies.

## Docker Image Scan (Trivy)

The CI pipeline includes automated vulnerability scanning of the Docker image using [Trivy](https://github.com/aquasecurity/trivy), an open-source vulnerability scanner maintained by Aqua Security.

### Purpose

Vulnerabilities in the base image (`python:3.12-slim`) and OS packages are invisible to Python dependency scanning (`pip-audit`). The Docker image scan catches:

- Base OS package vulnerabilities (glibc, openssl, etc.)
- System library issues not covered by application-level scanning
- Supply-chain vulnerabilities in pre-compiled binaries

### Severity Threshold

**The build fails on HIGH or CRITICAL severity vulnerabilities.**

| Severity | Action |
|---|---|
| **CRITICAL** | Must fix or document exception before merge |
| **HIGH** | Must fix or document exception before merge |
| **MEDIUM** | Logged but does not fail the build |
| **LOW** | Logged but does not fail the build |

### Scan Triggers

The Trivy scan runs:

- On every push to `main` with changes to:
  - `Dockerfile`
  - `requirements.lock` (Python dependencies)
  - `app/`, `migrations/`, `alembic.ini` (application code)

- On every pull request with the same paths

### Exceptions and Mitigation

**Current exceptions:** None. All identified HIGH and CRITICAL issues should be addressed.

**Fixing process:**

1. **For base image issues:** Update `FROM python:3.12-slim` to a newer patch version that includes fixes.
2. **For OS package issues:** Add a `RUN apt-get update && apt-get install -y --only-upgrade <package>` step if the fix is backported.
3. **If no fix exists:** Document the exception here with:
   - CVE identifier(s)
   - Affected package
   - Risk assessment and why it does not apply to Bridle
   - Expected fix timeline or link to upstream issue

Exceptions must be:
- Explicitly documented here with technical justification
- Reviewed before merge
- Monitored for fixes upstream

### Reports and Artifacts

Scan results are uploaded as:

- **SARIF format** for GitHub's Security tab: provides issue tracking and timeline in the Code Security and Analysis dashboard
- **Artifact**: retained for 90 days at the job's summary page

Both show:
- Vulnerability ID (CVE, GHSA, etc.)
- Affected package and version
- Severity
- Description and links

### Process

The workflow:

1. Builds the Docker image (`docker build -t bridle-backend:scan .`)
2. Runs Trivy in SARIF format, scanning for HIGH and CRITICAL issues
3. Uploads results to GitHub's Security tab (visible at repository → Security → Code scanning alerts)
4. Runs Trivy in table format and fails if any HIGH or CRITICAL issues are found
5. Stores the SARIF report as an artifact

### Local Scanning

To scan an image locally:

```bash
# Install Trivy (https://github.com/aquasecurity/trivy#installation)
trivy image --severity HIGH,CRITICAL bridle-backend:scan

# Generate SARIF for analysis
trivy image --format sarif --output trivy-results.sarif bridle-backend:scan
```

### Dependency Audit

Python application dependencies are scanned separately via `pip-audit` (see the `audit` job in `.github/workflows/ci.yml`). The two scanning approaches are complementary:

- **pip-audit**: Python packages in `requirements.lock`
- **Trivy**: OS packages and the base image in the container

### Related Docs

- [docs/DEPLOYMENT.md](DEPLOYMENT.md): production settings and image building
- [.github/workflows/ci.yml](../.github/workflows/ci.yml): full CI/CD configuration
- [CONTRIBUTING.md](../CONTRIBUTING.md): development and testing workflow
