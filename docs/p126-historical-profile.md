# P126 historical profile — baseline inventory

The architectural consolidation is stacked on P = `4b24e1aebef3b165cf49abb17fb74d6848168f9e`.
P is the pinned **Python implementation and test** snapshot for historical replay; it is not the native build source revision.

## Native provenance

- P126 metadata: `safety-poc/research/media/v1/p126_refresh_defer_build_meta.txt` (declares base commit `418fbce583dc4e4741d51ae03d4e2f67c389d1f7`).
- P126 ELF: `custom_components/comelit/native/comelit-media`, last file-changing commit on P: `ac521278a8b1feb8e07442a1b30efe42b020e40b`. Expected SHA-256 `b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab` (independently matched against the bytes in P checkout).
- Canonical generator: `safety-poc/research/media/v1/entrance_p126_refresh_defer_transform.py`, predecessor `entrance_p125_ringid_probe_media_transform.py`, builder `ct120_build_p80_haos_media_helper.sh`.
- Related metadata/rebuild/evidence: `p126_refresh_defer_rebuild_record.txt`, `p126_refresh_defer_rebuild_record_b.txt`, `p126_refresh_defer_ab_comparison.txt`. Preserve these, shared input transforms, base C source, the respective ABI and package assertion.
- `safety-poc/tests/test_p126_native_proof_matrix.py` compiles a local receive-loop harness from generated source; it explicitly does not execute the packaged network helper. Keep provenance checks for P107/P116/P122/P126 as well.

## Production and historical consumers

The штатный (normal) production path in P creates `ComelitEntranceMediaTransport(runtime=runtime)` and `ComelitMediaSessionManager(requires_listener_pause=False)`. Preview delegates to the existing runtime; standalone is not a fallback. Keep local SDP and recovery shim, media reservation identity, progress, listener readiness, cleanup proof, call recovery, and consumer-visible diagnostic contracts.

Candidate historical or mixed tests **must be individually classified before moving**:
- `tests/miniapp/test_media_transport_cancel_safety.py`: standalone stop marker, tracked cleanup/executor cancellation and reader joining.
- `tests/miniapp/test_issue319_media_owner_emit.py`: mixed; legacy reader and scoped Ring observations alongside critical unified listener, generation and call tests.
- `tests/miniapp/test_media_start_recovery.py` and `test_media_release_join_proof.py`: mixed; cancellation and fail-closed semantics remain applicable; some expectations explicitly concern the legacy pause/resume mechanism.
- `test_optionf_pr1a*_shadow*.py`, `test_optionf_upstream_media_observability.py`: classify legacy media-owner and actual listener observer coverage individually.
- `safety-poc/tests/test_p80_media_transport_static_contract.py`, `test_p80_ha_media_entity_wiring.py`, `test_p116_r24_recovery_shim_lifecycle.py`, `test_p116_native_rtp_telemetry.py`, `test_p116_ha_stream_rtp_bridge.py`, `test_p119_remote_sdp_l1_gather_diag.py`, `test_p122_door_media_single_owner.py`: inspect legacy path assertions vs transferable invariants, not blanket deletion.

`.github/workflows/comelit-candidate-package.yml` requires the existing ELF; `ops/comelit_live_test_b.py` and research scripts have standalone references. No proof of absence of externally invoked operational tools is available, so retain the ELF in the candidate distribution pending separate qualification. Do not execute live operational scripts in repository verification.

## Replay requirement

Before eliminating old production paths, provide a reproducible **offline** historical profile based on the exact P snapshot (including fixtures, relevant Python source, and ELF). Do not copy historical Python into the installed integration. Prove historical checks on that immutable snapshot and retain/strengthen their still-applicable safety invariants on the current candidate. This inventory does not yet claim the final migration, complete consumer resolution or historical runner qualification.
