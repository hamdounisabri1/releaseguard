# Trivy report

Scanner: Trivy `0.77.0` (the version pinned in `ci.yml` and `release.yml`), vulnerabilities only (`--scanners vuln`), `--severity HIGH,CRITICAL --ignore-unfixed --ignorefile .trivyignore.yaml`. A finding fails the build (`--exit-code 1`), so a green `images` job means no fixable HIGH or CRITICAL finding.

**Pending the first release artifacts.** A local scan was not possible on 22 Dec 2026: Docker Desktop was not running, so the three images (`backend`, `worker`, `frontend`) could not be built. No results are recorded here rather than guessing them.

| Image | HIGH | CRITICAL | Source |
|---|---|---|---|
| backend | pending | pending | artifact `trivy-backend` of the first `release.yml` run |
| worker | pending | pending | artifact `trivy-worker` |
| frontend | pending | pending | artifact `trivy-frontend` |

To fill it in: take the table from each `trivy-<image>` artifact, keep only the vulnerability rows (package, id, severity, installed and fixed version), and check that it holds no hostnames, IP addresses, internal URLs or secret findings before committing. Accepted exceptions, if any, are in `.trivyignore.yaml`.
