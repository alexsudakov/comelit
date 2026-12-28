# R2a test migration manifest

R2a consolidates the production preview bridge only. Session manager/supervisor legacy compatibility branches are next (R2b); the P126 ELF is still packaged pending separate external dependency qualification.

All original cases in the files below remain executable using the pinned historical replay profile. Removed active cases target the removed standalone helper or media-owned reader/diagnostics; mixed cases retain the current runtime-specific assertions. Invariant replacements are in `tests/miniapp/test_unified_transport_contract.py` and retained current suites for owner exclusivity, failed unload, native listener generation, Door dispatch, attached viewers, consent and recording. No skips or dynamic fallback are introduced.

## Current-source coverage

- Runtime is mandatory; reuse and no fallback, stale/ambiguous dispatch, unconfirmed stop, SDP write/cleanup cancellation, current reservation handoff, readiness and exact loopback SDP.
- Current listener redaction, bounded marker storage, and Ring shadow exception containment remain under active tests; the removed standalone observer is tested only on P.
- Current native binary provenance and generated C lineage remain in active safety tests. Historical helper identity stays pinned in packaging.
- Historical cases run on a detached local clone at exact P, not on current source. CI uses full history; preserve reachability of P before squashing or retiring upstream branches.

## Architect closure tests

- R2A-01: the historical `test_async_start_refuses_while_a_stop_is_still_running` is replaced on current code by `test_start_is_rejected_while_ready_owner_stop_is_still_in_flight`. It keeps the old ready reservation during an incomplete stop, verifies that no new dispatch/SDP occurs, then allows a fresh reservation only after confirmed completion.
- R2A-02: the old P80 static progress/notification assertions are replaced by `test_status_subscriptions_and_notifications_are_bounded` and `test_new_preview_resets_progress_from_the_previous_session`. They exercise shared subscription, bounded timer scheduling, last-listener release, and new-reservation progress reset rather than freezing implementation strings.

## Explicit disposition inventory

Each removed test below is historical; each modified test is retained on current code with only the obsolete standalone-specific portion replaced or removed. Entire original files remain in the replay allowlist.

### safety-poc/tests/test_mvp1_local_sdp_readiness_corrective.py

Historical (original P):

- `test_a_delayed_sdp_readiness_blocks_async_start_until_ready`

- `test_b_sdp_never_ready_fails_closed_without_retry`

- `test_c_process_exit_between_active_and_sdp_ready_fails_without_hang`

- `test_d_manager_active_implies_sdp_ready_and_timeout_restores_listener`

- `test_e_preserve_single_flight_and_fail_before_sdp_ready`



### safety-poc/tests/test_mvp1_ring_telegram_offline_build.py

Retained and updated current assertions (original also replayed):

- `test_r30h_wire_and_media_transport_code_unchanged_by_hash`



### safety-poc/tests/test_optionf_marker_retention_evidence.py

Historical (original P):

- `test_t10_existing_optionf_observability_contract_fixture_present`

- `test_t1_entrance_signaling_armed_enters_protocol_storage`

- `test_t2_self_activation_sent_enters_protocol_storage`

- `test_t3_success_summary_logs_safe_native_markers`

- `test_t4_failure_path_keeps_safe_and_protocol_markers`

- `test_t5_seen_total_counts_duplicate_occurrences_before_dedupe`

- `test_t6_fifo_counters_and_last_tail_are_preserved`

- `test_t7_boundary_exposes_ring_marker_eviction_cutoff`

- `test_t8_counters_do_not_change_run_result_or_stopping`

- `test_t9_unsafe_values_remain_redacted_for_new_prefixes`



### safety-poc/tests/test_optionf_ring_control_marker_observability.py

Historical (original P):

- `test_protocol_markers_survive_tail_eviction`

- `test_t1_v4_ring_observed_true_is_preserved`

- `test_t2_v4_ring_kind_call_init_is_preserved_without_redaction`

- `test_t3_v4_ring_direction_device_to_client_is_preserved`

