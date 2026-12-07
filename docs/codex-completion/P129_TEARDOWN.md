# P129 preview teardown

The unified P128 architecture is retained. The b27 candidate corrected the RELEASE body to CTP DATA opcode 0x000e, length 3, reason 0. It also keeps valid late RTP off the PseudoTCP receive path after forwarding is disarmed, including close before first RTP.

## Physical Test A on b27

The owner saw moving video in Mini App and the local receiver counted up to 700 video packets. Closing the viewer resulted in an unconfirmed teardown and a retained reservation. The original native process survived and the listener remained READY. Read-only inspection identified TERMINAL with release_sent=true, released=false and close_confirmed=true. The reason why the RELEASE acknowledgement was absent or rejected on the live wire remains unproven.

## RELEASE ordering in b28

Three frozen official-app captures (SHA256 prefixes a77103a1, c6cc6cf4 and f15bb192) show the matching RELEASE ACK before the next outgoing CTP write. The b27 implementation could send STOP and CLOSE while that acknowledgement was outstanding. A compiled regression with a delayed peer ACK reproduces the premature write on the b27 source. The b28 helper waits within the existing RELEASE stage deadline for matching release evidence before proceeding. A later or foreign ACK cannot substitute for the expected one. The final RTPC CLOSE response must still match the reserved channel.

Compiled regressions cover two normal close and reopen cycles, close before first RTP, late packets, wrong and future ACKs, premature or wrong channel CLOSE, the hard deadline, delayed matching CLOSE, and a missing ACK that keeps the reservation and rejects a new open. Peer-initiated release retains the existing path. Reservation disposition after uncertainty remains an operator decision. A new physical Test A on b28 is pending.

## Physical Test A on b28 and b29 diagnostics

The owner confirmed moving video and up to 750 video packets were observed. On close the helper reached UNCERTAIN with RELEASE sent and no accepted RELEASE response. The listener stayed READY with the same process, and the reservation remained. STOP and RTPC CLOSE stayed behind the RELEASE gate. The second open was skipped.

On an unconfirmed RELEASE, b29 logs whether the helper saw a malformed CTP envelope, another transaction, an unexpected ACK, or another response on the preview transaction. The four flags preserve the existing release criteria and omit packet contents and peer identifiers. A physical diagnostic run on b29 is pending.
