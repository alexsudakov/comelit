# Начальные решения и открытые вопросы

Согласовано ранее: direct HA architecture; single upstream owner; P128 unified transport; separate call/viewer/recording lifecycles; 600 s absolute ceiling; 60 s Entrance warm lease; 20 s Ring recording; server authority; one-shot Door/Gate; no inferred remote release from process exit; P129 one functional CHANGE, fail-closed unknown, no auto marker deletion, no deploy, QUALIFIED_PR, merge separately.

Согласовано для передачи: подготовить completion package в GitHub; локальный Codex имеет GitHub access, owner can provide HA/CT120/CT122 web consoles. Это не SSH guarantee и не разрешение на production operations.

Открыто: фактический Hermes P129 status и handover; independent qualification route; precise libnice failure cause; safe remote release recovery proof; disposition старого production reservation; дальнейшие physical budgets; merge/deploy. #341 и full-duplex отдельный scope.

Локальный decision log: дата, решение владельца, что изменено/отменено, authority, evidence, affected acceptance IDs. Не записывать предположение как согласованное решение.


2026-12-07: The observed preview CTP DATA opcode 0x000c receives only a scoped empty CTP ACK for the expected peer sequence (exact retransmission replays the same ACK). This ACK does not prove media release and cannot clear the reservation. Existing RELEASE and RTPC CLOSE ownership gates remain authoritative. Physical b30 result and independent/native reviews remain pending.