- `test_t4_second_001a_absent_is_preserved`

- `test_t5_second_001a_ambiguous_is_preserved`

- `test_t6_second_001a_structural_ack_is_preserved`

- `test_t7_second_001a_state_scoped_structural_is_preserved`

- `test_t8_failure_path_logs_durable_protocol_markers`

- `test_t9_unsafe_values_redact_and_unknown_prefix_drops`



### safety-poc/tests/test_p107_musl_package_provenance.py

Historical (original P):

- `test_native_gate_still_hashes_before_launch`

- `test_p106_terminal_classes_are_diagnostic_allowlist_only`

Retained and updated current assertions (original also replayed):

- `test_media_lifecycle_invariants_remain_static`



### safety-poc/tests/test_p116_ha_stream_rtp_bridge.py

Retained and updated current assertions (original also replayed):

- `test_t1_sdp_declares_non_interleaved_h264_packetization`

- `test_t5_sdp_publication_is_fail_closed_until_ready`



### safety-poc/tests/test_p116_handoff_analysis.py

Retained and updated current assertions (original also replayed):

- `test_local_sdp_shape_is_static_loopback_recvonly_without_ssrc`



### safety-poc/tests/test_p116_native_rtp_telemetry.py

Historical (original P):

- `test_python_accepts_bounded_p116_markers_without_driving_media_state`



### safety-poc/tests/test_p116_observability_success_path.py

Historical (original P):

- `test_existing_ack_completion_scalars_are_optional_bounded_values`

- `test_failure_capture_still_preserves_safe_native_markers`

- `test_identity_info_line_emits_once_per_process`

- `test_identity_match_mismatch_and_unreadable_are_sanitized`

- `test_identity_uses_size_mtime_cache_before_rehashing`

- `test_native_markers_do_not_emit_per_packet_logs`

- `test_p116_markers_are_not_media_activation_drivers`

- `test_protocol_markers_survive_later_p116_progress_flood`

- `test_protocol_summary_storage_and_line_are_bounded`

- `test_refresh_aggregates_are_scalars_and_reset_per_generation`

- `test_refresh_aggregates_survive_tail_eviction_and_summary`

- `test_success_path_waits_for_reader_before_summary_emission`

- `test_success_summary_emits_one_bounded_ha_log_after_sanitized_tail`



### safety-poc/tests/test_p116_r18_hls_runtime_diagnostics.py

Retained and updated current assertions (original also replayed):

- `test_r18_owned_transport_and_native_binary_are_unchanged`



### safety-poc/tests/test_p116_r20_hls_http_boundary_diagnostics.py

Retained and updated current assertions (original also replayed):

- `test_media_transport_is_unchanged`



### safety-poc/tests/test_p116_r24_recovery_shim_lifecycle.py

Retained and updated current assertions (original also replayed):

- `test_no_second_upstream_session_is_introduced`

- `test_shim_binds_before_native_helper_launch`

- `test_shim_closes_on_normal_stop_failure_and_cancellation_paths`



### safety-poc/tests/test_p117_camera_e2e_latency_timeline.py

Historical (original P):

- `test_cold_bootstrap_stamps_boundaries_in_order`

- `test_native_spawn_wait_propagates_startup_failure`

Retained and updated current assertions (original also replayed):

- `test_every_native_marker_key_appears_verbatim_in_generated_source`



### safety-poc/tests/test_p119_remote_sdp_l1_gather_diag.py

Historical (original P):

- `test_each_new_marker_line_is_parsed_into_the_native_dict`

- `test_new_stage_markers_never_touch_observation_boundaries`

- `test_no_op_when_timeline_is_unset`

- `test_unrelated_line_is_a_no_op`

Retained and updated current assertions (original also replayed):

- `test_existing_native_marker_map_unchanged`



### safety-poc/tests/test_p121_gather_initial_timeout.py

Historical (original P):

- `test_transport_parses_both_new_markers`



### safety-poc/tests/test_p122_active_media_eligibility.py

Historical (original P):

- `test_ha_captures_only_bounded_reject_gate`



