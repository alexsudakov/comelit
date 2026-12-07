# P129 preview teardown candidate

The unified P128 architecture is retained. The official-app capture with SHA256 a77103a1c55330b7245e33a0003b877897308efa278e48574265411327775bc5 establishes CTP DATA RELEASE with inner opcode 0x000e, length 3, reason 0. P128 incorrectly sent opcode 0x0070 with length 14. The preview now uses the existing packet serializer with the observed RELEASE body.

A separate deterministic defect occurs after RTP disarm: the old recv_cb sends in-flight wrapped RTP to PseudoTCP because forwarding is disabled. The new guard consumes structurally valid supported RTP while forwarding is off, including before the first media packet. A compile-time assertion pins PseudoTCP conversation zero; valid wrapped RTP has nonzero length in bytes 2..3, so these formats cannot overlap. It neither forwards nor learns inactive profiles. Unsupported payload types, malformed packets and PseudoTCP control traffic retain their existing handling. Generic PseudoTCP failure handling is unchanged. An offline recv_cb regression reproduces NOTIFY_PACKET failure on the old dispatch path and passes on the corrected path. Without a wire capture of failing Test A, its precise packet/cause remains unproven.

## Terminal and recovery contract

Release still requires the generation-scoped peer release/ACK and matching RTPC close confirmation. Local process exit, timeout, reconnect and viewer close do not release the durable reservation. Normal-close regression covers two explicit open/close cycles (before first RTP and after both tracks), wrong ACK/channel rejection and both ACK/CLOSE arrival orders. A late confirmation is accepted while the same native transaction is awaiting terminal; no second owner is admitted in the meantime.

If a native failure or legacy marker leaves remote ownership unknown, keep media blocked, preserve the marker and evidence, and obtain an explicit owner decision after read-only diagnosis. There is no automatic marker deletion or blind recovery command. Any operational reset/removal requires separate authorization and independently established remote release; restarting HA or the listener alone is insufficient proof.

## Qualification boundary

The project build recipe performs reproducible A/B builds and compiled attached/default/reconnect/normal-close tests. Build information and binary pins refer to the packaged helper. Local offline tests are separate from native VERIFY/Critic. Qualified PR requires independent review and mandatory GitHub checks. Existing 1.7.32b26 manifest is retained for this development candidate; no HACS release, deployment or new live test is authorized or claimed. Historical HOLD and native results remain unchanged.
