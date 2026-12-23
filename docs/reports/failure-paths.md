# Failure-path test sweep (SCRUM-104)

Run on 2026-12-23. Every test named here passed in one `pytest` run against real Postgres, with GitHub and the AI provider mocked. Paths are under `backend/tests/`.

Result: every scenario has at least one automated test. Three gaps between two mechanisms were filled in `test_failure_sweep.py`. No product defect was found, so no bug was filed.

## The ticket's six scenarios

| Scenario | Tests |
|---|---|
| GitHub timeout | `test_dispatch.py::test_a_dispatch_that_keeps_failing_is_retried_then_fails_the_deployment`, `test_dispatch.py::test_a_read_timeout_after_sending_is_ambiguous_too` |
| Lost webhook | `test_reconcile.py::test_a_lost_webhook_is_recovered_from_the_api` |
| Duplicate webhook | `test_github_webhooks.py::test_a_duplicate_delivery_does_nothing` |
| Rejected approval | `test_approvals.py::test_a_rejection_ends_the_request_without_a_job` |
| Unhealthy endpoint | `test_verification.py::test_a_503_endpoint_ends_unhealthy_after_the_failure_threshold` |
| Rollback failure | `test_rollback_failure_paths.py::test_a_failed_rollback_workflow_leaves_the_original_untouched_and_can_be_retried`, `test_rollback_failure_paths.py::test_a_rollback_that_ends_unhealthy_leaves_the_original_untouched` |

## Required failure paths (`.claude/rules/testing.md`)

| Scenario | Tests |
|---|---|
| GitHub dispatch timeout (retried, then consistent state) | `test_dispatch.py::test_a_retry_finds_the_run_an_earlier_attempt_started`, `test_dispatch.py::test_a_read_timeout_after_sending_is_ambiguous_too` |
| Dispatch retries exhausted → `dispatch_failed` | `test_dispatch.py::test_a_dispatch_that_keeps_failing_is_retried_then_fails_the_deployment` |
| Run never appears → `run_not_found` | `test_reconcile.py::test_a_run_that_never_appears_fails_with_run_not_found` |
| Lost webhook recovered by the reconcile sweep | `test_reconcile.py::test_a_lost_webhook_is_recovered_from_the_api` |
| Invalid webhook signature | `test_github_webhooks.py::test_a_bad_signature_is_refused_before_anything_is_read` |
| Duplicate webhook delivery | `test_github_webhooks.py::test_a_duplicate_delivery_does_nothing` |
| Out-of-order webhook event | `test_github_webhooks.py::test_out_of_order_events_never_move_a_deployment_backwards` |
| Invalid, expired or wrong-repository OIDC token | `test_releases.py::test_a_bad_token_is_401_and_writes_nothing` (case `expired` and others), `test_releases.py::test_a_token_bound_to_something_else_is_403_and_writes_nothing` (case `unknown_repository` and others) |
| Rejected approval | `test_approvals.py::test_a_rejection_ends_the_request_without_a_job` |
| Expired approval | `test_approvals.py::test_an_expired_request_cannot_be_decided`, `test_approvals.py::test_a_request_the_sweep_already_expired_cannot_be_decided` |
| Stale approval (environment changed) | `test_approvals.py::test_a_stale_request_cannot_be_decided` |
| Second decision by the same reviewer | `test_approvals.py::test_a_reviewer_cannot_decide_twice` |
| Self-approval blocked | `test_approvals.py::test_self_approval_is_blocked_when_the_workspace_says_so` |
| Second active deployment → 409 (from the index) | `test_deployment_schema.py::test_a_second_active_deployment_in_one_environment_is_refused`, `test_deployments_api.py::test_a_busy_environment_is_409` |
| `Idempotency-Key` replay returns the same deployment | `test_deployments_api.py::test_the_same_key_returns_the_same_deployment` |
| `UPDATE`/`DELETE` on `audit_logs` refused | `test_models.py::test_audit_logs_refuse_update_and_delete` |
| `UPDATE`/`DELETE`/`TRUNCATE` on `deployment_events` refused | `test_deployment_schema.py::test_deployment_events_refuse_update_and_delete`, `test_deployment_schema.py::test_deployment_events_refuse_truncate` |
| Unhealthy endpoint and threshold logic | `test_verification.py::test_a_503_endpoint_ends_unhealthy_after_the_failure_threshold`, `test_health_checks.py::test_one_failure_among_passes_does_not_flip_a_healthy_environment`, `test_health_checks.py::test_threshold_consecutive_failures_make_it_unhealthy_with_one_audit` |
| Verification timeout | `test_verification.py::test_reaching_the_deadline_without_enough_passes_ends_unhealthy` |
| SSRF-blocked health URL | `test_ssrf.py::test_a_host_that_resolves_to_a_private_address_is_blocked_and_nothing_is_sent`, `test_verification.py::test_a_blocked_url_counts_as_a_failure_and_sends_no_request` |
| Rollback to an ineligible target | `test_rollback_failure_paths.py::test_a_release_that_never_succeeded_here_is_refused_and_writes_nothing` |
| Rollback workflow failure | `test_rollback_failure_paths.py::test_a_failed_rollback_workflow_leaves_the_original_untouched_and_can_be_retried` |
| AI provider unavailable (deployment flow unaffected) | `test_ai_failure_paths.py::test_a_provider_timeout_through_the_worker_leaves_the_deployment_unchanged` |
| Prompt-injection fixture doesn't change the output schema | `test_ai_failure_paths.py::test_a_prompt_injecting_log_stays_inside_one_block_and_cannot_change_the_schema`, `test_ai_failure_paths.py::test_an_answer_that_follows_the_injection_is_stored_as_invalid_output` |

## Gaps found and filled

| Gap | Test |
|---|---|
| A webhook arrives before the dispatch stored the run id: nothing moves, and the reconcile sweep recovers the result | `test_failure_sweep.py::test_a_webhook_that_beats_the_stored_run_id_is_ignored_and_reconcile_recovers_the_run` |
| The real webhook arrives after reconcile already recovered the run: one event, one verification job | `test_failure_sweep.py::test_a_webhook_after_reconcile_recovered_the_run_changes_nothing` |
| A rollback's dispatch times out until its retries run out: the original deployment is untouched and a new rollback is accepted | `test_failure_sweep.py::test_a_rollback_whose_dispatch_keeps_timing_out_fails_and_leaves_the_original` |

## Self-hosting scenarios (SCRUM-135)

`test_self_hosting_flow.py` chains the real routes and worker with GitHub faked by `respx`; the other files cover the single steps.

| Scenario | Tests |
|---|---|
| Setup token to stored App, then a heartbeat older than 60 s reads `down` | `test_self_hosting_flow.py::test_installation_goes_from_setup_token_to_a_stored_app_and_a_watched_worker` |
| Wrong setup token | `test_self_hosting_flow.py::test_wrong_setup_token_creates_nothing_and_the_real_one_still_works` |
| Replayed manifest state | `test_self_hosting_flow.py::test_replayed_manifest_state_queues_no_second_conversion` |
| Manifest state from another session | `test_self_hosting_flow.py::test_manifest_state_of_the_setup_session_is_refused_in_another_session` |
| GitHub refuses the manifest conversion | `test_self_hosting_flow.py::test_refused_conversion_leaves_no_app_configured` |
| Stored settings read with another encryption key | `test_self_hosting_flow.py::test_changed_encryption_key_stops_api_and_worker_without_printing_anything` |