### safety-poc/tests/test_p122_door_media_single_owner.py

Historical (original P):

- `test_no_automatic_retry_after_ambiguous_media_door_outcome`

- `test_p122_write_count_values_are_preserved_and_fail_closed`



### safety-poc/tests/test_p122_on_demand_media_door.py

Retained and updated current assertions (original also replayed):

- `test_ha_dispatch_uses_active_media_owner_for_entrance_only`



### safety-poc/tests/test_p80_media_transport_static_contract.py

Historical (original P):

- `test_helper_secret_remains_mode_600_and_is_removed`

- `test_local_rtp_sdp_matches_native_forward_ports_and_codecs`

- `test_media_bootstrap_has_exactly_one_cloud_negotiation`

- `test_native_failure_diagnostics_are_allowlisted_redacted_and_bounded`

- `test_native_gate_hashes_before_chmod_or_process_launch`

- `test_only_safe_native_markers_drive_media_state`

- `test_progress_diagnostics_are_monotonic_bounded_and_entity_notified`

- `test_r65_refresh_markers_are_allowlisted_for_diagnostics`

- `test_start_waits_for_protocol_media_active_marker`

- `test_stop_is_bounded_and_escalates_process_only`

- `test_transport_has_bounded_entrance_door_but_no_listener_control_surface`

- `test_uses_dedicated_binary_and_run_directory`



### safety-poc/tests/test_p87_unexpected_clean_media_exit_diagnostics.py

Historical (original P):

- `test_native_marker_tail_is_captured_before_unexpected_exit_error`

- `test_planned_stop_marks_transport_stopping`

- `test_post_active_exit_is_failure_even_when_returncode_is_zero`



### safety-poc/tests/test_runtime_reliability_hardening.py

Retained and updated current assertions (original also replayed):

- `test_native_children_use_allowlisted_environment`



### tests/miniapp/test_issue319_media_owner_emit.py

Historical (original P):

- `test_legacy_media_reader_keeps_diagnostics_during_teardown`

- `test_ring_observed_is_scoped_to_the_current_session`



### tests/miniapp/test_issue319_ring_episode.py

Retained and updated current assertions (original also replayed):

- `test_wiring_call_sites_are_present_and_lifecycle_never_consults_ledger`



### tests/miniapp/test_media_release_join_proof.py

Historical (original P):

- `test_concrete_transport_stop_joins_exited_task_and_shim_cleanup`

- `test_concrete_transport_stop_rejects_stray_reader`



### tests/miniapp/test_media_start_recovery.py

Historical (original P):

- `test_cancelled_stop_keeps_the_file_cleanup_tracked`

- `test_transport_stop_keeps_resources_when_not_confirmed`



### tests/miniapp/test_media_transport_cancel_safety.py

Historical (original P):

- `test_a_cancelled_stop_cannot_admit_a_new_owner`

- `test_a_confirmed_marker_stop_still_reports_success`

- `test_a_failed_cleanup_on_a_cancelled_cycle_still_fails_the_stop`

- `test_a_failed_stop_marker_fails_the_stop_even_when_the_child_exits`

- `test_a_failing_marker_does_not_skip_the_child_teardown`

- `test_a_late_marker_failure_does_not_downgrade_a_proven_release`

- `test_a_late_marker_success_does_not_upgrade_a_negative_verdict`

- `test_a_proven_release_is_not_retried_by_a_later_stop`

- `test_a_reader_that_failed_between_stops_is_retrieved`

- `test_a_repeat_stop_keeps_an_unconfirmed_marker_verdict`

- `test_a_second_stop_cannot_confirm_a_task_that_never_finished`

- `test_a_second_stop_does_not_upgrade_a_failed_marker`

- `test_a_stale_marker_does_not_fail_a_later_clean_cycle`

- `test_a_successful_cleanup_retry_does_not_hide_the_cycle_failure`

- `test_an_already_finished_cycle_result_is_retrieved_and_kept`

- `test_async_start_refuses_while_a_stop_is_still_running`

