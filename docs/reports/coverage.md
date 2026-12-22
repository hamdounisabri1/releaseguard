# Coverage report

Measured on 22 Dec 2026 at commit `9a58191` (plus the coverage configuration of SCRUM-105). CI uploads fresh reports on every run as the artifacts `coverage-backend` (`coverage.xml`) and `coverage-frontend` (`coverage/`, with the HTML report).

## Frontend (Vitest, v8 provider)

Command: `cd frontend && pnpm test --coverage` (337 tests passed). Scope: `app`, `components`, `hooks`, `lib`, `services` (shadcn primitives in `components/ui` and tests excluded).

| Metric | Covered | Total | % |
|---|---|---|---|
| Statements | 1524 | 1775 | 85.85 |
| Branches | 1348 | 1618 | 83.31 |
| Functions | 466 | 568 | 82.04 |
| Lines | 1385 | 1590 | 87.10 |

Lines per folder:

| Folder | Covered | Total | % |
|---|---|---|---|
| `components` | 1151 | 1297 | 88.7 |
| `services` | 183 | 187 | 97.9 |
| `lib` | 51 | 56 | 91.1 |
| `app` (route files) | 0 | 42 | 0.0 (pages are covered through their components) |
| `hooks` | 0 | 8 | 0.0 |

## Backend (pytest-cov)

Command: `cd backend && uv run pytest --cov=app --cov-report=xml --cov-report=term`.

**Pending the first CI run.** The local measurement could not run: the test Postgres container needs Docker Desktop, which was not running on the machine that built this report, so the suite stopped at its first database fixture. The `backend` job of `ci.yml` now produces the numbers; copy the totals and the per-package table here from the `coverage-backend` artifact of the first run on `main`.
