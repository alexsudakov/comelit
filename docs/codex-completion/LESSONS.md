# Инженерные уроки

- Offline first действительно экономит физические эксперименты: P77 закрыл формат RTP/H.264 и decodability существующим frozen capture. Не копировать старые literal packet sequences в runtime.
- Отделять intended contract, implementation, qualification, publication, deployment и live evidence. Merged != installed; synthetic PASS != physical PASS; ready != media active != remote release.
- P128 Test A: рабочее видео ещё не означает рабочий teardown; close path обязан быть самостоятельным acceptance scenario. При failure первого сценария не продолжать следующие.
- Persistent reservation является durable fail-closed. PID/EOF/exit0/reconnect/timer не подтверждают remote media release. Не удалять marker ради возвращения UI в available. Устранять причину, а не симптом.
- P127: validated CTP envelope, inner_len не opcode. Не угадывать identity из opaque bytes, frame hashes, time window, generation или event_id. Нужна scoped transaction evidence; ambiguous остаётся UNKNOWN.
- Refresh ACK не должен ошибочно поглощать CALL_INIT/RELEASE/unknown frame; сохранять strict ACK, P12 single writer, bounded failure. Не путать media readiness, owner release и call lifetime.
- Ring attached viewer join-only; локальный SDP или READY не свидетельствуют о живом attached owner. Cleanup освобождает только собственный lease. Late responses защищать generation.
- WebCodecs session summary ровно один раз, включая cancellation; client_close подтверждает receive watcher, не websocket.closed. Не объявлять generic PyAV error штатным handoff без evidence.
- asyncio cancellation не останавливает executor thread; потеря task reference не доказывает завершение. Join tracked cleanup и owner-attributed terminal; не открывать новый owner при uncertain stop.
- Сохранять normal HACS/HA APIs, single-owner architecture, common UI, auth/allowlist, no camera preload. Door/Gate one-shot: ACK != физический результат.
- Передавай Codex outcome, invariants, evidence pointers и acceptance, а не микроменеджмент файлов. Внутри разрешённого контекста он сам делает investigate/edit/test/fix; новые invocation только по реальной semantic boundary.
- Не повторять full suite после каждого мелкого edit, но final full checks обязательны. Не дублировать official VERIFY/Critic оркестратором. Local process может выполнять свои offline tests, Hermes Developer — только поддерживаемый verification tool.
- Сохранять exact BASE/COMMIT/TREE, build inputs/pins, immutable verdicts. Native source changes требуют фактической сборки по recipe; неизменные inputs не пересобирать. Не подделывать хеши или результаты, не заменять candidate после qualification.
- Не переусложнять single-owner home system. Оценивать вероятность и эффект, existing mitigation, detectability, recovery и fix cost. Обязательные safety gates не ослаблять. Rare uncertain failures допускают простой operator recovery вместо новых services/watchdogs/DB.
- Не тратить модель на polling, git ceremony, форматирование повторных отчётов. Передавать delta и компактные evidence references. При долгих tasks вести checkpoint; не терять partial work при timeout.
- Web-console scripts должны быть самодостаточны, target-specific, проверены синтаксически, не требуют ручного переноса десятков страниц, не раскрывают секреты. Не предполагать SSH/upload доступ. Сначала readback, затем только разрешённые изменения.