- `test_caller_cancellation_during_the_child_join_propagates`

- `test_cancellation_during_the_cleanup_join_marks_the_teardown`

- `test_cancelled_stop_keeps_the_file_cleanup_tracked`

- `test_cancelled_stop_keeps_the_stop_marker_tracked`

- `test_cleanup_failure_keeps_the_pending_cancellation_and_the_teardown_marked`

- `test_cleanup_failure_through_the_run_once_finally_surfaces_the_error`

- `test_cycle_teardown_survives_a_marker_timeout_and_keeps_the_original_error`

- `test_helper_secret_failure_leaves_the_teardown_unconfirmed`

- `test_reader_teardown_keeps_a_task_that_delays_cancellation`

- `test_reader_that_delays_cancellation_is_not_forgotten`

- `test_repeat_stop_after_a_failed_cleanup_does_not_confirm`

- `test_run_once_does_not_forget_a_process_that_is_still_running`

- `test_run_once_finally_keeps_an_unfinished_cleanup`

- `test_run_once_keeps_a_live_process_when_the_cleanup_times_out`

- `test_sdp_failure_leaves_the_teardown_unconfirmed`

- `test_stop_refuses_to_confirm_while_the_cleanup_is_unfinished`

- `test_stop_waiting_on_a_failing_cycle_reports_the_canonical_error`

- `test_two_cleanup_failures_keep_the_first_as_primary`

- `test_unconfirmed_teardown_blocks_unload_and_a_second_owner`



### tests/miniapp/test_optionf_pr1a1_shadow_containment.py

Historical (original P):

- `test_t13_media_batcher_failure_does_not_change_media_replay`



### tests/miniapp/test_optionf_pr1a_shadow_batcher.py

Historical (original P):

- `test_media_owner_ring_batch_produces_shadow_decision_only`

- `test_media_replay_harness_covers_media_reader_path`



### tests/miniapp/test_optionf_round2b_probe_disclosure.py

Historical (original P):

- `test_t15_media_production_visible_digest_unchanged_by_probe_lines`

- `test_t2_media_complete_initial_batch_emits_owner_media`

Retained and updated current assertions (original also replayed):

- `test_probe_key_sets_match_reader_allowlists`

- `test_t10_probe_values_remain_redacted_in_marker_collections`

- `test_t13_global_safe_value_regexes_unchanged`



### tests/miniapp/test_optionf_upstream_media_observability.py

Historical (original P):

- `test_media_transport_failure_marker_attribute_keeps_base_bound`

- `test_media_transport_failure_snapshot_is_chronological_and_keeps_p116_copies`

- `test_media_transport_new_prefixes_are_retained_and_sanitized`

- `test_media_transport_p116_markers_survive_widened_prefix_tail_pressure`



### tests/miniapp/test_postinstall_warnings.py

Historical (original P):

- `test_native_identity_hash_is_prepared_in_executor_not_event_loop`

- `test_native_identity_state_accessor_never_hashes_or_stats_disk`



### tests/miniapp/test_ring_sha_observability.py

Historical (original P):

- `test_a2_media_target_sha_is_scalar_observable_but_not_collected`

- `test_a8_runtime_and_media_transport_sha_observability_parity`

- `test_b5_media_transport_classifier_logs_and_returns_redacted_marker`

- `test_b7_media_collections_and_summary_logs_do_not_contain_target_sha`

Retained and updated current assertions (original also replayed):

- `test_a3_target_sha63_is_redacted_without_scalar_log`

- `test_a4_target_sha65_is_redacted_without_scalar_log`

- `test_a5_target_non_hex_sha64_is_redacted_without_scalar_log`

- `test_a6_non_target_hex64_keys_are_redacted_without_scalar_log`

- `test_a9_sha_marker_retention_shape_and_return_values_are_unchanged`

- `test_c1_ring_probe_values_are_not_retained_in_runtime_or_media_tail`

- `test_c2_ring_probe_markers_do_not_displace_failure_tail_entries`
