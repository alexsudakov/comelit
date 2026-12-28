# R2b test migration manifest

Production: remove the dormant standalone pause/resume and secondary Door route, preserving unified owner/teardown proof, listener reconnect, attached-call recovery and dispatch ambiguity; public diagnostic keys retain retired defaults. The original cases remain executable as complete files on the pinned P snapshot. No new skips.

Current coverage: unified manager shares one reservation for multiple leases; blocks unconfirmed release; no listener pause/resume; rejects legacy pause option; one-shot Entrance and Gate on ambiguous result; listener status keeps compatibility keys; current listener generation and attached recovery tests remain active. Synthetic only, not a physical validation.

## Explicit test dispositions

Historical means the original test exercises the removed standalone pause, release/restart path or standalone media diagnostic episode; retained cases are current tests with obsolete assumptions updated. Original mixed files also run unchanged in pinned replay.

### safety-poc/tests/test_door_dispatch_lifecycle_busy.py

Historical (pinned original):

- `test_rejected_listener_request_cannot_switch_to_media_owner_after_release`

Retained and updated:

- `test_buttons_map_lifecycle_busy_to_distinct_ha_error`

### safety-poc/tests/test_door_dispatch_listener_ready_guard.py

Historical (pinned original):

- `test_media_paused_active_transport_keeps_entrance_available_and_uses_media_owner`
- `test_media_paused_without_active_owner_makes_entrance_unavailable`

### safety-poc/tests/test_mvp1_ring_telegram_offline_build.py

Retained and updated:

- `test_r30h_wire_and_media_transport_code_unchanged_by_hash`

### safety-poc/tests/test_p116_r18_hls_runtime_diagnostics.py

Retained and updated:

- `test_r18_owned_transport_and_native_binary_are_unchanged`

### safety-poc/tests/test_p116_r24_recovery_shim_lifecycle.py

Retained and updated:

- `test_r24_recovery_owner_remains_untouched_with_current_native_pin`

### safety-poc/tests/test_p116_r65_recovery_state_correction.py

Historical (pinned original):

- `test_door_and_media_pause_are_blocked_while_recovery_is_required`

New current assertions:

- `test_entrance_and_gate_are_blocked_while_recovery_is_required`

### safety-poc/tests/test_p116_r67_attached_media_refresh.py

Retained and updated:

- `test_door_contract_remains_supervisor_lock_owned`

### safety-poc/tests/test_p117_camera_e2e_latency_timeline.py

Historical (pinned original):

- `test_pause_requested_then_confirmed_are_marked_in_order`

### safety-poc/tests/test_p122_door_media_single_owner.py

Historical (pinned original):

- `test_entrance_door_during_active_media_uses_media_transport`
- `test_gate_during_media_fails_closed_and_button_maps_to_ha_error`
- `test_listener_door_active_then_media_pause_keeps_one_owner`
- `test_media_first_then_listener_door_fails_without_listener_start`

### safety-poc/tests/test_p122_on_demand_media_door.py

Historical (pinned original):

- `test_gate_is_still_fail_closed_while_media_owns_connection`

### safety-poc/tests/test_p80_media_exclusivity_static_contract.py

Historical (pinned original):

- `test_automatic_reconnect_exits_while_media_paused`
- `test_direct_door_service_uses_active_media_owner_for_entrance_only`
- `test_entrance_door_dispatches_only_to_active_media_owner_during_pause`
- `test_gate_remains_fail_closed_during_media_pause`
- `test_pause_stops_runtime_before_media_can_continue`
- `test_supervisor_has_explicit_media_pause_state`

New current assertions:

- `test_unified_supervisor_has_no_pause_or_media_door_dispatch`

### safety-poc/tests/test_p80_media_session_manager.py

Historical (pinned original):

- `test_confirmed_transport_exit_restores_listener_before_hard_timeout`
- `test_failed_start_restores_listener`
- `test_failed_teardown_keeps_listener_paused_fail_closed`
- `test_last_lease_release_tears_down_and_restores_listener`
- `test_listener_is_paused_before_media_and_restored_after_stop`
- `test_shutdown_stops_media_without_resuming_listener`

New current assertions:

- `test_confirmed_transport_exit_cleans_up_before_hard_timeout`
- `test_failed_start_cleans_up_without_listener_restart`
- `test_failed_teardown_keeps_owner_fail_closed`
- `test_last_lease_release_tears_down_without_listener_restart`
- `test_listener_is_never_paused_or_restarted_by_preview`
- `test_shutdown_stops_media_without_listener_restart`

### tests/miniapp/test_issue319_ring_episode.py

Historical (pinned original):

