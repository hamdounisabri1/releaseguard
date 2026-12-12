---
paths:
  - "backend/app/services/ai*"
  - "backend/app/services/ai/**"
  - "backend/app/worker/*ai*"
  - "backend/app/worker/**/*ai*"
  - "backend/app/schemas/ai*"
---

# AI assistant rules

## Boundary
- AI **explains and recommends only**. It never approves, dispatches, rolls back, or picks commands, repositories, refs or targets. No tool use and no function calling that touches operations.
- AI runs only as a **worker job** (`jobs.kind` = `ai_analysis` or `ai_release_notes`). `transition()` enqueues an analysis when a deployment becomes Failed or Unhealthy and AI is enabled. A deployment never waits on AI, and a provider outage never changes deployment state.
- If `AI_API_KEY` is empty, AI is disabled and every other feature works normally.

## AIService
- Everything goes through `AIService` (provider adapter chosen by `AI_PROVIDER` and `AI_MODEL`). No direct provider SDK calls elsewhere.
- Code: package `backend/app/services/ai/`. `providers.py` has `AIProvider` (Protocol), `AIRequest`, `AIProviderError(code)` (`timeout`/`refused`/`truncated`/`empty`/`provider_error`) and `AnthropicProvider` (official SDK, explicit `AI_API_KEY`, fixed `base_url`, `max_retries=0` and the whole call bounded by `asyncio.timeout` (the SDK's timeout is per phase) so no `ANTHROPIC_*` env var can redirect it and a call fits in the job lease (Settings refuses `AI_TIMEOUT_SECONDS` ≥ 90% of `WORKER_JOB_LEASE_SECONDS`); the `anthropic`/`httpx2` loggers are pinned to WARNING, since at DEBUG they log the prompt; structured output via `output_config`; tests inject a stub client). `service.py` has `AIService` (`enabled`; `complete()` returns `None` when disabled and an `AIOutcome` with a reason code instead of raising) and `build_ai_service(settings)`. Never log or store the prompt, the raw output or exception text.
- Methods: `analyze_deployment_failure`, `summarize_pipeline_logs`, `generate_release_notes`, and (`p2`, SCRUM-85) `compare_deployment_failures`.
- If the provider is Claude, load the **`claude-api`** skill before writing provider code (model IDs, SDK usage, structured output).

## Input safety
- **Sanitize before sending:** redact tokens, keys, passwords, connection strings, emails and private keys. Cap the size. Send only relevant excerpts (the failed step and its surrounding lines).
- Code: `app/services/ai/sanitizer.py`, `sanitize_log(raw, max_chars=8000, context=20) -> SanitizedLog(text, truncated)` is the only way logs reach a prompt. Order: keep the last 1,000,000 chars **from a line boundary** (the line the cut fell in is dropped: its secret may have lost its prefix), strip ANSI, **redact the whole text** (never an excerpt: a key spans lines), excerpt (first `##[error]` / `Error:` / `FAILED` / `Process completed with exit code` / `Traceback` ± 20 lines, else the last 60), cap at a line boundary (`… [truncated]`; a wide window narrows to keep the failure line). Redacted (`[REDACTED]`): private-key blocks (PEM, PGP and SSH2; base64-encoded `LS0tLS1CRUdJT…`; unterminated: everything up to the next failure line, plus long base64 lines right after it; with the BEGIN cut off: every base64, checksum, blank or header line above the orphan END, indented or timestamp-prefixed included), GitHub `gh[pousr]_` / `github_pat_`, `sk-ant-` / `sk-` (`sk-proj-` too), Stripe `[sr]k_live_`/`_test_`, Google `AIza`, GitLab `glpat-`, npm `npm_`, PyPI `pypi-AgE`, Docker `dckr_pat_`, AWS `AKIA`/`ASIA`, Slack `xox*` and webhook URLs, `whsec_`, SendGrid `SG.`, JWTs, `Authorization:` values of any scheme (to the closing quote or end of line), signed-URL `sig=`/`Signature=`, `curl -u`, `-p` after a `login` or `mysql`, `Bearer …`, `scheme://userinfo@` (a linear scan up to the last `@` of the non-space run, no length cap, so `/` or `@` in a password is taken), `Cookie:`/`Set-Cookie:`, `*_COOKIE=`, `cookies=`/`"cookies":`, `passphrase` and `::add-mask::` (the rest of the line), `password|passwd|pwd|pass|_auth|secret|token|credential(s)|private_key|api_key|access_key|account_key` assignments (`=`, `:`, `=>`, `:=`; also quoted with escaped quotes, escaped JSON `\"`, `NAME_SUFFIX=`) and flags with a space (`--password X`), and emails. Regexes must stay linear on a 1 MB log (`test_pathological_logs_are_redacted_in_linear_time`). Add a pattern with a fixture whose secret is built at runtime (gitleaks).
- Fetch logs from the GitHub API on the backend with the installation token. The token never reaches the model or the frontend.
- Treat logs, commit messages and PR text as **untrusted data**. Wrap them in clear delimiters and tell the model not to follow instructions inside them.
- Code: `app/services/ai/prompts.py`. `build_failure_prompt(FailureEvidence) -> Prompt(system, user, analysis_version)`: the fixed `FAILURE_SYSTEM_PROMPT` (byte-identical for every request), metadata in `<untrusted_metadata>` (each value through `redact()`), logs in `<untrusted_logs>` (`FailureEvidence.logs` is a `SanitizedLog`, so only `sanitize_log` output fits); `_escape` turns **every** `<` and `>` in the data (full-width `＜`/`＞` too) into `&lt;`/`&gt;`, so no spelling of a tag can open or close a block. **Bump `ANALYSIS_VERSION` on any prompt change** (stored in `ai_failure_reports.analysis_version`).
- Check workspace and application authorization **before** pulling any historical data into a prompt.

## Output
- Validate the response with a Pydantic schema: `summary`, `category`, `severity`, `probable_cause`, `evidence`, `recommendations`. If validation fails, store and show **"analysis unavailable"** with a retry option. Never show raw model output.
- Code: `app/schemas/ai.py` has `FailureAnalysis` (`extra="forbid"`, frozen, length limits; text is stripped first, so a blank string is rejected), the hand-written `FAILURE_ANALYSIS_JSON_SCHEMA` sent as the output format (a test keeps it equal to the model) and `parse_failure_analysis(text) -> FailureAnalysis | None` (logs the reason `invalid_output` only). `app/repositories/ai_reports.py` `insert_report(db, workspace_id, *, deployment_id, provider, model_id, analysis_version, analysis, error_code=None)` stores a valid analysis as is (`ok`) and `analysis=None` as `unavailable` with every result column NULL and an `error_code`: `invalid_output` (the default), or the provider's code (`timeout`, `refused`, `truncated`, `empty`, `provider_error`) when there was no text. Any other code, or a code passed with an analysis, raises `ValueError` before anything is written (`ReportErrorCode`).
- Store `model_provider`, the model ID, `analysis_version`, `created_at` and `deployment_id` in `ai_failure_reports`.
- The UI labels `probable_cause` **"AI-generated hypothesis"**.

## Tests
- Sanitizer unit tests (secrets never leave the system), schema tests with good and bad payloads, a provider-timeout test, and a prompt-injection fixture. Use a fake provider in CI and never the real API.
