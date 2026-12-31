# Corrections found by extended qualification of #466

This is a stacked corrective change over the architecture consolidation
(`72b94970dfcdb168883fb4a2ac5279416ca9df46`), not a new media transport,
native protocol, or frontend. The same defects were reproduced on the
functional baseline #464. No live device settings are required by this change.

## Late RTP viewer admission

A viewer could be activated while a fragmented H.264 access unit (AU) was
already in flight. Its PyAV socket would receive a FU-A continuation without
the start, leading to `invalid_avcc` / `source_open_failed`. A controlled
loopback experiment reproduced the error by pausing the sender immediately
after the fragment start, with HA and the other viewers still decoding.

Admission now arms the exact sink and waits for a verified boundary: ordered
same-SSRC contiguous RTP after an AU terminal marker, with a different
timestamp and a structurally valid new NAL start. It can also replay a
complete current random-access AU (IDR or qualified intra recovery) from the
existing bounded cache, including the original AUD/SPS/PPS order. Adjacent
parameter-only packets are identified by their actual observation ordinal as
well as SSRC and sequence, avoiding old-epoch splices after sequence wrap.
Unfinished fragments, invalid marker/payload combinations and discontinuous
history do not qualify. A recently admitted sink filters pre-admission late
packets in its initial sequence window. Required HA output and other active
viewers are not stopped or restarted.

The new pending state stores the existing admission predicate, not a growing
packet queue. On first send or cached replay it rechecks the exact
transport/owner/current authenticated viewer. Retirement clears pending
admission; the existing source timeout and slot quarantine remain in force.
An armed admission does not imply a source has opened. No new upstream,
viewer slot, privilege or audio behavior was added.

## Recording completion

An inactive native media owner can precede its authoritative scoped release
marker (observed by 89 ms). The recorder already stops capture and detaches
its exact HA output immediately. Finalization previously sampled call_ended
only during detach, before private validation/mux, so an otherwise complete
short recording could be incorrectly classified as truncated.

After final file validation, the provider now rechecks only the original
owner's scoped event. For an inactive/naturally finished recording it may wait
for the remaining part of a 250 ms budget measured from the recorded finish,
solely to classify the private completed file. It does not keep capture or
the call open. A stop or changed consent revision takes priority, and both
are checked immediately before the atomic rename. Cap, ordinary 20-second
recording, 120-second visitor PCM limit and 130-second video bound are
unchanged. No release from a replacement owner can qualify the old file.

## Regression tests

- Exact mid-FU-A, multi-slice, missing packets, reordered packets, malformed
  STAP/FU, SSRC changes, sequence wrap and old-epoch cache identity, retirement
  and revoked/throwing admission predicates.
- Cold sole fragmented IDR with AUD plus separate marked SPS/PPS and
  non-IDR recovery. Real PyAV loopback tests at 160x96 and 640x480 with HA
  plus four viewers, including forced join in the middle of FU-A and cold
  five-receiver decode before a second IDR exists.
- Exact pinned HA 2026.12.3 recorder contract with inactive before release
  by 5/89/150 ms, missing release, visitor RX and no fabricated recording.
  Unit exercises independently verify original owner, capture finish time,
  cancellation and consent revision.

The live four-user and PanelPRO physical acceptance remains separate.
The unrelated existing staging filesystem-cleanup warning and test-runner
Python version compatibility findings are not mixed into this corrective delta.