- `test_failed_start_cleanup_seals_without_synthetic_ring_or_resume`
- `test_listener_sensor_reads_sealed_episode_via_supervisor_snapshot_view`
- `test_shutdown_failure_publishes_before_later_unload_reset`
- `test_teardown_failures_publish_fail_closed_integrated_evidence`

Retained and updated:

- `test_wiring_call_sites_are_present_and_lifecycle_never_consults_ledger`

### tests/miniapp/test_listener_release_recovery.py

Historical (pinned original):

- `test_401_oauth_and_arbitrary_errors_are_terminal`
- `test_504_after_confirmed_teardown_recovers_ready_once`
- `test_lifecycle_lock_wait_is_bounded_with_queued_waiter`
- `test_media_manager_acquire_during_recovery_cancels_before_retry`
- `test_media_manager_issues_proof_only_after_confirmed_transport_stop`
- `test_media_pause_during_recovery_cancels_before_retry`
- `test_parallel_resume_is_single_flight`
- `test_recovery_budget_exhaustion_is_explicit_and_never_overlaps`
- `test_recovery_budget_expiry_after_start_tears_down_owner`
- `test_recovery_budget_expiry_with_unconfirmed_teardown_fails_closed`
- `test_recovery_deadline_bounds_attempts_and_readiness_waits`
- `test_recovery_deadline_bounds_lifecycle_lock_wait`
- `test_recovery_does_not_start_when_deadline_expires_during_lock_acquire`
- `test_recovery_refuses_new_owner_when_previous_exit_unproven`
- `test_recovery_teardown_has_separate_bounded_budget`
- `test_recovery_teardown_stop_itself_is_bounded`
- `test_release_proof_requires_all_local_owner_invariants`
- `test_release_recovery_reason_classification_boundaries`
- `test_remote_sdp_missing_recovers_ready`
- `test_shutdown_invalidates_proof_and_prevents_recovery`
- `test_teardown_not_confirmed_stops_retries_and_keeps_release_unproven`
- `test_unconfirmed_teardown_never_restarts_listener`
- `test_unload_during_inflight_recovery_stops_before_another_attempt`

### tests/miniapp/test_media_owner_exclusivity_paths.py

Retained and updated:

- `test_a_cancelled_pending_start_keeps_admission_closed_until_proof`

### tests/miniapp/test_media_release_join_proof.py

Historical (pinned original):

- `test_native_exit_does_not_resume_listener_before_transport_cleanup`

Retained and updated:

- `test_failed_cleanup_after_native_exit_never_issues_release_proof`

New current assertions:

- `test_native_exit_waits_for_transport_cleanup_without_listener_restart`

### tests/miniapp/test_media_start_recovery.py

Historical (pinned original):

- `test_cancelled_start_reaches_terminal_phase_and_restores_listener`
- `test_recovery_timeout_on_listener_resume_is_terminal`
- `test_unload_fails_while_a_listener_recovery_is_still_running`

Retained and updated:

- `test_cancel_during_failed_start_recovery_still_reaches_terminal_phase`
- `test_cancelled_start_with_unconfirmed_teardown_stays_failed_closed`
- `test_failed_release_closes_admission`
- `test_native_exit_before_active_is_terminal_and_records_exit_code`

New current assertions:

- `test_cancelled_start_reaches_terminal_phase_without_listener_restart`

### tests/miniapp/test_unified_transport_contract.py

New current assertions:

- `test_unified_manager_rejects_retired_pause_option`
- `test_unified_supervisor_status_keeps_retired_keys_without_reading_media_shadow`

### tests/miniapp/test_controller_runtime.py

- Historical name: `test_webcodecs_client_close_drives_real_manager_teardown_and_listener_resume`.
- Current replacement: `test_webcodecs_client_close_drives_real_manager_teardown_without_listener_pause`. The real manager is still driven by a WebSocket close and must become inactive, now without a listener pause/resume or separate release proof.

### tests/miniapp/test_media_session_start_failure_diagnostics.py

- Historical name: `test_listener_pause_failure_is_retained_separately_from_current_error`.
- Current replacement: `test_unified_start_failure_is_retained_separately_from_current_error`, preserving historical failure, time zone and clean recovery checks for the only remaining transport.
- Retained and updated: `test_transport_failure_retains_only_bounded_safe_transport_evidence`, now requires no listener resume, retains redaction and bounded metadata checks.

### tests/miniapp/test_optionf_pr1a_shadow_containment.py

- `test_shadow_supervisor_hook_exception_supervisor_unchanged` retains exception containment across the persistent listener's actual start/stop cycles, not historical pause/resume.
