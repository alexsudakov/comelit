# Матрица завершения Comelit

Для каждой строки вести OFFLINE / PHYSICAL / NOT_RUN / BLOCKED отдельно, exact candidate, evidence, результат и остаточный риск. Старый live PASS на иной версии полезен как регрессия, не автоматически новый live PASS. Не требовать повторной физической Door/Gate активации ради формального отчёта, но не объявлять её проверенной без evidence.

| ID | Сценарий | Критерий |
|---|---|---|
| A01 | HACS install/update | Корректная упаковка, manifest/version, bundled helper/libraries; совместимость config entry/entities; installed content readback |
| A02 | Startup/listener | READY, штатная ротация/reconnect, нет лишних owners; отсутствие media startup из idle |
| A03 | Normal preview | Явное открытие, декодируемый RTP/video, нормальное закрытие, доказанный terminal, listener продолжает работу, повторное открытие |
| A04 | Media failure | Malformed/missing ACK, notify failure, EOF, timeout, cancellation, abrupt exit, reload; нет ложного release, повторного owner; при подтверждённом освобождении нет ложной блокировки |
| A05 | Reservation | Owner/transport isolation, legacy marker, I/O uncertainty, stale responses, concurrent entries; старый owner не очищает новый; stale local reservation recovery только после завершения старого local transport и READY нового поколения без конкурирующего owner; same-generation READY не очищает marker; unknown local identity stays closed |
| A06 | Incoming Ring idle | Один реальный Ring → один comelit_ring, authoritative ringing, panel correct, backend remote release → idle |
| A07 | Ring during preview | Не потерять и не продублировать Ring, корректный handoff, at most one upstream, без обязательной непрерывности старого RTP |
| A08 | Distinct/retransmitted calls | Проверенная transaction attribution, delayed/duplicate/stale/ambiguous frames; нельзя invent native call ID |
| A09 | Recording/snapshots | Integration-owned snapshot updates, 20 s retained recording, shared stream; просмотр/Ignore/record completion не завершают call |
| A10 | Attached viewer | Join-only для актуального event ID и того же native owner. Нет readiness → отказ. Старый cleanup не затрагивает новый owner, recording или HA camera lease |
| A11 | Lifetime | 600 s absolute ceiling, no extension, 60 s warm park only approved Entrance path; thumbnail/preload не открывают media |
| A12 | HA Card | Общий UI, явный OPEN Entrance по WebCodecs, native HA auth и право чтения камеры, focus once для нового Ring, сверка вызова перед показом кадров после resume |
| A13 | Mini App | Telegram auth allowlist, WebCodecs-only Entrance, закрытие при terminal/EOF/cancel/timeout, ноль Entrance media grants. Surveillance сохраняет MSE→WebRTC→HLS |
| A14 | Ring Telegram | Один message, snapshots edits, retained recording, backend state lifecycle; no switch toggle, no duplicate Ring action |
| A15 | Door/Gate | One explicit accepted action→one press, nonce/mapping/auth, no retry; preserve owner restrictions; physical outcome separate |
| A16 | OAuth/config | Safe refresh persistence/reconfigure, no token disclosure, no unauthorized replacement |
| A17 | Native build | Project recipe, pinned verified inputs and dependency manifests, deterministic A/B hashes, BUILD_INFO/provenance, actual packaged binary identity |
| A18 | Regression/CI | Base-owned policy, focused+full suites, compiled native harness, browser regressions, applicable GitHub test/offline-safety/validate-hacs/package |
| A19 | Acceptance identity | Independent verification/review on immutable exact candidate, no fake native verdict, no unresolved material defect |
| A20 | Recovery/operations | Bounded normal operation; recovery не remote-release proof, не call terminal, no fixed recovery timeout, no forced reconnect or automatic old OPEN retry; new explicit OPEN/new Ring normal admission; explicit safe failure status and operator path for unprovable local recovery; no extra service |

Для Entrance в обеих оболочках отсутствие видео предпочтительнее задержки
HLS. Ни одна ошибка WebCodecs не запускает резервный HLS. Ограничение касается
просмотра Entrance в общей карточке. Surveillance, recording, snapshots и
публичные API Home Assistant сохраняют штатные пути.

## P135 regression
Проверить native registration/admission ordering, прежний owner жив/stop unconfirmed, same-generation READY при ACTIVE/STOPPING, stale callback/marker replacement, новый transport до/после READY, legacy empty marker и ошибочный marker, две нормальные последовательные сессии, отказ нового OPEN без retry, новый Ring/handoff, watchdog 120 s diagnostic-only, реальные release/loss и неизменные 600/60 s limits. Не считать local recovery доказательством physical remote release.

## P136 rotation regression
Для b48 compiled harness на generated source проверяет graceful close при idle и drained rotation, задержанный callback, закрытие по результату poll, ошибку и timeout. OPEN и Door tick во время closing не запускают wire operations. Сохранить busy preview и call deferral, foreign RELEASE, pending scoped ACK, штатный controlled stop и abnormal bound с сохранённой reservation. Протокольные regressions и пределы 600/60 с остаются обязательными.

## P136 D2 explicit app exit regression
Проверить отдельную команду полного выхода из Mini App на текущем authenticated Entrance WSS, только один logical RELEASE (reason 0), независимую проверку generation/roles/sequence и ACK после полного P12 flush, wrong/early/future/stale ACK, duplicate command, peer RELEASE crossing, replacement INVITE, STOP/CLOSE proof и отсутствие снятия reservation до terminal. При недостающем ACK — no retry, fail closed. Негативные сценарии: ordinary viewer close, background/resume, socket/network loss, stale/no-owner or HA Card command, auth expiry, timeout, switching and recording completion. Preview использует scoped lease release; иной consumer не форсируется. Реальный браузерный UI и compiled generated native harness обязательны; отличия capture ordering от текущего native STOP/CLOSE path требуют отдельной физической квалификации. Owner approval не означает deployment или live test.

## P136 b46, вариант A

| Сценарий | Критерий offline |
|---|---|
| Необслуженный вызов | До 120 с нет client RELEASE. На границе одна reason-0 операция по current native transaction, включая вызов без готового attached media. Только scoped peer RELEASE или matching ACK после flush может перевести call state в idle. |
| Viewer и warm lease | Повторные joins используют того же owner и сохраняют срок. Уход до 120 с не запускает раннее завершение. После истечения срока активный viewer сохраняется. После его ухода и окончания применимой warm lease выполняется одна отложенная операция. Recording и snapshots не дают отсрочку. |
| Гонки и ACK | Early peer RELEASE, explicit exit до и после 120 с, replacement INVITE, stale callback/marker, частичный write, missing/late/duplicate/foreign/malformed ACK. Сверить scope, отсутствие retry, принятие позднего ACK только для ещё отслеживаемой транзакции. |
| Media и reservation | Absolute cap 600 с. Проверить STOP/CLOSE, прекращение отсрочки для истёкшего media и отдельный call terminal. Очистка reservation только после независимых доказательств, с сохранением P135/P136 reconnect, reload, cancellation, bounded teardown, rotation 3300/660 и fail-closed. |
| Регрессии | Compiled harness из generated native source и действующие Python/browser suites. Сохранить C/D1/D2a/D2b, Ring/recording/snapshot/Telegram, HACS, auth/allowlist и one-shot Door/Gate. Diagnostic watchdog 120 с сохраняет прежнюю семантику. |

Offline evidence требует проверки точного упакованного b46, BUILD_INFO и результатов штатного native harness. На 2026-12-15 b46 (PR #395, main `624132d7f936fe87c328b9b47f86a05ed44a2ec4`) установлен с подтверждением package/runtime identity, listener READY/idle. Test A (08:13:16 UTC): один открытый/закрытый preview через Telegram Mini App, 900 video units, 11 keyframes, 0 errors, 33 RTP growth samples, listener без смены epoch, reservation ABSENT, владелец подтвердил движущееся видео 30 с без обрывов и штатное закрытие встроенной кнопкой. B/C/D с физическим Ring на b46 не проводились; полная физическая приёмка остаётся NOT_ACCEPTED. Issue #319 остаётся OPEN, P137 — NOT_STARTED.

### Исторический физический b45

- C/D1/D2b, сохранённый run `cd-20261214T210211Z`. Один Ring и один attached join. Движущееся видео подтверждено, 1145 video units, 12 keyframes, 0 errors. Подтверждено завершение вызова, surfaced `CALL_RELEASED` и `ATTACHED_TERMINAL`, STOP ACK/flush/CLOSE, тот же helper PID/epoch, reservation ABSENT, reconnect_count=0.
- Исходный `EVAL_RESULT=HOLD` сохранён. Raw `P136_ATTACHED_EXIT_TX`/ACK не surfaced. Повторный join точно через 5 с и multiple attached joins физически не доказаны. Краткое отсутствие reservation между preview terminal и attached admission относится к промежутку между владельцами. `client_close` фиксировал начало teardown, `handler_cancelled` фиксировал отмену ожидающего обработчика в том же teardown. В evidence один SUMMARY и один native terminal. В b46 уже подтверждённый `app_exit` сохраняет `client_close` в SUMMARY при отмене обработчика.
- Test B остаётся HOLD. Вызов продолжался примерно час до scoped peer RELEASE. К media hard limit были подтверждены STOP/CLOSE и STOP ACK, а call terminal пришёл позднее. Отдельный S1 показывает инициированный официальным клиентом RELEASE необработанного входящего вызова примерно через 60 с. [Protocol reference](../comelit-protocol-reference.md#24-s1--official-android-client-unanswered-inbound-call-14-december-2026)

### Повторная offline-оценка b45

Исправленный evaluator из `origin/ops/p136-b45-install-20261214` (`7781e990`) прочитал сохранённый каталог `cd-20261214T210211Z` с явным бюджетом `--expected-attached-joins 1`. SHA-256 переданного исходника без заголовка передачи `4944f6c48d4c92e226ebef0b011bfa5eb878fada5d2d15356598e6b36f4c3259`, SHA-256 исполненного evaluator `68188437aafa5695ea3e4ab01627e7d410d2c93f4efb3d303b79b4fa7f861dd1`. [Evaluator](../../ops/comelit-p136-b45-evidence-eval.py)

Пересчёт C/D1/D2b дал `EVAL_RESULT=PASS` для проверяемых критериев сохранённого прогона. Один Ring, один attached join с first_binary, 1145 units, 12 keyframes, 0 errors. Один допустимый gap между владельцами и ноль преждевременных снятий reservation. Итоговый readback подтвердил idle, READY, тот же PID/epoch, reservation ABSENT и reconnect_count=0. STOP flush, CLOSE, STOP ACK и terminal относятся к одному owner generation. Исходный `EVAL_RESULT=HOLD` сохранён. Лимиты физической доказанности из предыдущего раздела и статус Test B сохраняются.

## P136 b47 — комбинированный контроль активности viewer

- Mini App Entrance: exact existing WSS, valid foreground signal every 10 s, server inactivity expiry 100 s from last accepted signal (initial bounded admission grace), no renewal after expiry, no additional connection or OPEN. Verify idle source and continuous/bursty video, blocked/hidden/deactivated UI, resume before expiry, old socket callbacks, backpressure, explicit exit and actual peer close; no false peer-close log on inactivity. HA Card and surveillance paths do not acquire this Mini App activity requirement.
- Verify normal cleanup starts at expiry, releases only that viewer, does not send `app_exit`, alter other leases or fabricate call terminal/STOP/CLOSE proof. Confirm original absolute WebCodecs/auth/native 600 s limit, native 120 s call deadline and bounded warm park stay independent. No retry, stale renewal, automatic reopen or forced reservation removal.
- Real Telegram clients: one separately authorized preview per scenario (system close, swipe, background/resume, force-stop, network loss), no Ring or Door/Gate required for ordinary preview; verify terminal and reopen only when separately within budget. Target local cleanup within 120 s of loss of activity under normal conditions; unconfirmed remote terminal is HOLD, not a timer-based proof. Attached-viewer call acceptance still requires separately authorized physical Ring.
- b47 квалифицирован и включён в main через PR #396. По подтверждению владельца инциденты B48 наблюдались на установленном b47.

## P136 b48 — rotation, admission и повторное открытие preview

- В исходнике b47 idle rotation после busy deferral завершала main loop, минуя вызов graceful close. Два первых reconnect после ротации завершились pre-open ETIMEDOUT. Связь между отсутствием graceful close и поведением удалённого peer остаётся гипотезой.
- При втором reconnect UI предлагал открыть камеру во время STARTING при call idle. Проверить отказ backend до shim/SDP, ordered proof, смену процесса или закрытие admission между подготовкой и native OPEN, и успешное следующее явное открытие. В браузере проверить READY/STARTING/RECONNECTING/ERROR/unknown, возврат из background, запоздалый snapshot, сохранение живого WSS и отказ при более поздней потере backend readiness. Сохранить b47 activity lease, явный app_exit и surveillance.
- В отдельном b47 инциденте native preview стал inactive примерно через 298 мс после media_ready и до первого RTP, а PyAV позже сообщил об ошибке открытия. Scoped peer RELEASE остаётся гипотезой. Проверить early scoped RELEASE, длинную допустимую форму, duplicate/foreign scopes, local STOP и stdin EOF, независимые CLOSE proof и uncertain outcome, повторное открытие в том же процессе, прерывание WSS во время source open и registry barrier до фактического завершения cleanup.
- Host-side A/B сборка с pinned image/APK closure и compiled harness, official VERIFY, реальные browser suites и Critic должны относиться к одному кандидату b48. Исторический статус до начала физической приёмки: B48_DEPLOYMENT=NOT_AUTHORIZED, B48_LIVE_TESTS=NOT_AUTHORIZED, P136_PHYSICAL_ACCEPTANCE=NOT_ACCEPTED, P137=NOT_STARTED. Последующий результат от 2026-12-16 приведён ниже.

## Проверки
Прочитать актуальную [.dev/hermes-dev.yaml](../../.dev/hermes-dev.yaml), workflows и effective branch policy. На срезе семь base-owned commands: pytest tests/miniapp (Python 3.12), compileall miniapp/tests, node --check host.js, webcodecs.js, vendor/hls.min.js, comelit-card.js, sh safety-poc/scripts/dev_v2_offline_safety.sh; git diff --check дополнительно. Проверить реальные browser suites tests/miniapp/viewer.browser.cjs и webcodecs.browser.cjs по существующему CI, не подменять node --check; #348 фиксирует gap Native VERIFY. Не ослаблять policy для зелёного статуса. Для changed native inputs — штатная build recipe и full native regression; при неизменных inputs не пересобирать без причины.

Локальные тесты не являются native VERIFY/Critic. До qualified PR согласовать с владельцем либо штатную Hermes-регистрацию локально подготовленного immutable candidate по реально поддерживаемому prepared/adopt contract, либо отдельный независимый квалификационный процесс с теми же обязательными проверками и без ложных Hermes receipts. Не обходить действующие gates или STOP. Review оценивает весь кандидат, блокирует материальные реалистичные дефекты и concrete safety/authority failures; Advisory не требует rework.

## Physical acceptance (только отдельно авторизованные действия)
1. Read-only preflight: exact installed files/helper, listener READY, call idle, no conflicting owners, reservation admission known, доступность нужных UI; установить baseline counters.
2. Test A: обычное явное открытие/закрытие preview, terminal и listener; повторное открытие только если входит в согласованный budget.
3. Test B: Ring из idle, доставка, recording/snapshot, call end.
4. Test C: Ring во время preview, handoff, recording/viewer, terminal и follow-up open в согласованном лимите.
Сценарии B/C — здесь план coverage, точная очередность и лимиты нового прогона согласовываются отдельно. Старый лимит P128 не переносить. При FAIL остановить следующие live шаги; сохранить безопасные маркеры, не повторять автоматически. Door/Gate отдельно; no live actions by default.

Completion: все обязательные строки удовлетворены доказательствами или явным owner-approved disposition, квалифицированный PR, отдельный approved merge/deployment, актуальные physical results. При неустранимой material partial — BLOCKED/NOT_ACCEPTED, не формальный PASS. #319 закрывать только после доказанной соответствующей функциональной приёмки и решения владельца.

## P136 b48 — физический результат 2026-12-16

[B48_PHYSICAL_ACCEPTANCE_PASS](B48_PHYSICAL_ACCEPTANCE.md) — отчёт владельца/Hermes по установленной b48, 74/74 файлов, четыре физических вызова. Handoff #319, scoped auto/explicit completion, repeated attached join, reservation release, A9 HA Card и natural listener recovery подтверждены в проверенном scope. A5a functional PASS с исходным observer verdict; Telegram delivery NOT_PROVEN, exact 100 s expiry NOT_PROVEN, warm park NOT_OBSERVED, graceful close COMPLETE NOT_OBSERVED. Ограничения не превращаются в PASS. Владелец решил не ждать отдельного 72h soak и перейти к релизу без повторения физических тестов. Независимую квалификацию final tree и обязательные критерии A01–A20 сопоставить с сохранённым offline evidence; при material gap — BLOCKED и решение владельца. Закрытие #319 после проверки offline evidence и принятия результата. B48 evidence не является физической проверкой ещё не установленной 1.7.32.
