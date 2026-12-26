# Comelit ViP — протокол, экспериментальные доказательства и правила интеграции

**Обновлено 2026-12-22.** Результаты входящего аудио на `1.8.1b3` и Test B P139K приведены в §8.8. Упоминания актуальной базы `1.7.32b45` и статусов P136/P137 ниже относятся к срезу 2026-12-14 (§23–25). Историческая консолидация 2026-12-08 сохранена. **Статус:** консолидированный технический справочник по исследованному подмножеству протокола, не официальная спецификация производителя и не декларация полной физической приёмки.

**Исследованный source baseline:** [0b1eea1d063d879bc2685cedbdbe9449b1b5fce0](https://github.com/alexsudakov/comelit/commit/0b1eea1d063d879bc2685cedbdbe9449b1b5fce0), tree `46b66342747a6fffc1597ec31af26098d3f599fc`. Manifest: `1.7.32b31`; README обозначает стабильную ветку 1.7.31. Это разные понятия; ни одно само по себе не подтверждает установленную версию. P130 — диагностический, а не физически квалифицированный релиз. Фактический readback HA b31 и native SHA256, отрицательный LIVE-тест и ограничения наблюдения приведены в §18. История исследовательских фаз сохранена; этот документ её не переписывает и не разрешает повторное выполнение экспериментов.

**Историческая исследованная/установленная база на 2026-12-14:** `1.7.32b45`, [PR #393](https://github.com/alexsudakov/comelit/pull/393), production component tree `088918656d22647b743c8fcd2427153fde382453`, qualification/merge identity in §23. HA integration was disabled by the owner for S1; re-enable/readback not yet established. §1–18 (b31 and earlier) and §19–22 (b44) are historical; their status statements do not override §23–25. P136 physical NOT_ACCEPTED; P137 NOT_STARTED.

> **Срез 2026-12-17:** stable [1.7.32](https://github.com/alexsudakov/comelit/releases/tag/1.7.32) опубликован через #398, main `5f6cdfe0e72f5c871a55e13ea1d8d4368e794549`, qualified tree `084b397bd6c88a8fc3b28b544a6710ec5f85d467`. Функциональный код и native binaries идентичны физически проверенной b48; [B48_PHYSICAL_ACCEPTANCE_PASS](codex-completion/B48_PHYSICAL_ACCEPTANCE.md), #319 закрыт. Владелец подтвердил установку стабильной версии через HACS, restart HA и reload клиентов; отдельный installed readback 1.7.32 не выполнялся. Ограничения A5a, Telegram delivery, warm park, graceful close и непроведённые Door/Gate испытания сохранены. Старые статусы NOT_ACCEPTED/OPEN в исторических разделах относятся к своим срезам, не к текущему релизу. [Архив P133/P134 и точные ссылки на исследовательские инструменты](research/p133-p134-protocol-evidence-archive.md) сохраняет результаты, отсутствовавшие в этом справочнике. Новая разработка отдельно: #341 VIP token, #400 Gate, #399 full-duplex; #356 наблюдение. #348 закрыт решением владельца, текущие обязательные CI checks сохраняются.

## 1. Как читать доказательства

| Маркер | Что действительно означает |
|---|---|
| PROVEN_STATIC | Установлено из конкретного исходного кода или ранее проверенного статического анализа официального клиента. Не означает, что код исполнялся. |
| PROVEN_OFFLINE | Проверено offline-парсером, compiled/synthetic harness, differential test или декодированием замороженного захвата. Не означает принятие пакетов реальным устройством. |
| CAPTURE_VALIDATED | Структурное отношение установлено в указанном сетевом захвате. Не универсальный закон для всех устройств/версий. |
| LIVE_POSITIVE / LIVE_NEGATIVE | Конкретный ограниченный опыт на устройстве подтвердил / опроверг указанное свойство в своих условиях. Не общий PASS всей системы. |
| OBSERVED | Реальный факт из отчёта, лога или наблюдения владельца; причинность и недоступные первичные данные не додумываются. |
| PARTIAL | Закрыта только часть вопроса. |
| NOT_PROVEN / UNKNOWN | Нет достаточного доказательства. |
| REJECTED | Гипотеза не согласуется с указанным доказательством; исторический артефакт не удаляется. |
| BLOCKED / NOT_RUN | Проверка не завершена или не запускалась; это не отрицательный результат протокола. |

У факта могут одновременно быть разные уровни доказательности: например, wire layout подтверждён захватом, генератор — compiled harness, физическая работоспособность именно текущей сборки — ещё нет.

**Метод исходной консолидации (до дополнений §17–18).** Прочитаны актуальный общий [контракт Hermes](https://github.com/alexsudakov/hermes-dev-v2/blob/main/docs/project-instructions-general.md), дерево Comelit (1035 записей, без truncation), выбранные первичные research reports, текущие Python/C участки, native transform/harness, release reports, issue/PR metadata и предоставленные исторические handoff. Ссылки ниже ведут к источникам и не заменяют их. Полный построчный аудит всех 1035 записей, повторная верификация всех исторических экспериментов и переанализ сырых PCAP/APK в этом срезе не выполнялись. Частные артефакты CT120/CT122 не доступны непосредственно через GitHub. Их сохранённые результаты приводятся по атрибутированным отчётам, а не как новое доказательство. Новых тестов, сетевых запросов к Comelit, действий с HA или физическим оборудованием не выполнялось.

### 1.1 Историческое резюме состояния (b31/b33)

Актуальные уточнения и приоритеты на b44 — §19–22; не использовать эту историческую таблицу как текущий verdict.

| Возможность | Доказанность | Ограничение |
|---|---|---|
| Cloud P2P bootstrap, ICE, PseudoTCP, ViP auth/config, CTPP | LIVE_POSITIVE исторических реализаций; PROVEN_STATIC текущих путей | Не гарантирует media READY или доступность другого клиента |
| Persistent Ring listener | LIVE_POSITIVE для входящего Entrance | Gate incoming Ring и глобальная call identity не доказаны в сопоставимой мере |
| Entrance Door без активного media | LIVE_POSITIVE исторических одноразовых физических испытаний | Физический эффект не следует из generic ACK |
| Gate | OBSERVED: владелец подтвердил открытие на 1.7.32b1 | Нет контролируемой сквозной трассы actuation; активный media-профиль не доказан |
| Самостоятельный просмотр Entrance | LIVE_POSITIVE на прежних реализациях и b26–b31 для получения движущегося видео | Нормальное завершение и повторное открытие текущего unified preview не стабилизированы |
| Входящий Ring → attached media → video/snapshot | LIVE_POSITIVE R57 | Тогда же STOP timeout; не сквозной PASS |
| H.264 / PCMA receive/depacketization | CAPTURE_VALIDATED + PROVEN_OFFLINE, video delivery LIVE_POSITIVE | Фиксированная геометрия, payload types и длительность не универсальны |
| Продление старого preview посредством refresh | LIVE_POSITIVE R65, 115 s | Причина внутреннего cutoff не доказана; нынешний P128 иной call-bound механизм |
| Ring прерывает активное preview официального приложения | CAPTURE_VALIDATED, независимое наблюдение UI | Не доказана внутренняя причина в firmware |
| P128 unified ownership/handoff | PROVEN_OFFLINE на квалифицированном кандидате | #319 OPEN; физические B/C не завершены |
| Preview RELEASE/RTPC CLOSE b31 | PROVEN_STATIC и offline harness; физическое отсутствие подтверждения RELEASE; LIVE §18: пропущен ACK на MEDIAREQ10, RTP 15.98 s | Конкретный RX defect подтверждён; причинность cutoff/RELEASE ещё не закрыта; нельзя автоматически снять reservation |
| Answer, Hangup, full-duplex audio | NOT_PROVEN для production | Отдельный scope; наличие входящего/исходящего PCMA не доказывает управление разговором |

## 2. Архитектура и границы

Comelit ViP в исследованной установке — не обычная IP-камера, с которой достаточно один раз получить RTSP URL. Управление домофоном использует cloud-assisted P2P, ICE, PseudoTCP, Viper channels, CTP call signaling и отдельный медиатранспорт. В составе проекта существуют обычные HA камеры, но их RTSP/HLS/WebCodecs не надо смешивать с Comelit Entrance.

```text
Home Assistant / Comelit config entry
   ├─ OAuth + cloud P2P negotiation (HTTPS, SDP)
   ├─ native listener: ICE → PseudoTCP → ViP framing
   │     ├─ authorization / configuration / CTPP registration
   │     ├─ CTP call signaling, incoming Ring, explicit Door/Gate
   │     └─ unified preview / attached call media (P128+)
   ├─ one upstream media owner, independent consumer leases
   │     └─ wrapped RTP → local RTP/SDP → HA Stream or Mini App
   └─ backend call state, Ring recording/snapshot events, UI
```

HA — production owner; CT120 и Hermes/CT122 — development/evidence only. Native helper + bundled libraries поставляются в компоненте, HACS — installation/update. Старые BridgeClient, signed P13/P14 interfaces и отдельный media helper являются историческими/совместимыми путями, не требованием нового сервера. См. [README](../README.md), [HA target architecture](ha-integration-target-architecture.md), [integration initialization](../custom_components/comelit/__init__.py), [native runtime](../custom_components/comelit/runtime.py).

### 2.1 Три поколения ownership

1. **Ранний research P30–P78.** Раздельные эксперименты с signaling, RTPC, transport/decoder; гипотеза о coexistence persistent listener оставалась открытой.
2. **Старое production media (P80–P127).** Отдельный media-owner bootstrap требовал остановить/поставить на паузу persistent listener, запретить reconnect, подтвердить отсутствие его сессии, затем запустить отдельный media helper. После подтверждённого teardown — восстановить listener. Attached inbound Ring отдельно переиспользовал listener. См. [исторический media architecture](intercom-media-session-architecture.md) и [camera-owned lifecycle](camera-owned-media-lifecycle.md).
3. **P128+ / текущий unified transport.** Предпросмотр и attached media управляются одним persistent native listener и используют текущую регистрацию. Python передаёт команды текущему процессу, scoped generation, а не создаёт вторую P2P-сессию. Старые pause/start правила применимы только к старому separate-owner path, не являются инструкцией останавливать P128 listener для каждого preview. В codebase сохранились оба пути. См. [P128 #366](https://github.com/alexsudakov/comelit/pull/366), [P128 C](../safety-poc/research/media/v1/entrance_p128_preview.c), [P128 transform](../safety-poc/research/media/v1/entrance_p128_unified_transport_transform.py), [media transport](../custom_components/comelit/media_transport.py).

Общий инвариант всех поколений: один upstream media owner, не один downstream viewer; один writer, привязка всех сообщений к текущей транзакции, отсутствие противоречивых владельцев.

## 3. Cloud, авторизация и установление P2P

### 3.1 Cloud bootstrap

[cloud.py](../custom_components/comelit/cloud.py): `async_negotiate_p2p` отправляет HTTPS POST `/servicerest/p2p/start` к официальному API. JSON содержит device UUID, authMode `user_viper_token`, VIP secret, timeout и base64 локального SDP; protocol name `viper_p2p_v2`, version 1. Authorization — OAuth bearer. Ответ должен быть успешным HTTP, JSON object, `data.sdp` nonempty valid base64 UTF-8 и структурно допустимый remote SDP. Реальные UUID, токены, SDP и endpoints установки не публикуются.

[oauth.py](../custom_components/comelit/oauth.py) реализует refresh access token с запасом времени 300 s, раздельную классификацию ошибок/reauth. Один разрешённый bootstrap retry после HTTP 401 и refresh — не retry Door и не повторный physical actuation. [sdp.py](../custom_components/comelit/sdp.py) преобразует и проверяет offer; недопустимые или неоднозначные поля отклоняются. [Диагностика response.result](p2p-response-result-inspection.md): SUCCESS/TIMEOUT/UNKNOWN — классификация, не root cause; payload не логировать.

### 3.2 Подтверждённая инициализация официального приложения

[Official app reset/init PCAP, 2026-11-04](research/issue-319-official-app-init-pcap-2026-11-04.md): SHA256 bf75508f7e0ef4cb0eadf5c888a624d4cb206219735f290d52a8c80117b3f8c7; 555 IPv4 packets, 35 STUN, две ICE/PseudoTCP сессии. В первой `server-info → user-cloud-activation → access → get-configuration` с JSON response-code 200; вторая access/configuration, CTPP, CSPB, INFO, ECHO, server-info, push-info и keep-alive. Это захват инициализации, не Ring. TLS трафик не раскрывает HTTP content; push-info response-code 200 не доказывает доставку push; причина окончания первой сессии не доказана.

[Native frozen base](../safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c) реализует real ICE/PseudoTCP transport, ECHO, UAUT auth, UCFG configuration, CTPP/CSPB open/init/ACK, receiver и persistent Ring/Door dispatch. Read-only proof P12: CONNECT → AUTHENTICATE → LOAD_CONFIGURATION → DISCOVER_TARGETS → CLOSE. Session/control writes допустимы только в рамках соответствующей авторизации; они не являются relay commands. [P12 readiness](../safety-poc/docs/P12_READONLY_TRANSPORT_READINESS.md).

**Не доказано:** универсальный onboarding всех устройств, полностью автоматическое получение VIP token (#341), механизм push как production trigger, внутренние причины облачных таймаутов и политика количества сессий на всех прошивках. Нельзя считать HTTP/ICE/PseudoTCP ready доказательством завершения регистрации и тем более media readiness.

## 4. Wire model: разделять уровни

### 4.1 Внешний транспорт и ViP frame

CAPTURE_VALIDATED: выбранная ICE lane содержит STUN, PseudoTCP сегменты и прямые Viper-wrapped datagrams. В исследованных PseudoTCP captures — 24-byte transport header, sequence at offset 4; контрольный stream реконструируется с учётом последовательности/повторов/конфликтов. Не классифицировать packet только по длине.

Внешнее ViP framing имеет 8-byte overhead, family `0x0006`, little-endian длину тела и request/channel handle. Native writer `p12_queue_vip_frame` — единственная точка внешнего framing; уже сформированный ViP frame нельзя повторно подавать как body (двойные 8 bytes). Нулевой request/channel применяется для CONTROL, зарегистрированный CTPP handle — для CTP. Direct RTP datagrams несут аналогичный 8-byte wrapper. Источники: [wire shape reconciliation](../safety-poc/docs/WIRE_SHAPE_RECONCILIATION.md), [native writer](../safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c), [PCAP parser report](research/issue-319-official-app-ring-interrupt-active-preview-2026-11-04.md).

### 4.2 Viper channel control: ABCD OPEN and 01EF CLOSE

| Примитив | Подтверждённое структурное отношение |
|---|---|
| OPEN | ABCD family, opcode 1, declared payload length 7, envelope 15 bytes, channel tag (CTPP/CSPB/RTPC по соответствующему профилю), target at bytes 12:14 LE, one-byte transport at byte 14 |
| RESPONSE | opcode 2, declared payload length 4, envelope 12 bytes; echo того же target, проверка status/reserved; opposite direction; уникальное ранее выданное OPEN |
| CLOSE | family 0x01EF (LE `ef 01`), opcode 3, 10 bytes, declared length 2, target LE16 at offset 8; CAPTURE_VALIDATED 2026-12-08 |
| CLOSE RESPONSE | family 0x01EF, opcode 4, 12 bytes, declared length 4, same target at offset 8, status at offset 10; match opposite direction and outstanding current channel operation |
| RTPC OPEN trailer | P70/P71: transport=1 для RTPC из native channel map, а не нулевой pad и не часть target ID |
| Runtime allocation | P73: low15 counter seed from runtime rand; upper halfword/state, increment mod 0x8000, skip occupied incl. MGMT id 0, bounded exhaustion. P74 связывает генерацию с allocator state. P128 allocator имеет свою защиту от повторного использования пар; не переносить старые IDs. |

[Control pairing P68](../safety-poc/research/media/v1/P68_CONTROL_PAIRING.md), [P69](../safety-poc/research/media/v1/P69_OPEN_TRAILER.md), [P70 static native](../safety-poc/research/media/v1/P70_RTPC_OPEN_STATIC_PROVENANCE.md), [P73 allocator](../safety-poc/research/media/v1/P73_RTPC_TARGET_ID_STATIC_PROVENANCE.md), [P74 composition](../safety-poc/research/media/v1/P74_ALLOCATOR_BACKED_RTPC_MEDIA_GENERATION.md), [P75](../safety-poc/research/media/v1/P75_RTPC_CONTROL_MEDIA_STATE_MACHINE.md), [P76 C parity](../safety-poc/research/media/v1/P76_RTPC_C_RUNTIME_PARITY.md).

REJECTED: P67 zero-filled template and nearest-response echo; P68 zero OPEN trailer; P72 caller-supplied observed IDs как окончательная генерация. P75 требует независимого pairing обоих ответов; жёсткий общий порядок всех независимых device CONTROL responses не нужен. P76 доказал offline Python/C parity, reused registered CTPP, no second OPEN, Door unreachable, но сам не выполнял live media.

### 4.3 Внутренний CTP envelope

R30 уточнил слой, раньше ошибочно названный prefix/action. Ниже byte offsets — zero-based внутри payload ViP CTPP, не внутри UDP.

| Offset | Size | Meaning |
|---|---:|---|
| 0 | 1 | flags (SYN/DATA/FIN family, empty ACK flags=0 в проверенных профилях) |
| 1 | 1 | CTP version 0x18 |
| 2 | 2 | direction-specific CTP connection, BE |
| 4 | 1 | sequence (modulo 256) |
| 5 | 1 | acknowledgement |
| 6 | 2 | inner body length N, BE; **не opcode** |
| 8 | N | inner body, actual opcode begins here where applicable |
| after body | variable | padding to 4-byte alignment |
| after padding | 4 | terminal marker |
| next | 10 | source logical address |
| next | 10 | destination logical address |

PROVEN_STATIC / CAPTURE_VALIDATED по [R30 envelope](../safety-poc/research/media/v1/P116_R30_CALL_BOUND_CTP_ENVELOPE_RECOVERY.md), [R35 native serializer](../safety-poc/research/media/v1/entrance_p116_r35_attached_media_native_transform.py), [R42 physical capture](../safety-poc/research/media/v1/P116_R42_PHYSICAL_CALL_CAPTURE_AND_ATTACHED_RUNTIME.md). Exact length, version, flags, inner bounds, padding/trailer, address roles, current request/channel и direction проверяются совместно. Не использовать substring match как production parser. Actual semantic opcode читается из validated inner_body, а не из length field.

**Четыре разные identity:**

- outer registered CTPP channel;
- CTP connection pair (для захваченного call направление меняет high bit XOR 0x8000);
- allocated Viper RTPC media RX channel (связан с media OPEN/STOP и direct RTP);
- локальная generation/owner и HA event_id.

Они не взаимозаменяемы. В R42 подтверждена связь actual allocated media RX channel → MEDIAREQ26 OPEN → inbound RTP → STOP, а не channel = call CTP = CTPP. Даже корректная пара CTP не является глобальным native physical call ID между регистрациями. Локальный hash, таймер, generation, UUID события не могут заменять доказанную identity.

### 4.4 Примитивы CTP и границы классификации

| Semantic | Evidence |
|---|---|
| INVITE | inner opcode 0x0001, SYN profile flags 0xc0, inner length 40; это наблюдаемый CALL_INIT в listener path |
| CAPABILITIES | inner opcode 0x0003, 8-byte body, capability word LE32; исторически local 0x27, peer 0x1b в official captures и R57; не универсальная константа для всех peers |
| ALERTING | call adoption signaling; подтверждено R54/R57 |
| empty ACK | flags=0, inner length 0, matching connection/roles and expected ack; transport ACK — иной уровень |
| empty DATA | flags=0x40, inner length 0, total CTP length 32; 13/13 scoped empty ACK with acknowledgement equal to the DATA sequence (no +1). Observed approx. 20 s cadence; probable transaction keepalive, causality not proven. |
| DATA+FIN | flags=0x60; final client MEDIAREQ26 STOP in 10/10 investigated video sessions. Not itself proof of remote resource release. |
| MEDIAREQ | inner opcode 0x0011; observed short len10 action 0x18 OPEN/0x98 STOP (audio-related), long len26 action 0x14 OPEN/0x94 STOP (video-related); channel LE16 at inner offset 8. Separate profiles; LIVE §18: five inbound len10 OPEN copies with same seq=2, no CTP ACK advancing past that message; b31 has no matching handler. Causal role and full bidirectional audio requirements for video-only remain unproven. |
| RELEASE | inner opcode 0x000e; P129 ordinary preview local close corrected DATA length 3, reason 0; peer release в других структурно валидных формах требует своего classifier |
| control DATA 0x000c | flags=0x40, inner length 2; 9/9 successful previews before first video OPEN; scoped empty ACK=(seq+1) mod 256 incl. 255→0. P130/b31 handles it only in ACTIVE/RELEASE, a source-level discrepancy. LIVE §18: first post-OPEN frame has piggyback ack=2, retry ack=3, HA ACKs retry; not proven root cause. |
| generic 0x1800 | исторический outer-prefix representation ACK, не специальное video ACK и не физический Door ACK |

Источник [R52 capability correlation](../safety-poc/research/media/v1/P116_R52_OFFICIAL_CAPTURE_CAPABILITY_WORD_CORRELATION.md), [official overlap](research/issue-319-official-app-ring-interrupt-active-preview-2026-11-04.md), [R57](../safety-poc/research/media/v1/P116_R57_CANARY2_LIVE_RESULT.md), [P129 follow-up](codex-completion/P129_ACK_FOLLOWUP.md), [current native preview](../safety-poc/research/media/v1/entrance_p128_preview.c). Исторические названия `0x0028`, `0x0008`, `0x000A`, `0x001A` в ранних reports не переносить механически как actual inner opcode. Сопоставлять слой и конкретный профиль.

### 4.5 TX/RX scheduling

Base P12 writer — single pending slot; queue → complete flush → transition. Partial writes/EWOULDBLOCK не дают права освободить slot, повторить сообщение или увеличить sequence. Каждое completion относится к своему kind/owner. Device CAPABILITIES может прийти до окончания local triplet — буферизовать validated fields и ACK после допустимого flush, не путать очередь с отправкой. Duplicate, stale, future, foreign or malformed responses не закрывают ожидаемую stage. ACK может быть cumulative, но нельзя подменять им точное release proof другой транзакции.

Источники: [base C](../safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c), [R54 transform](../safety-poc/research/media/v1/entrance_p116_r54_call_adoption_listener_transform.py), [R56 TX scheduling](../safety-poc/research/media/v1/P116_R56_TX_SCHEDULING_AND_QUEUE_ATTRIBUTION_CORRECTIVE.md), [#319 R10 fake harness](../safety-poc/research/media/v1/ISSUE_319_R10_MEDIA_OWNER_CALL_ADAPTER_RESULT.md), [P128 transform](../safety-poc/research/media/v1/entrance_p128_unified_transport_transform.py). R10 моделирует приоритет adoption над refresh, отсутствие повторов и одного writer, но модель не разрешает production TX.

## 5. Door и Gate (подъезд и калитка)

### 5.1 История доказательства

Ранний safety-PoC v0.4–v0.6: synthetic six-write model (две группы INIT/COMMAND/CONFIRM), outer framing parity; без реальных actuator bytes/network. Этот исторический six-write fixture не является актуальным standalone native profile. P13 физическая функциональность подтверждена отдельно: протокол UNKNOWN_OUTCOME, Door-specific ACK UNPROVEN, оператор наблюдал OPENED. G1B повторил отдельно разрешённую single-use acceptance на immutable release; no resend. P14 перевёл концепцию в reusable service; не активировать старые одноразовые gates.

Источник [historical Door transaction](../safety-poc/docs/CONTROL_PLANE_AND_TRANSACTION.md), [P13 hardening & physical evidence](../safety-poc/docs/P13_PRODUCTION_HARDENING.md), [P14](../safety-poc/docs/P14_HOME_ASSISTANT_ONE_SHOT_SERVICE.md), [transport boundary](../safety-poc/docs/TRANSPORT_BOUNDARY_CONTRACT.md).

### 5.2 Топология

`entrance` и `gate` — разные semantic targets, разные peer roles. Historic Ring mapping входящего Entrance доказан физическим вызовом; Gate peer идентификация независимо подтверждена R63 passive capture, конфигурация `action=peer` с output-index. R63 не увидел actuation body в этом захвате: connection attempts не равны открытию. Применён параметризованный peer/TAP algorithm с provenance из ранее проверенной реализации; см. [R61](../safety-poc/research/media/v1/P116_R61_GATE_ACTUATION_PROFILE_FORENSIC.md), [R63](../safety-poc/research/media/v1/P116_R63_GATE_PEER_TAP_ACTUATION.md), [Gate validation](gate-live-validation.md). Значения адресов конкретной установки здесь сознательно не дублируются.

На 2026-10-03 владелец наблюдал открытие Gate на 1.7.32b1. Это OBSERVED physical effect; controlled trace NOT_RUN, не доказательство wire ACK semantics или Gate incoming Ring/video. Текущий `const.py` допускает оба semantic targets с validated capability flags, но флаг в source сам по себе не заменяет эксперимент. [const](../custom_components/comelit/const.py), [ring mapping](../custom_components/comelit/ring_event.py).

### 5.3 Выбор профиля

| Context | Исторически подтверждённый или реализованный путь | Предел |
|---|---|---|
| Listener idle/ready, standalone | Persistent CTPP five-write peer/TAP profile; reused connection, без нового CTPP | Один user operation, не пять пользовательских действий; generic response не physical feedback |
| Attached real call with active media | R66/1.7.10 CALL_TIME_SINGLE, одна 48-byte call-bound запись для Entrance, актуальная CTP connection/sequence | Gate не повышен до этого профиля; initial R66 wrong-profile defect исправлялся до release; физическая приёмка именно новой версии отдельно |
| Старый separately bootstrapped preview | P122, 1.7.11–1.7.13: одна 48-byte active-video Entrance write на существующем media CTPP | Gate blocked; первый P122 press был подтверждён владельцем физически, второй старой версии был отклонён до TX |
| P123 manual repeat | Separate new user operation after 1000 ms settle, provenance последнего completed Door TX, no overlapping send | Offline harness показал второй write только после settle; не трактовать это как автоматический retry или подтверждение второй физической операции |
| P128 unified | Текущая native transform увязывает call/preview owner и sequence, gated call-time TX на одной регистрации | Старые live profiles не доказывают все актуальные combinations; при busy/ambiguous ownership reject, не создавать второй tunnel |

Источники: [R66](../safety-poc/research/media/v1/P116_R66_CALL_TIME_DOOR_SINGLE_MESSAGE.md), [1.7.10](releases/1.7.10-door-active-call-single-message.md), [1.7.11](releases/1.7.11-on-demand-media-door.md), [P122 gate correction](../safety-poc/research/media/v1/P122_ACTIVE_MEDIA_ELIGIBILITY_RESULT.md), [P123 observation](../safety-poc/research/media/v1/P123_MANUAL_P122_DOOR_REPEAT_SCOPE.md), [1.7.13 promotion](releases/1.7.13-repeat-manual-p122-door.md), [current outcome classifier](../custom_components/comelit/door_outcome.py), [button](../custom_components/comelit/button.py), [supervisor](../custom_components/comelit/supervisor.py).

P122 важный урок: старый predicate `ENTRANCE_SIGNAL_OBSERVE_MEDIA` был несовместим с P85 production transition `ENTRANCE_SIGNAL_DONE`; обновление scope readiness, а не изменение Door wire profile. P123 исправил смешение session-wide lockout и in-flight operation; это не снятие общего one-shot требования.

Исторические standalone profile five-write sequence и active-call one-write opcode/roles документированы в R63/R66 и release reports; разные форматы описывают разные wire layers, поэтому не собирать пакет из их названий. Реальные command payload, apartment IDs, relay destination и секреты установки в этот публичный справочник не включаются. Для разработки используется существующий target-parameterized serializer, а не literal capture replay.

### 5.4 Непреложные правила

- Только явное действие пользователя, semantic target allowlist и backend eligibility; one accepted request → at most one actuation operation. На frontend один button.press; Mini App одноразовый action nonce. Double-click/busy/inflight обрабатываются на своём уровне.
- PROVEN_NOT_SENT/REJECTED до необратимого send; после частичного/неподтверждённого send — UNKNOWN_OUTCOME/AMBIGUOUS. Никогда retry из-за неизвестности. Отдельное новое ручное нажатие после завершения предыдущей операции — не retry.
- `door_one_shot_sequence_sent` в текущем коде: standalone 5 writes, CALL_TIME_SINGLE 1 write и committed sequence, existing CTPP reused, допустимый outcome ACKED/UNKNOWN_OUTCOME. Это local TX evidence, не физический результат.
- Generic ACK, protocol ACK, initiated, завершение HA service и физическое открытие — четыре разных события. Только независимое наблюдение/feedback даёт право утверждать physical effect. Не выводить физическое открытие из успешного HTTP.
- Media lifecycle, reconnect, diagnostics, thumbnail, Ring notification никогда сами не вызывают Door/Gate. Live verification требует отдельного разрешения, no retry.

## 6. Входящий звонок и call state

Реконструкция явно принятого и завершённого входящего вызова приведена в §8.7. Здесь описана база P139B/C.

### 6.1 Listener и detection

`ring_event.py`: closed mapping, только DEVICE_TO_CLIENT CALL_INIT с согласованным panel, отсутствие/conflict/unknown fail closed. Первичный [Ring Event Contract](../safety-poc/docs/RING_EVENT_CONTRACT.md) физически подтверждает Entrance, но не глобальный call_id. `runtime.py` нормализует native markers, backend event `comelit_ring`, локальный event_id связывает snapshot, recording, UI и interaction. `sensor.comelit_call_state` — backend authority, не DOM/video state. `call_state.py` содержит idle/ringing/answering/in_call/ending/error; tracker публикует переходы по native evidence из §8.7. Таймер 120 s сам по себе не подтверждает завершение вызова.

### 6.2 Входящая attached media: почему bare MEDIAREQ26 не работает

R29I: один real incoming call, один bare registered-CTPP mediareq26, 30.015 s observation, video/audio 0/0, без peer media-open response. Это LIVE_NEGATIVE конкретного bare path. R29A static доказал `CallFsm::start_videorx → csp_send_mediareq26 → ctp_write(call_ctp_id,msg,26)` и allocation Viper media RX. R30 восстановил отсутствующий CTP envelope, R35/R42 привязали его к call transaction. [R29A wire](../safety-poc/research/media/v1/P116_R29A_INBOUND_MEDIA_WIRE_CONTRACT.md), [R30 negative and correction](../safety-poc/research/media/v1/P116_R30_CALL_BOUND_CTP_ENVELOPE_RECOVERY.md).

R42 official incoming capture: reported INVITE, MEDIAREQ26 OPEN, first RTP ~395 ms после OPEN, STOP, ~51.7 s decoded H.264 320×240 ~25 fps. Raw capture был недоступен в R42 worktree. 2026-12-08 raw PCAP re-read: SHA256 107e39f517aefe3023b9c2af1047657879715ac77d7d744a1619d1155b1213cd; first MEDIAREQ26 OPEN +8.685 s after INVITE, first RTP +0.395 s after OPEN, 5260 video RTP packets / 1294 distinct RTP timestamps / 51.736 s. CAPTURE_VALIDATED for signaling and RTP; prior decode geometry not re-decoded. Call pair XOR 0x8000 и actual allocated RTPC channel relation — capture facts. R43–R54 восстановили adoption serializers, capabilities provenance и scheduling, R44–R46 simulated peer/harness, R55–R57 refined diagnostics.

```text
incoming INVITE
  → validate transaction, source/dest, generation
  → INVITE ACK flush
  → local CAPABILITIES flush
  → local ALERTING flush
  → peer CAPABILITIES (matching call, video bit)
  → peer DATA ACK flush
  → allocate/open Viper media RX channel
  → call-bound MEDIAREQ26 OPEN (opcode 0x0011, action 0x14 in validated profile)
  → wrapped RTP on that channel
```

R35 historical STOP serializer action 0x94; official overlap trace additionally содержит отдельную 10-byte control action 0x98. Нельзя считать все MEDIAREQ STOP одинаковыми по длине/flags; разные media control forms имеют отдельную provenance. [R35 implementation](../safety-poc/research/media/v1/entrance_p116_r35_attached_media_native_transform.py), [R54 implementation](../safety-poc/research/media/v1/entrance_p116_r54_call_adoption_listener_transform.py), [R42](../safety-poc/research/media/v1/P116_R42_PHYSICAL_CALL_CAPTURE_AND_ATTACHED_RUNTIME.md).

**R57 live canary #2, 2026-09-22:** CALL_ADOPTION, peer capabilities, peer data ACK flush, same-session media open, RTP/H264, user-visible video and screenshot — true. First RTP примерно через 0.72 s от Ring marker. STOP_SENT был, HA stop timeout через 10 s; stream demux timeout после удаления SDP. Door/Gate не тестировались. Это positive media-delivery evidence и negative teardown evidence в одной сессии, а не общий PASS. [R57 live result](../safety-poc/research/media/v1/P116_R57_CANARY2_LIVE_RESULT.md).

### 6.3 Дедупликация и поколения

P128 `p128_ignore_invite` проверяет structural SYN/INVITE и хранит within-registration key из connection, initial sequence, source/dest roles; одинаковый retransmit подавляется, повторное использование pair помечается ambiguous. Это scope одного PseudoTCP/CTPP invocation, не доказательство identity across reconnect. CTP connection pair allocator не должен коллидировать с reserved channels. Не смешивать содержимое frame SHA с уникальностью physical Ring. `ring_episode.py` хранит bounded evidence ledger; snapshot/diagnostics не authority для нового Ring.

Issue [#355](https://github.com/alexsudakov/comelit/issues/355) документирует дефект старого unmerged [#354](https://github.com/alexsudakov/comelit/pull/354): content token/reset/eviction и независимый emitter не доказывают cross-owner dedup. Не merge старый emitter как shortcut. P128 реализовал другой подход, но #319 physical acceptance остаётся открытой. Подлинный новый call должен отличаться от retransmission доказанным scoped protocol relation; при неоднозначности не эмитить второй comelit_ring на основании времени или hash. [P128 C](../safety-poc/research/media/v1/entrance_p128_preview.c), [ring ledger](../custom_components/comelit/ring_episode.py), [offline proof matrix](../safety-poc/research/media/v1/ISSUE_319_RELEASE_CALL_INIT_OFFLINE_PROOF_MATRIX.md).

## 7. Самостоятельная активация Entrance camera: исторический и текущий профили

### 7.1 Ранние signaling experiments

P30 one-shot observation (historical PR [#37](https://github.com/alexsudakov/comelit/pull/37), предоставленный handoff): self-activation signaling, client video event, device video event пришли; без device-event ACK продолжался приём PseudoTCP. 3 metadata events / 119 bytes / maximum 48 bytes за 3 s. Listener restore PASS, Door не затронут. Payload не сохранён. Размеры не доказывают video; причинная обязательность ACK device 0x0008 не установлена этим опытом.

P46–P76 составили runtime-generated control path. В старом self-activation profile последовательность includes client/device video events, device 0x0002 gate, two RTPC OPENs, one independent device OPEN and matched RESPONSEs, client 0x000A (44-byte body, first RTPC allocation), device 0x000A and reciprocal ACKs, client 0x001A (60-byte body, second allocation, video parameters and roles), structural ACK before media active. P97 завершил post-000A ACK cycle. В прежних reports эти метки содержат legacy body-length/action names; их нельзя смешивать с R30 true opcode.

[P72](../safety-poc/research/media/v1/P72_RTPC_CLIENT_MEDIA_GENERATION_CONTRACT.md), [P75](../safety-poc/research/media/v1/P75_RTPC_CONTROL_MEDIA_STATE_MACHINE.md), [P76](../safety-poc/research/media/v1/P76_RTPC_C_RUNTIME_PARITY.md), [P78 offline launcher](../safety-poc/research/media/v1/P78_ENTRANCE_MEDIA_ONE_SHOT_LIVE_CLOSURE.md), [R26 initial video request](../safety-poc/research/media/v1/P116_R26_D1_MEDIA_LEASE_REFRESH_ANALYSIS.md). P78 preparation report сам NOT_RUN, не приписывать ему успешную живую сессию; последующие R25/R65 — отдельные live proofs.

### 7.2 P128 unified preview (b26+)

Текущий production source при переданном listener runtime: `media_transport._async_start_preview` → local SDP/recovery shim → `runtime.request_preview` на текущем процессе → generation scoped `open` → bounded readiness. `P128_CONTROL_READY=true` связывает control process. `P128_PREVIEW=<generation> active/stopping/released/rejected/uncertain` обрабатывается только для current process/current owner. Native runtime `preview` хранит own CTP connection/sequence/ack/channel отдельно от inbound R54 call context.

```text
IDLE → INVITE → PEER_CAPS → PEER_ACK
     → RTPC_OPEN → RTPC_REPLY → MEDIA_OPEN → ACTIVE
     → RELEASE → STOP → RTPC_CLOSE → TERMINAL → IDLE (proof)
                                         └→ UNCERTAIN (no admission)
```

Native C строит outbound INVITE, capabilities, validates peer video request, opens actual RTPC channel, sends call-bound MEDIAREQ26. Local active marker/first RTP/first decoded frame — разные milestones. RTP forwarding disarmed during stop, но валидный late RTP должен оставаться классифицированным как RTP и не попадать в PseudoTCP fallback. `preview_try_terminal` требует release и, если channel существует, close confirmation; peer release ACK pending также исключает terminal. Native generation and durable reservation не должны сбрасываться обычным viewer close или restart.

Код: [P128 preview](../safety-poc/research/media/v1/entrance_p128_preview.c), [transform](../safety-poc/research/media/v1/entrance_p128_unified_transport_transform.py), [runtime](../custom_components/comelit/runtime.py), [media_transport](../custom_components/comelit/media_transport.py). Harness: [p128_unified_transport_harness.c](../safety-poc/tests/native/p128_unified_transport_harness.c). Текущий unified design не требует остановки listener в нормальном preview, но гарантии успешного remote release и повторного open остаются отдельными.

## 8. Media receive: RTP, video, audio, HA playback

### 8.1 P77 — доказанный format

Frozen `self_activation.pcap`, SHA256 f15bb1922f55237bfaeb570bd288f7023e0196c05e878dfdaa76ad165bbc044a, 3546 packets по R52. P77 результат [PR #80](https://github.com/alexsudakov/comelit/pull/80), [report](../safety-poc/research/media/v1/P77_ENTRANCE_MEDIA_OFFLINE_INTEGRATION_AND_LIVE_GAP_ANALYSIS.md), [extractor](../safety-poc/research/media/v1/entrance_p77_offset8_h264_extraction_contract.py):

- UDP → 8-byte wrapper → RTP v2. Проверяются wrapper length, actual channel, RTP header, extensions/padding/length, payload type и scoped state; не классифицировать по одному PT/размеру.
- Video PT99 H.264, single-NAL и FU-A в capture; extractor поддерживает также STAP-A, fail closed malformed/ambiguous. RTP timestamp/marker и sequence позволяют собрать AUs, FU-A reconstruct, затем Annex-B.
- 1210 video packets, 617 AUs, rejected AUs 0, 603 decoded frames, H.264 Baseline level 3.0, 320×240, yuv420p; ffmpeg decode exit0 без decode errors. Это конкретный stream sample; AU count не равен decoded frame count.
- Audio PT8 PCMA/G.711 A-law, 8000 Hz mono; D2C 1205 packets/192800 bytes/24.1 s, PT8 observed both directions. Это не proof microphone/full-duplex conversation или обязательности C2D audio.
- REJECTED для данного capture: raw Annex-B directly in UDP, RTP at offset 0, generic 0x1800 video-only ACK. Device 0x0008 pre-RTPC event, не ABCD CONTROL.

P77 extractor offline, P76 parity offline; не переносить capture resolution, SSRC, timestamp, channel IDs или packet counts как универсальную константу. Поддержка STAP-A кодом не доказывает его occurrence в захвате.

### 8.2 Demux и опасность LEN=24

[P105 forensic](../safety-poc/research/media/v1/P105_LEN24_FALLBACK_FORENSIC.md): live P99/P100 media reached active/audio/video then `PSEUDOTCP_NOTIFY_PACKET=FAIL LEN=24`, fatal native receive path. Frozen traces имели LEN24 34 и 761 datagrams, классификация UNKNOWN. LEN=24 структурно может удовлетворять wrapper+RTP (inner length 16, RTP v2, PT 8/99), поэтому blanket drop по длине неправомерен. R59 подтвердил внешний failure condition — `pseudo_tcp_socket_notify_packet` returned FALSE on inbound UDP; точная внутренняя причина libnice 0.1.22 не доказана. [R59](../safety-poc/research/media/v1/P116_R59_POST_CALL_PSEUDOTCP_LIFECYCLE_FORENSIC.md). P129 исправляет late RTP demux после disarm, но не объявляет любой PseudoTCP failure устранённым.

### 8.3 RTP → декодирование → HA/Mini App

Native forwards local RTP/SDP; HA stream consumes H264, snapshot/recording pipeline и Mini App могут иметь разные local consumers одного upstream. Исторический HLS startup defect: H264 non-IDR I picture не обязательно распознаётся как random-access для HA HLS. R24 recovery-point shim (только qualified NAL/AU conditions) добавлял recovery point, не произвольное превращение любого I в IDR. R25 2026-09-24 historical live proof: moving live video, HLS master/media/init/part HTTP200, 4 segments / 34 parts, first keyframe, 8 injected recovery points, 0 reported malformed/unsupported, 34.9 s upstream before cutoff. Counter evidence подтверждает mismatch как практическую причину для этого HLS path, но не любую browser проблему. [R23](../safety-poc/research/media/v1/P116_R23_H264_RANDOM_ACCESS_ROOT_CAUSE.md), [R24](../safety-poc/research/media/v1/P116_R24_RECOVERY_POINT_RTP_SHIM.md), [R25 live](../safety-poc/research/media/v1/P116_R25_RECOVERY_POINT_LIVE_VALIDATION.md), [h264_recovery.py](../custom_components/comelit/h264_recovery.py).

Текущая HA Card native camera viewer, Mini App primary H264 WebCodecs/WSS; ordinary allowlisted cameras resolve stream_source server-side, no raw source credentials to browser. Unsupported/failed primary may follow existing approved fallback policy; fallback not a second upstream Comelit owner. Ordinary surveillance is not Comelit intercom camera. [README](../README.md), [miniapp WebCodecs](miniapp-webcodecs-live-tab.md), [webcodecs.py](../custom_components/comelit/miniapp/webcodecs.py), [frontend](../custom_components/comelit/frontend/), [camera.py](../custom_components/comelit/camera.py).

1.7.29 warm park: disconnect hidden Entrance browser WSS/PyAV/decoder on tab switch, keep existing upstream only under bounded 60 s lease. Return acquires new viewer lease before releasing park. 1.7.30 serialized PyAV owner thread: read/close race correlated with reported Core SIGSEGV, no native backtrace; tests prove serialization, not absence of all crashes. 1.7.31 shared receive-side client-close watcher for Entrance and ordinary surveillance; old ordinary session observed remaining ~45 s after ~5 s view; source inspection established missing watcher. [1.7.29](releases/1.7.29-entrance-warm-park.md), [1.7.30](releases/1.7.30-pyav-safe-teardown.md), [1.7.31](releases/1.7.31-ordinary-webcodecs-client-close.md).

### 8.5 P139A — production audio transport: offline source audit (2026-12-17)

Issue [#399](https://github.com/alexsudakov/comelit/issues/399). Source baseline `5f6cdfe0e72f5c871a55e13ea1d8d4368e794549`. This is a separate repository-only research result, not a native implementation or physical qualification. Prior P139 direct-transport evidence is in [PR #402](https://github.com/alexsudakov/comelit/pull/402); it is not evidence of the ICE media envelope.

**Historical P2P TX evidence already exists.** [P77 report](../safety-poc/research/media/v1/P77_ENTRANCE_MEDIA_OFFLINE_INTEGRATION_AND_LIVE_GAP_ANALYSIS.md) records 806 CLIENT_TO_DEVICE PT8 packets, each with 160 media bytes, alongside 1205 DEVICE_TO_CLIENT PT8 packets and 1210 DEVICE_TO_CLIENT PT99 packets in the frozen self-activation capture identified in §8.1. All three streams were classified in the offset-8 wrapped RTP region. This is prior PROVEN_OFFLINE evidence, not a new raw-PCAP reanalysis. It establishes a historical P2P TX framing family, not the exact current TX channel/handle mapping or necessity of TX for video.

| UDP payload offset | Meaning / evidence |
|---|---|
| 0–1 | Wrapper profile bytes; TX semantics not established |
| 2–3 | Inner RTP length LE16; validated by P77 parser and P80 receive code |
| 4–7 | Wrapper profile bytes; exact TX field provenance not established |
| 8 onward | RTP v2; PT8 PCMA, 8000 Hz mono |
| RTP offset 0–11 | Standard minimal RTP header; sequence/timestamp/SSRC in network order |
| RTP offset 12 onward | 160-byte PCMA frame for the observed audio profile |

For the minimal 12-byte RTP header plus 160-byte frame, inner length is 172 and UDP payload length 180 (derived, not a universal packet-length classifier). [P77 parser](../safety-poc/research/media/v1/entrance_p77_offset8_h264_extraction_contract.py#L79-L110) checks length and optionally compares the six remaining profile bytes; it does not establish a TX serializer. Never replay RX profile bytes or captured identifiers.

**Current repository transport, PROVEN_STATIC (source, not installed binary):**
- [P80 receive](../safety-poc/research/media/v1/entrance_p80_ha_media_runtime_transform.py#L406-L545) validates RTP structure and PT8/PT99, learns the six-byte wrapper profile independently per PT, unwraps RTP and sends it to loopback. The profile comparison itself does not decode an allocated channel ID. The loopback sendto is not an upstream sender.
- [P128 transform](../safety-poc/research/media/v1/entrance_p128_unified_transport_transform.py#L448-L487) keeps stopped wrapped RTP out of PseudoTCP fallback and selects preview loopback ports 18199/18108 instead of 17899/17808. Nonzero inner length at bytes 2–3 distinguishes this shape from the zero PseudoTCP conversation. Do not feed wrapped media into the P12 CTP writer.
- [Persistent holder](../safety-poc/research/ring/v4_3/comelit_ice_offer_holder.v4-persistent.c#L4730-L4780) uses nice_agent_send(agent, stream_id, 1, len, buffer) for PseudoTCP datagrams, with a four-zero-byte conversation guard. The underlying ICE datagram API is a candidate media egress primitive; that guarded callback is not reusable for nonzero wrapped RTP. Direct media egress on the same selected ICE component is a supported hypothesis, not a proven production TX path.
- [R35 wiring](../safety-poc/research/media/v1/entrance_p116_r35_attached_media_native_transform.py#L625-L650) reuses the P80 receive gate and queues CTP control separately. [R42 runtime](../safety-poc/research/media/v1/entrance_p116_r42_attached_media_runtime_transform.py) allocates the local video RX channel before signaling MEDIAREQ26. Its tunnel flag 0x02 and LE16 channel serializer are corroborating video-path evidence, not sufficient proof of every short audio TX profile.

**Short MEDIAREQ direction and lifecycle:** prior P139 static analysis reports local start_audiorx requests peer TX, peer short OPEN requests local TX, peer STOP stops local TX; short form action 0x18/0x98, byte3 tunnel bit 1, address bytes4–7, port/channel LE16 bytes8–9 in the repository tunnel profile. [Preview control](../safety-poc/research/media/v1/entrance_p128_preview.c#L814-L875) and [incoming control](../safety-poc/research/media/v1/entrance_p128_preview.c#L1680-L1745) track peer short channel per transaction/generation, reject zero and conflicting video/CTPP channels, reject mismatched STOP, and ACK scoped duplicates without repeating state change. They do not validate all address/flag combinations or establish a TX channel object; no microphone/media TX is enabled. The current rejection of a different OPEN while a short channel is tracked is a conservative receive-only policy, not proof that the official protocol forbids replacement. Do not equate peer short channel, local allocated RX channel, CTP connection, RTP SSRC and outer handle.

**Remaining offline evidence gap:** exact byte provenance for wrapper offsets 0–1 and 4–7 in C2D audio, direction-specific binding to the peer short OPEN and any RTPC open/response, and whether viper_channel_send adds the wrapper itself or delegates to a lower sender. The P77 report explicitly leaves CONTROL-to-wrapper binding partial. Resolve by re-reading the frozen P77 P2P capture (SHA in §8.1), correlating both directions with short MEDIAREQ and RTPC channel allocation, and inspecting the official viper_channel_send call chain down to socket egress if capture correlation alone is ambiguous. Use anonymous equality/correlation and field-source evidence, not raw payloads or literal replay. The raw capture and proprietary disassembly were not available to this source audit; no claim of new capture validation is made.

**Verdict:** AUDIO_TRANSPORT_BLOCKED (exact TX wrapper/channel provenance), not AUDIO_TRANSPORT_READY. Historical wrapped C2D PT8 and current RX/control source narrow the gap substantially. Do not enable TX until the remaining mapping is established. Preserve one upstream owner, scoped generation, explicit mic authorization, bounded pacing, fail-closed STOP/cancellation, independent call terminal proof, and no new service. VOICE_STATUS misclassification is a separate implementation defect; no production files changed here. No live operations, Hermes run, native rebuild or runtime tests performed.

### 8.6 P139A follow-up — raw capture TX correlation (2026-12-17)

Offline re-read of nine uploaded classic PCAP/DLT_RAW files, using IPv4 UDP/TCP payload parsing, length-checked wrapped RTP and control signature correlation. No network/device operations. Four preview contexts in three captures provide matching peer RTPC OPEN (type RTPC, trailer 01), opposite-direction successful OPEN response, peer short MEDIAREQ10 OPEN (action 18, flags 02, zero IPv4, LE16 channel), and outgoing PT8 wrapper channel. The OPEN response and MEDIAREQ may interleave; do not impose a universal total order. Control correlation here is packet-local signature inspection, not full TCP/PseudoTCP reassembly or formal CTP cursor validation.

| Capture SHA256 | Transport | Contexts | C2D PT8 packets |
|---|---|---:|---:|
| f15bb1922f55237bfaeb570bd288f7023e0196c05e878dfdaa76ad165bbc044a | P2P UDP/PseudoTCP control | 1 | 806 |
| 40a80adcaa960fc89ec3aeb5747c613f8665eca55a30ffd85213e448417c9bee | P2P UDP/PseudoTCP control | 2 | 319 + 210 |
| d1b74e9ad5230f4e588fbf09abfc04a1c1bca2f3def5e5a27785ca9b6da8290b | Direct TCP control / UDP media | 1 | 1424 |

All 2759 C2D packets in these four contexts have wrapper bytes 0–1 = 00 06, bytes 2–3 = AC 00 (172 inner bytes), bytes 4–5 = peer-advertised short media channel LE16, bytes 6–7 = 00 00, then RTP v2 minimal header (12 bytes, PT8, marker clear) and 160 PCMA bytes. Each stream has one SSRC and every adjacent TX packet advances sequence by 1 and timestamp by 160 modulo field width, including the December 10.825 s mute gap. No new TX channel on unmute. The reverse audio channel equals the client's own short OPEN channel, not the peer channel. Channel values differ across contexts. Historical P77 extraction reported 1205 RX packets; this narrower structural count finds 1210 RX PT8 datagrams in the August file, not a claim that the historical extractor was wrong.

P2P TX uses the same observed UDP flow as the PseudoTCP control packets (opposite direction for RX); the media datagram itself is not a PseudoTCP segment. Direct capture instead carries control over TCP and the same wrapper over UDP. The capture-derived TX serializer is therefore: 00 06 + LE16(RTP length) + LE16(peer RTPC channel) + 00 00 + RTP. For this profile 180 bytes total. Do not copy captured IDs, RTP seeds, or use length alone for demux. Require generation-scoped peer RTPC OPEN/response and short request binding, explicit mic permission and valid current transport; no TX on ambiguous binding. Peer STOP may carry zero channel in historical teardown (observed August and September); do not generalize current receive-only nonzero-channel rejection to all official STOP forms, or interpret it as call RELEASE.

This supersedes §8.5's unknown wrapper byte/channel mapping for the observed profile: TX_WIRE_FORMAT=CAPTURE_VALIDATED, PEER_CHANNEL_BINDING=CAPTURE_CORRELATED, P2P_DATAGRAM_EGRESS=CAPTURE_VALIDATED. Exact proprietary viper_channel_send internal call chain remains NOT_PROVEN; it is not required to reproduce the observed datagram using the existing native ICE datagram API, but the new helper path must be implemented and qualified offline and physically accepted separately. No production code, runtime tests or live TX performed. AUDIO_TRANSPORT_WIRE_RESEARCH_READY for the observed profile; implementation and physical acceptance remain NOT_RUN. Other uploaded captures were screened for wrapped RTP, not exhaustively decoded. No raw payloads or device identifiers published.

### 8.7 P139D — Answer и Hangup входящего вызова (2026-12-20)

Источник — переданная владельцем реконструкция PseudoTCP/CTP официального клиента, SHA-256 `bf6d9eb8ea4cf274832e44c96046224798c3e5a919a1d1c9f121b9f1085fd66a`. Владелец подтвердил нажатия зелёной и красной трубок. Исходный захват здесь повторно не анализировался.

**OBSERVED**

- После последнего входящего INVITE клиент открыл локальный RTPC для RX и отправил MEDIAREQ10 OPEN для этого канала. Позже клиент отправил MEDIAREQ26 OPEN для отдельного видеоканала.
- Клиент отправил VOICE_STATUS (BE opcode `0x0070`, длина 14, десять байтов логического источника текущего CTP и `01 00`) и получил ACK. Следом отправил CONNECT (`0x000c`, DATA, длина 2) и получил scoped ACK.
- После этого peer прислал RTPC OPEN с transport=1 и MEDIAREQ10 OPEN на один и тот же peer-канал. Зафиксирован ответ клиента со status=0. Затем зарегистрированы 897 пакетов PT8 TX по peer-каналу и 1064 пакета PT8 RX по локальному каналу. В двух других входящих вызовах без CONNECT PT8 не наблюдался.
- Клиент закрыл локальные RX-аудио и видео RTPC с успешными ответами и отправил RELEASE (DATA, reason=0). Получил scoped empty ACK и отдельный FIN. После этого peer прислал CLOSE своего канала и получил ответ клиента. Клиент отправил audio STOP `0x98` и video STOP `0x94` как DATA, затем VOICE_STATUS с `00 00` как DATA+FIN. Все три последние CTP записи получили подтверждение.

**INFERRED — сопоставление с реализацией**

- §8.5 — исторический аудит. §8.6 подтверждает аудиообёртку и направленность привязки для исследованных preview-профилей. Новое наблюдение расширяет доказательства направленности на один отвеченный incoming context и связывает появление PT8 с отдельной фазой Answer. Локальный RX OPEN и запуск видео возможны до CONNECT. VOICE_STATUS с флагами 1/0 наблюдался при ответе и завершении. Значение этих флагов при mute и условия, при которых обязателен VOICE_STATUS, неизвестны.
- Для §6 подтверждение CONNECT должно соответствовать отправленной через P12 операции текущего native вызова. Существующая проверка P136 RELEASE показывает, как сопоставлять пару логических ролей, обратное CTP-соединение, receive cursor и ожидаемый ACK после полного flush. Для Answer нужен также связанный post-CONNECT media exchange. Совпадающие peer short OPEN текущего CTP и RTPC OPEN текущего транспорта дают привязку, когда локальный status=0 действительно отправлен. Сам status=0 является локальным ответом, поэтому не заменяет scoped подтверждение CONNECT или peer OPEN. Media binding доказывает готовность пути. Фактическое локальное воспроизведение устанавливается отдельно по данным аудио.
- На базе P139B/C `p134_receive_call` разбирает входящий CONNECT и короткий media request, а `p139_audio_control` принимает peer RTPC OPEN для preview. В базе отсутствуют исходящая операция Answer и attached TX binding. `p136_exit_drive` уже отправляет RELEASE reason=0 и `p136_exit_receive_ack` проверяет scoped ACK. Подтверждение call terminal и STOP/CLOSE для reservation остаются самостоятельными доказательствами.
- Наблюдавшийся порядок teardown относится к одному вызову. Реконструкция не устанавливает обязательность отдельного FIN, порядок относительно STOP/CLOSE или поведение при потере/пересечении сообщений. Номера каналов, CTP sequence и интервалы из записи не являются константами реализации.

**Реализация P139D**

- Источник команды Answer — явное действие авторизованного attached viewer текущего события. Native принимает VOICE_STATUS ACK и CONNECT ACK после полного flush соответствующей записи. Проверяются та же native generation, внешний CTPP канал, обратная CTP-пара, логические роли, RX cursor и ожидаемый TX ACK. На время Answer ACK окна обычный empty-DATA refresh отложен, поскольку он мог бы получить такой же ACK. CONNECT ACK публикует `answering`; переход в `in_call` требует matching short OPEN и RTPC OPEN, полученных после CONNECT ACK, и полного flush локального ответа RTPC.
- Hangup, scoped explicit app_exit и cap отвеченного вызова используют существующую one-shot операцию RELEASE reason=0. Scoped RELEASE или подтверждение отправленного RELEASE устанавливают call terminal. Локальные media close, подтверждение video STOP и закрытие принятого peer RTPC проверяются независимо при освобождении reservation. Для teardown используется действующий P136 профиль. Обязательность дополнительного VOICE_STATUS с `00 00` или отдельного FIN по одному наблюдению не установлена.
- При неизвестном результате Answer TX закрыт и попытка не повторяется. Политика unattended применяется к вызову без начатого явного Answer. При неопределённом исходе автоматически завершать его как неотвеченный нельзя. Готовность binding не устанавливает слышимость, акустическое эхо или фактическую задержку.

### 8.8 P139F–K — физический Test B входящего вызова, 21–22 декабря 2026

**Итог P139K — FAIL только по `before_answer_rx_missing`.** До ответа клиент не получил звук. После ответа одновременно шли входящее аудио, видео и передача тестового тона. Владелец услышал тон на панели. Подтверждены остановка передачи, завершение вызова и последующий самостоятельный просмотр. Критерий раннего RX сохранён.

**Условия и источники.** Все даты и часы в §8.8 указаны по Москве (UTC+3). Установленная интеграция HA по readback — `1.8.1b3`, оба исполняемых файла native проверены по контрольным суммам из [инструкции Test B](p139/TEST_B.md). Диагностический клиент работает внутри HA через Supervisor UDS, CT122 служит для запуска и доставки отчёта. Основание — переданные владельцем `TEST_B_REPORT`, его наблюдение у панели, отчёты Hermes по состоянию HA и разбору сохранённых журналов. Для этих звонков нет нового сетевого захвата. Версии диагностического кода — [P139I #414](https://github.com/alexsudakov/comelit/pull/414), [P139J #415](https://github.com/alexsudakov/comelit/pull/415) и [P139K #416](https://github.com/alexsudakov/comelit/pull/416). Изменения раннера не требовали обновления HA.

#### OBSERVED — два звонка P139J и отдельный ручной Answer

- 21 декабря в 22:39:50 и 22:42:13 на двух разных вызовах открылись видео и attached viewer. После `listen` подписка была активна, native сообщил `native_rx=ready reason=bound`. За примерно три секунды прослушивания до ответа в каждом случае зарегистрировано 0 пакетов native RX, 0 кадров IPC и 0 кадров клиента. Готовность канала и фактическое поступление аудио проверяются отдельно.
- Оба автоматических прогона остановились с `HOLD rx_evidence_missing` до Answer. Клиент не передал ни одного кадра тона и не вызвал Hangup. После закрытия первого viewer вызов продолжал звонить до ручного завершения. У второго вызова позднее появился другой viewer Mini App. Его действия нельзя приписывать тестовому клиенту.
- В ручной сессии второго вызова 22:42:51.828 отмечены `in_call` и `native_tx=bound revision=1`. В 22:42:52.123 зарегистрирован первый пакет RX, через 295 мс после этой отметки. К завершению счётчики native RX и IPC достигли 37, WebSocket RX и native TX остались нулевыми. Эти 295 мс относятся к журналу конкретного звонка. Они не измеряют акустическую задержку. Binding может существовать при нулевом RX и до начала TX.
- Для обоих вызовов Hermes подтвердил ветку локального выхода с `P136_ATTACHED_EXIT_SENT/ACK`, `P128_CALL_RELEASED`, подтверждениями STOP/CLOSE и `P128_ATTACHED_TERMINAL`. Отдельного `R37_REMOTE_RELEASE_OBSERVED` в окне не найдено. Последующий readback показал idle, свободную reservation, готовый listener и отсутствие оставшихся диагностических процессов.

#### LIVE_POSITIVE / LIVE_NEGATIVE — полный сценарий P139K

[Клиент](https://github.com/alexsudakov/comelit/blob/d18a7a0f6f2571d7537ba5d962c61c91f5e98d18/ops/comelit_test_b_client.py) был готов 21 декабря в 23:46:46.721. Звонок зарегистрирован 22 декабря в 00:12:35.555. Ожидание заняло около 25 мин 49 с из разрешённых 24 ч. Каждая операция `attached_open`, `answer`, `hangup`, `preview_open` выполнена один раз.

| Время 22 декабря | Фаза | Что установлено |
|---|---|---|
| 00:12:35.760–39.370 | Открытие | Attached viewer, источник открыт в 00:12:36.345. За первое окно декодировано 74 видеокадра с изменением изображения. Это итог окна, а не время первого кадра. |
| 00:12:39.370–42.374 | До Answer | Ещё 75 изменившихся кадров. За 3 с при `rx=ready`, `subscribed=true` счётчики native и клиентского RX равны 0, `first_ws_rx=false`. Клиентский и native TX равны 0. |
| 00:12:42.395–42.666 | Answer | Запрос принят. Примерно через 271 мс подтверждены состояние `in_call` и binding ревизии 1. Принятие команды и появление привязки — разные события. |
| 00:12:42.666–45.667 | После Answer | За 3 с клиент получил 136 аудиокадров и декодировал 75 изменившихся видеокадров. В снимке журнала `first_ws_rx=true`, `native_rx_packets=1`. Последнее опубликованное значение не является итоговым числом полученных кадров. |
| 00:12:45.667–47.776 | Одновременный RX/TX | За измеренное окно 2,086 с клиент отправил 100 PCM-кадров с целевым шагом 20 мс, одновременно принял 91 аудиокадр и декодировал 53 видеокадра. Владелец подтвердил слышимость сигнала на панели. |
| 00:12:47.776–53.819 | Mute и освобождение микрофона | После mute и release подтверждены `mic=off`, `native_tx_stopped=true` и стабильный счётчик native TX 100 при повторной проверке. Интервал включает контрольное ожидание. |
| 00:12:54.085–56.517 | Hangup и terminal | `hangup_result.released=true`, затем idle, reservation отсутствует. Listener остался ready с прежними `last_ready` и `reconnect_count=26`. Для этого scope итоговые `ipc_rx_frames=530` и `ws_rx_frames=530`. |
| 00:12:56.540–00:13:08.929 | Независимый preview | После ожидания серверной очистки получен admission без аудиопривязки вызова. Изображение менялось на всех 85 декодированных кадрах, сервер сообщил 91 единицу. После закрытия состояние idle, reservation отсутствует. |

**Граница доказательства.** Равенство 530/530 относится к двум счётчикам за сессию. Значения 136 и 91 относятся к отдельным окнам. Совпадение 100 клиентских кадров и 100 native TX вместе со слышимостью подтверждает передачу на панель. По этим данным нельзя установить доставку каждого RTP-пакета, отсутствие потерь в сети, разборчивость речи, эхо или воспроизведение входящего звука в браузере. Тон синтезировал тестовый клиент. Микрофон телефона, HA Card и Telegram Mini App требуют отдельной проверки. В отчёте Hangup зафиксирован результат штатного API и последующая проверка состояния. Новая последовательность wire ACK, FIN или STOP из него не выводится.

#### PROVEN_OFFLINE — почему диагностика прерывалась

- P139I остановился ещё до звонка с `observer_transport_lost`. В журнале Recorder обнаружена строка 91 388 байт при лимите `readline` 65 536 байт. SSH завершился до ротации listener. [Адаптер P139K](https://github.com/alexsudakov/comelit/blob/d18a7a0f6f2571d7537ba5d962c61c91f5e98d18/ops/comelit_live_test_b.py) сохраняет обработку P139J блоками по 16 КиБ, ограничивает префикс 64 КиБ, отбрасывает хвост посторонней строки до LF и останавливается при риске потери строки с меткой Comelit. Потеря журнала и ошибка периодического WS ping/pong различаются.
- В P139J завершающий ANSI SGR мешал строгому сравнению `native_ipc=available`. P139K снимает SGR на границах сообщения. На исходных цветных выборках обоих звонков (84 и 85 строк) Hermes получил `native_ipc=true`, нулевые RX/TX, `first_ws_rx=false` и исходный `binding=null` до Answer. Обе выборки дали `before_answer_rx_missing` без прежнего HOLD. При отсутствии инициализации scope по-прежнему нельзя подставлять нули. Конец сохранённой выборки ожидаем.
- Для ручной сессии использованы исходная инициализация того же scope и отдельный интервал второго viewer. Два закрытия в одном разборе дают `duplicate_audio_viewer_close`. При нескольких `session_open` единую временную шкалу открытия строить нельзя. Для аудиомаркеров следует проверять источник и границы времени отдельно, поскольку заголовок парсера допускает цитату из другого логгера. Локальные scope, ревизия binding и generation не служат идентификаторами вызова на проводе.

#### CAPTURE_VALIDATED — интервалы в отвеченном вызове официального клиента (§8.7)

Повторная проверка PCAP с SHA-256 из §8.7 от 20 декабря. За ноль принята отправка клиентом CONNECT последнего отвеченного вызова. Времена взяты из захвата на телефоне. Для проверки интервалов использованы полные ViP-записи в сегментах PseudoTCP и прямые UDP-датаграммы с обёрткой ViP и RTP PT8. Направление сверено по каналам из коротких MEDIAREQ10 OPEN.

| Относительно CONNECT | Событие |
|---:|---|
| −36,915 с | Последний клиентский MEDIAREQ10 OPEN перед ответом. На указанном локальном канале до CONNECT не найдено входящих PT8. |
| −191 мс | Клиентский MEDIAREQ26 OPEN для видео. |
| −67 мс | VOICE_STATUS от клиента. |
| 0 мс | CONNECT от клиента. |
| +89 мс | Встречный пустой CTP ACK после CONNECT. |
| +199 мс | MEDIAREQ10 OPEN от peer для обратного направления. |
| +220 мс | Первый исходящий PT8. Все 897 исходящих пакетов совпали по каналу из peer OPEN. |
| +608 мс | Первый входящий PT8. Все 1064 входящих пакета совпали по каналу из клиентского OPEN. |

В этом захвате запрос аудиоканала задолго до ответа не сопровождался ранним PT8. Исходящий PT8 начался раньше входящего. Это наблюдение не задаёт тайм-аут, обязательный порядок или условие запуска передачи. Интервал от CONNECT нельзя напрямую сравнивать с интервалом от `in_call` в HA. Без синхронного захвата трафика HA нельзя исключить отбрасывание пакетов до счётчика native RX. В частности, [native-приёмник](https://github.com/alexsudakov/comelit/blob/d18a7a0f6f2571d7537ba5d962c61c91f5e98d18/safety-poc/research/media/v1/entrance_p128_preview.c) проверяет профиль кадра, стадию `AUDIO_RX`, канал, текущую медиасессию, темп, SSRC и последовательность.

#### INFERRED / NOT_PROVEN — зависит ли раннее аудио от Answer

Три физических окна с подпиской до Answer дали нулевой RX. В двух отвеченных вызовах RX наблюдался после Answer. Это согласуется с §8.7, где в двух других вызовах официального клиента без CONNECT не наблюдался PT8. Рабочая гипотеза — для исследованного профиля входящее аудио появляется после перехода к разговору. Остаются возможны другой канал до CONNECT или фильтрация на приёме. Для различения причин нужно сопоставить направление и канал RTP с RX OPEN, CONNECT/ACK и peer OPEN в исходных захватах. Универсальное правило для всех панелей, обязательность раннего звука и смена критерия Test B из этих наблюдений не следуют. [Issue #399](https://github.com/alexsudakov/comelit/issues/399) остаётся открытой.

## 9. Media refresh, lifetime и cutoff

### 9.1 Старый self-activation P116 R26/R65

Observed upstream video stop ~34.9–35 s, хотя HA absolute ceiling 600 s. R26 lease hypothesis plausible; R27 first research runner did not execute candidate helper (env override ignored), no repeat sent; R30H-D reached media but repeat generation failed before send; R30H-E corrected buffer population/validation order. R65 controlled runs established one same-session repeat 0x001A → structural ACK → beyond historical cutoff; subsequent periodic refresh 25 s maintained RTP progress 115 s in unchanged session. 25 s local qualified cadence, not device universal lease constant. Internal firmware timer ROOT_CAUSE=NOT_PROVEN. R65 production build promoted 600 s owner cap with bounded refresh count and no retry on absent ACK.

Sources: [R26](../safety-poc/research/media/v1/P116_R26_D1_MEDIA_LEASE_REFRESH_ANALYSIS.md), [R27](../safety-poc/research/media/v1/P116_R27_D1_REPEAT_001A_LIVE_PROOF.md), [R30H-D](../safety-poc/research/media/v1/P116_R30H_D_REPEAT_001A_LIVE_PROOF_RESULT.md), [R30H-E](../safety-poc/research/media/v1/P116_R30H_E_REPEAT_BODY_OFFLINE_CORRECTIVE_RESULT.md), [R65 live result](../safety-poc/research/media/v1/P116_R65_LONG_MEDIA_CUTOFF_CORRECTIVE_RESULT.md), [R65 build](../safety-poc/research/media/v1/P116_R65_PRODUCTION_MEDIA_REFRESH_BUILD_CONTRACT.md).

### 9.2 Текущий P128 call-bound refresh

R67 attached cadence constant 15 s в [transform](../safety-poc/research/media/v1/entrance_p116_r67_attached_media_refresh_transform.py), P128 preview uses same constant and refresh via call-bound media OPEN, independent expected ACK and deadline. `preview_drive` при `refresh_pending` timeout печатает ABSENT и запрашивает stop. Один outstanding refresh; ACK scoped to current call/seq/stage, no implicit retry; non-ACK must not consume expected ACK. 15 s не надо путать со старым R65 25 s profile. Длительность ~20–21 s в текущих опытах согласуется с 15 s refresh и bounded timeout, но одна временная корреляция не доказывает причинность. P130/последние reported b31 observations см. §12; точный LIVE §18: refresh ACK получен через 27 ms, RTP прекращается через 1.127 s после повторного OPEN. В этом опыте отсутствующий refresh ACK не объясняет cutoff.

### 9.3 CTP transaction maintenance (official captures, 2026-12-08)

CAPTURE_VALIDATED: 13 empty DATA (flags=0x40, length=0) in 7 call contexts, all 13 paired with opposite-direction empty ACK of the same scoped pair/roles, ACK equal to DATA sequence. Six successive intervals 19.34–20.31 s; five video contexts first empty DATA 19.35–19.57 s after last video OPEN. Includes non-video calls. Both client and peer originate these frames. Distinguish from STUN/ICE, PseudoTCP ACK, registration ECHO, and MEDIAREQ refresh. In the two ~59 s outgoing preview traces there is no periodic repeated video OPEN; early retransmission is not a periodic refresh. Probable keepalive, not proof of device timeout or exclusive/mandatory method. Current b31 preview sends repeated OPEN at 15 s and has no dedicated receive path for empty DATA. LIVE §18 confirms zero empty DATA and one repeat OPEN with matching ACK, plus a missed earlier peer MEDIAREQ10. Prioritize correction of scoped RX/ACK before maintenance comparison; a controlled live A/B is required for causality. Do not copy captured IDs, timestamps or sequence seeds into production.

### 9.4 Время и leases

Текущий source [media_session.py](../custom_components/comelit/media_session.py), [camera.py](../custom_components/comelit/camera.py), [const.py](../custom_components/comelit/const.py): absolute hard limit 600 s, camera startup provider bound 65 s, attached join 2 s local wait, 60 s Entrance warm park, snapshot target ~1 s, recording target 20 s. Старый P77 research limit 180 s — superseded; не использовать как текущее production значение. Absolute limit не продлевается новой lease, snapshot, recording, refresh или новым viewer. Отдельно backend call timeout 120 s; он не доказывает remote release. Длительность записи не является временем звонка.

On-demand only. Entity-picture/thumbnail polling, preload и startup не должны создавать upstream media. Normal HA camera explicit live/record request получает lease; при реальном Ring присоединяется к attached owner. Last lease/remote/native boundary/hard-limit инициирует соответствующую bounded очистку; viewer close не равен завершению вызова. Media manager serializes start/stop and ownership. Ring recording may be completed/truncated/failed; event_id связывает артефакты, не создаёт call identity. [ring_media.py](../custom_components/comelit/ring_media.py), [attached_media.py](../custom_components/comelit/attached_media.py), [camera lifecycle](camera-owned-media-lifecycle.md).

## 10. Ring while preview: подтверждённый preemption, не бесшовная непрерывность

[#319](https://github.com/alexsudakov/comelit/issues/319) — основной открытый P0. В ранних HA tests video stops, Ring не всегда emitted; TEST B / #295 не различил actual CALL_INIT observation и refresh timeout. Не приписывать единую root cause всем инцидентам.

Архив и три разных capture scenario 2026-11-04:

| Capture | Реально доказано |
|---|---|
| initialization bf75508f… | two authorized P2P sessions, registration; no Ring |
| sequential a77103a1… | preview уже остановлен примерно за 12.7 s до INVITE; не физическое overlap |
| overlap c6cc6cf4… | moving preview, last RTP, peer preview RELEASE, new INVITE ~130 ms later, old media STOP after new INVITE on same upstream; no video RTP across wire-visible INVITE |

[Archive reconstruction](research/issue-319-archive-evidence-review-2026-11-03.md), [init](research/issue-319-official-app-init-pcap-2026-11-04.md), [sequential](research/issue-319-original-app-video-then-ring-pcap-2026-11-04.md), [overlap](research/issue-319-official-app-ring-interrupt-active-preview-2026-11-04.md).

В overlap capture последний RTP примерно за 181 ms до peer RELEASE и 311 ms до нового INVITE. Владелец отдельно наблюдал прерывание видео в официальном приложении. Гипотеза uninterrupted video through Ring отвергнута для этого сценария. Не доказано точное physical button timestamp или внутренняя причина panel. Peer preview RELEASE не является release нового incoming call; старый media STOP может законно идти после нового INVITE. Поэтому **не ждать полного старого STOP, чтобы принять и распознать новый Ring**, но не выдавать второму media owner право OPEN до доказанного old release/close. Это разные lifecycle domains.

P128 сохраняет отдельно старый preview state и R54 incoming-call transaction; scoped attribution, one writer, reservation. CTP pair reuse/ambiguity fails closed; old media cleanup не завершает новый вызов. Квалификация P128 offline (P128 #366) не заменила physical Test B/C. Из [#359](https://github.com/alexsudakov/comelit/issues/359) известно прежнее false-success teardown → early next open → unavailable; [#360](https://github.com/alexsudakov/comelit/issues/360) — потеря WebCodecs summary/cancellation during handoff, не самостоятельное доказательство protocol failure. Исправление диагностического пробела и протокольного owner gate — разные результаты.

## 11. Teardown, reservation и восстановление

### 11.1 Необходимое доказательство

P77 official captures FIN-first signature PROVEN_OFFLINE для соответствующего старого path; FIN/local close не доказывает panel media resource release. R29A static: stop_videorx emits call-bound MEDIAREQ26 STOP плюс local disposal; channel close может быть conditional в native official implementation. Не считать media-only stop равным CTP call RELEASE или закрытию persistent CTPP.

Для текущего P128 ordinary preview: stop disarms forwarding and revokes readiness; local RELEASE with exact transaction; matching scoped RELEASE ACK or properly attributed peer RELEASE (ack pending must be flushed); then media STOP if sent; matching RTPC CLOSE response if allocated; terminal only after reservation release. P129 b28 selected a conservative RELEASE-ACK-before-next-CTP-write gate to avoid cumulative ACK ambiguity; this is current implementation, not a normative ordering of all channel operations. Re-read 2026-12-08: in 9/9 client-terminated video contexts video RTPC CLOSE request precedes RELEASE (8 share a PseudoTCP packet, byte order CLOSE first); 1/1 peer-terminated context follows peer RELEASE. Channel CLOSE is outside the CTP sequence space. In 10/10 investigated video contexts, the first RELEASE has a structurally matching empty ACK before the first client short STOP (len10/action 0x98), then final long STOP (len26/action 0x94, flags 0x60); final STOP flag 0x60 in 10/10 video contexts. Current r35_build_call_bound_packet uses DATA 0x40 for STOP; preview_drive orders CLOSE later. This does not authorize changing terminal proof: exact scoped remote call/RTPC evidence remains required, independent of send order. Do not pipeline unrelated CTP writes across an outstanding exact acknowledgement unless a proven scoped cumulative-ACK model safely accounts for it. Для attached owner свои generation/channel/release/close guards; local R58 disposal marker не снимает durable reservation. [P129 teardown](codex-completion/P129_TEARDOWN.md), [native preview](../safety-poc/research/media/v1/entrance_p128_preview.c), [native transform](../safety-poc/research/media/v1/entrance_p128_unified_transport_transform.py).

### 11.2 Reservation — собственность, не UI-флаг

P128 reservation file создаётся O_CREAT|O_EXCL, mode 0600, fsync file и directory. Текущий listener, создавший reservation, снимает её на terminal proof; I/O failures fail closed. `NativeMediaReservation(process,generation)` связывает Python readiness/opened/finished/released. `async_stop_preview` ждёт 16 s scoped terminal, `released=False` приводит к `media_teardown_not_confirmed`; UI/manager error и новый upstream admission blocked. Локальный STOP, закрытый viewer, EOF, отсутствие PID, exit0, reconnect READY и таймер не доказывают remote release. Не удалять marker автоматически по отсутствию процесса или UI недоступности; неизвестный remote ownership — допустимый явный операторский blocker. [runtime.py](../custom_components/comelit/runtime.py), [media_transport.py](../custom_components/comelit/media_transport.py).

LIVE §18: operator removed the empty reservation once, camera remained unavailable; ordinary reload then logged media_teardown_not_confirmed. Source __init__.py attempts other shutdowns including supervisor stop despite media error, then returns False; possible partial unload, not a confirmed post-failure process readback. Core restart gave new helper and absent reservation before the subsequent observed preview. No proof of prior remote release and no authorization to automate this recovery. Restore normal local lifecycle without weakening upstream admission; independent listener continuity and safe resource ownership must remain distinguishable.

Supervisor reconnect — отдельная lifecycle policy, initial backoff 5 s/max 300 s, bounded post-release listener recovery в старом пути только на allowlisted transient cause после подтверждённого owner release. Код `async_confirm_media_owner_released` проверяет phase/transport/leases/teardown/pause/runtime state. Не превращать reconnect policy в новый media retry, не восстанавливать second owner при неопределённости. [supervisor.py](../custom_components/comelit/supervisor.py), [R59](../safety-poc/research/media/v1/P116_R59_POST_CALL_PSEUDOTCP_LIFECYCLE_FORENSIC.md), [R60](../safety-poc/research/media/v1/P116_R60_POST_CALL_FAST_RECOVERY.md).

## 12. Последние экспериментальные результаты P128–P130

| Version / evidence | Фактический результат | Не доказано |
|---|---|---|
| b26 / P128 Test A, 2026-12-06 | first RTP, 518 packets/265 units/5 keyframes/0 errors, moving video, client close; native exit6 PSEUDOTCP_NOTIFY_PACKET, owner unreleased, reservation retained, reconnect later READY | точный отвергнутый UDP packet, libnice branch, causal effect RELEASE; B/C NOT_RUN |
| b27 / P129 | corrected RELEASE DATA 0x000e len3 reason0; late RTP demux; moving video up to 700 packets; same listener survived READY, terminal release_sent=true/released=false/close_confirmed=true | почему RELEASE ACK отсутствует/отвергнут |
| b28 / P129 | capture-derived ACK-before-next-write ordering; moving video up to 750 packets; RELEASE sent, no accepted response, UNCERTAIN; STOP/CLOSE held behind gate, second open skipped | причина missing ACK |
| b29 / P129 diagnostic | flags for malformed envelope / other transaction / unexpected ACK / other response; subsequent bounded control-only capture saw 0x000c; old code consumed without CTP ACK | causal sufficiency of 0x000c correction |
| b30 / P129 ACK follow-up (#373) | three official captures + b29 capture establish 0x000c scoped empty ACK; code supports retransmission and rejects foreign/stale; moving b30 preview, RELEASE timeout ~6.1 s, four flags false, reservation retained | actual b30 failing wire capture not located; correction insufficient as full teardown fix |
| b31 / P130 (#374) | Adds seen/rejected/queued/flushed ACK counters scoped to process/generation; no weakening of release proof. Reported later physical b31 view worked but close unconfirmed (~6.05 s), 1 ACK accepted by local transport, 1 of 2 control frames rejected; no peer receipt proof | physical end-to-end pass, exact missing response and sequence divergence, reliable repeated opens |
| 2026-12-08, later reports in project dialogue | A short ~9.9 s preview reportedly ended normally (~0.16 s to inactive); another ~21.3 s view reportedly ended RELEASE unconfirmed (~6.04 s). After operator recovery/restart, user reported video interruption around 20 s; assistant report described ~16 s cutoff near 15 s refresh and retained reservation. b32 described as locally built, not installed at that checkpoint. | no independently re-read raw logs/PCAP in this consolidation; timings are separate observations, not one exact experiment; no b32 qualification/deployment claim |

Primary repository evidence: [P128 current-state & RCA](codex-completion/CURRENT_STATE.md), [P129 teardown](codex-completion/P129_TEARDOWN.md), [P129 ACK follow-up](codex-completion/P129_ACK_FOLLOWUP.md), [P130 release diagnostics](codex-completion/P130_RELEASE_DIAGNOSTICS.md), [PR #374](https://github.com/alexsudakov/comelit/pull/374), [P130 BUILD_INFO](../safety-poc/research/media/v1/P130_BUILD_INFO.txt). The latest rows from dialogue are OBSERVED_REPORTED / PARTIAL and not a substitute for raw evidence or readback. The repository document P130 says HA then ran b30; that is its historical report date, not contradiction of later b31 reports. Main manifest b31 does not prove installation. The later exact field readback in §18 does establish b31 and the matching helper for the specific 14:42 UTC experiment; it supersedes uncertainty about that installation, not the historical b30 observation.

P130 code increments `control_ack_seen/rejected/queued/flushed`. `preview_receive` b31 handles exact 0x000c in ACTIVE or RELEASE, matching roles/pair/sequence/ack; duplicate pending same ACK not queued twice. This is separate from preview refresh ACK and RELEASE ACK, and local transport acceptance not peer receipt. Earlier control frames before ACTIVE and short media-channel control are relevant to the defect. §18 directly establishes an unacknowledged inbound MEDIAREQ10 and confirms the absent b31 RX handler; any actual b32 changes lie outside the pinned GitHub base. Do not mark the exact current failure cause PROVEN without a qualified candidate and attributable field evidence.

Important: historical R25/R65 ~35–36 s cessation does not establish an upper bound on remote ownership. P130 report proposes 36 s minimum waiting interval for manual investigation only; no automatic recovery justified. The previously suspected 15 s refresh + missing ACK timeout explanation does not match the §18 run: refresh received a structural ACK, then video stopped. The missing MEDIAREQ10 ACK is the first concrete persistent transaction discrepancy in that run. Prioritize that defect, not another uncontrolled retry or deletion of reservation.

## 13. HA / Telegram application contract

- HA owns P2P, call state, Ring, Door/Gate, on-demand media, auth and allowlist. Shared frontend card in HA and Mini App, no duplicate intercom UI or separate application server.
- Mini App validates Telegram initData via Ed25519 public key, configured bot ID/user allowlist, server-side authorization, no HA long-lived token to browser. [auth.py](../custom_components/comelit/miniapp/auth.py), [controller](../custom_components/comelit/miniapp/controller.py), [architecture](miniapp-architecture.md).
- Ordinary HA cameras only explicit allowlist/label, no raw source URLs or creds. Entrance preview explicitly requested, thumbnail never activates. New authoritative Ring may focus intercom once; subsequent unrelated state updates must not forcibly pull user back.
- `comelit_ring`, `comelit_snapshot_updated`, `comelit_recording_complete`, `comelit_door_operation`, `comelit_ring_interaction` are distinct events. Snapshot/recording use same event_id, outcome and timestamps; interaction open_requested/ignored/timeout is not physical result. Home Assistant automation owns Telegram notification/interaction; no duplication of physical actions.
- 20 s recording target, 1 s snapshot refresh target; viewer lifetime and recording lifetime do not terminate call. Remote release is scoped; error/timeout reported without pretending successful remote close.
- Historical synthetic MVP1 canary 2026-09-18 proved one synthetic trigger → one HA event/media session → snapshot/20 s recording/teardown; this was a live media path with synthetic trigger, not physical Ring evidence. Earlier physical canary report BLOCKED_HA_RESTART_REQUIRED before live. [synthetic result](mvp1-synthetic-ring-canary-result.md), [blocked canary](mvp1-entrance-canary-result.md), [Telegram contract](mvp-ring-telegram-v1-contract.md), [offline build](mvp-ring-telegram-v1-offline-build-result.md), [current automation](ring-telegram-ha-automation-current.md).

## 14. Evidence index and code review map

The following is a navigation map for further exact audits; `source read` is not a new test verdict. Historical results remain pinned in their own reports. All relative links refer to the document's repository revision; base SHA at top allows immutable lookup.

| Domain | Source / executable | Tests or evidence |
|---|---|---|
| Bootstrap/OAuth/SDP | [cloud](../custom_components/comelit/cloud.py), [oauth](../custom_components/comelit/oauth.py), [sdp](../custom_components/comelit/sdp.py), [native base](../safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c) | P12, official init capture; safety-poc tests |
| ViP framing/CONTROL | [P76 transform](../safety-poc/research/media/v1/entrance_rtpc_control_media_runtime_transform.py), base C, P68–76 reports | Python/C differential parity; synthetic frame controls/allocator collision tests |
| Media codec | [P77 extractor](../safety-poc/research/media/v1/entrance_p77_offset8_h264_extraction_contract.py), [h264 shim](../custom_components/comelit/h264_recovery.py) | P77 capture decode; R25 live; [P77 tests](../safety-poc/tests/test_p77_entrance_offset8_h264_extraction_contract.py) |
| Inbound CTP/Call | [R35](../safety-poc/research/media/v1/entrance_p116_r35_attached_media_native_transform.py), [R54](../safety-poc/research/media/v1/entrance_p116_r54_call_adoption_listener_transform.py), [Ring](../custom_components/comelit/ring_event.py), [call state](../custom_components/comelit/call_state.py) | R29 negative, R42 capture, R44–46 harness, R57 live; #319 |
| Refresh | [R27](../safety-poc/research/media/v1/entrance_p116_r27_repeat_001a_transform.py), [R65](../safety-poc/research/media/v1/entrance_p116_r65_production_media_refresh_transform.py), [R67](../safety-poc/research/media/v1/entrance_p116_r67_attached_media_refresh_transform.py) | R27 negative/insufficient, R65 115 s positive, P128 current harness |
| Door/Gate | [button](../custom_components/comelit/button.py), [door outcome](../custom_components/comelit/door_outcome.py), [R63 transform](../safety-poc/research/media/v1/entrance_p116_r63_gate_peer_tap_actuation_transform.py), [R66 transform](../safety-poc/research/media/v1/entrance_p116_r66_call_time_door_transform.py) | P13/G1B, R63, Gate observation, P122/P123, active-call guards |
| Unified owner | [P128 preview](../safety-poc/research/media/v1/entrance_p128_preview.c), [transform](../safety-poc/research/media/v1/entrance_p128_unified_transport_transform.py), [runtime](../custom_components/comelit/runtime.py), [transport](../custom_components/comelit/media_transport.py) | [compiled native harness](../safety-poc/tests/native/p128_unified_transport_harness.c), P128–130 reports |
| HA lifecycle | [manager](../custom_components/comelit/media_session.py), [supervisor](../custom_components/comelit/supervisor.py), [camera](../custom_components/comelit/camera.py), [ring media](../custom_components/comelit/ring_media.py), [attached](../custom_components/comelit/attached_media.py) | [tests/miniapp](../tests/miniapp/), #359/#360, release notes, MVP results |
| UI/consumer | [webcodecs](../custom_components/comelit/miniapp/webcodecs.py), [frontend](../custom_components/comelit/frontend/), [auth](../custom_components/comelit/miniapp/auth.py) | #277/#279, WebCodecs/browser/lease/cancellation tests |
| Ring evidence | [ring ledger](../custom_components/comelit/ring_episode.py), [ring shadow](../custom_components/comelit/ring_shadow.py), [P128 native](../safety-poc/research/media/v1/entrance_p128_preview.c) | #319, #355, [offline matrix](../safety-poc/research/media/v1/ISSUE_319_RELEASE_CALL_INIT_OFFLINE_PROOF_MATRIX.md) |

Complete historic report directories: [safety-poc/docs](../safety-poc/docs/), [research/media/v1](../safety-poc/research/media/v1/), [research/ring](../safety-poc/research/ring/), [research/door](../safety-poc/research/door/), [release notes](releases/), [codex completion evidence index](codex-completion/EVIDENCE_INDEX.md). These directories include research preparations, rejected hypotheses and unexecuted live plans; directory membership is not proof.

### 14.1 Frozen evidence register

| Evidence | SHA256 / identity | Status |
|---|---|---|
| self_activation.pcap | f15bb1922f55237bfaeb570bd288f7023e0196c05e878dfdaa76ad165bbc044a | P70/P77/R52 capture and decode |
| p2p_rtsp.pcap | 62888c21a795d3a2716423a196d9b68e80f73843f5202fcd23837312298f8ec3 | P70/R52 contrast; not equivalent to Entrance media |
| p78-media.pcap | 345554982807e04bddaae11c12ee142684539cebae11b081cdc1c24826e63586 | R52 helper trace, 33 packets |
| official R14 | 3e2241709ea518b277814a66c8166f52d24aae712646e9ce316e75b46363d62f | outgoing-call profile |
| R38/R39 | 8ed7e9bc… / 5d3733e2… | readiness contrast, R39 physical Ring outside capture |
| R42 raw re-read (19 Sep 23:34) | 107e39f517aefe3023b9c2af1047657879715ac77d7d744a1619d1155b1213cd | CAPTURE_VALIDATED signaling/RTP (2026-12-08); prior decode not repeated |
| R63 Gate | 5645b4b0607f746b057ce6b6603f8d6165f20167894927aca5a7c8b4b744e636 | peer/config proven; actuation bytes absent |
| official init | bf75508f7e0ef4cb0eadf5c888a624d4cb206219735f290d52a8c80117b3f8c7 | initialization, no Ring |
| official sequential | a77103a1c55330b7245e33a0003b877897308efa278e48574265411327775bc5 | preview then Ring, not overlap |
| official overlap | c6cc6cf4ca35efe25e0564bd9c025d43bb7d5253f1ce265ce078e539fc1f6ec5 | peer RELEASE/new INVITE same transport |
| P128 Test A | owner-forwarded RCA, private evidence bundle | moving video then failure; no exact failing wire packet |
| P129 b29/b30 | redacted reports and b29 control-only capture | matching 0x000c; exact b30 capture missing |
| P130 b31 | [BUILD_INFO](../safety-poc/research/media/v1/P130_BUILD_INFO.txt) + #374 | build identity, diagnostic qualification; later physical failure reports |

Historical hashes outside the eight-file re-read remain sourced from reports. The eight PCAP identities in §17 were recalculated from raw files on 2026-12-08. No PCAP bytes, captured media, actual logical addresses, credential-bearing strings, or private host locators are copied here. For proprietary static provenance see P70/P73/R29A reports; do not publish APK/DEX/binaries from official application.

### 14.2 Qualification versus deployed identity

P128 #366: operator-reported reproducible A/B, native harness, VERIFY-2 8/8 and Critic-2 PASS on exact candidate; physical Test A FAIL. #367 release-only manifest b26, owner-specific exception, no native PASS claim for release tree. P129 b30 report: 614 miniapp, 2564 offline-safety, native harness, A/B reproducible, browser/syntax; not native VERIFY receipt. PR #374 b31 independent operator review PASS (exact head c6a18f87…), 615 miniapp, 2564 safety (2 skipped), package 74 files and A/B hash 87f650fa0f01865ba8d728b2a01dedfe224879eefc20f8d2bc3d67b3bb6dbf91; no native Hermes VERIFY/Critic for this PR. No physical PASS implied. See corresponding reports and [P128 build](../safety-poc/research/media/v1/P128_BUILD_INFO.txt), [P129 build](../safety-poc/research/media/v1/P129_BUILD_INFO.txt), [P130 build](../safety-poc/research/media/v1/P130_BUILD_INFO.txt).

Code provenance must bind base source, composed transform chain, generated source, compiler/dependency pins, harness, binary and installed identity. No rebuilding unchanged native inputs without cause. Historical tests not re-executed for this documentation change. Trusted base [.dev/hermes-dev.yaml](../.dev/hermes-dev.yaml) defines miniapp pytest, compileall, four JS syntax checks and offline-safety; independent Critic required for safety-sensitive paths. A docs-only file neither qualifies runtime changes nor authorizes deployment.

## 15. Исторические open questions and priority (b31)

Для текущего b44 backlog см. §22; прежний P0 ordinary-preview cutoff не является основанием повторять уже успешный Test A.

| Priority | Unknown / incomplete | Evidence needed, not authorization to run |
|---|---|---|
| P0 | Current ordinary preview: refresh/control/RELEASE failure, loss of video after ~16–21 s and unavailable next view | §18 provides current baseline: missed short MEDIAREQ10, stale outgoing ack, successful refresh ACK then RTP cessation, no RELEASE ACK. Reproduce in compiled actual source and correct RX/ACK; prove missing/late/foreign negative paths. Physical normal-close and repeat-open only on separately authorized qualified version. |
| P0 | Remote release proof and durable reservation after uncertainty | Exact valid scoped RELEASE/ACK + channel closure (or other independently proven protocol terminal), native+Python owner readback. No timer-only deletion or broad recovery bypass. |
| P0 | #319 Ring during active preview | Demonstrate one physical Ring, one event, correct old/new call attribution, no overlapping upstream, attached media/recording, safe terminal and next open on exact deployed version. P128 B/C not accepted. |
| P0 | Identity/dedup beyond current registration | Real observations or proven wire contract across reconnect/owner boundaries, not event SHA or generation. #355 open; don't merge old emitter. |
| P1 | Gate incoming Ring and Gate media/video | Separate controlled physical observation if capability is actually required; do not infer from actuation or peer mapping. |
| P1 | Door/Gate all active state combinations in P128+ | Existing safety/availability gates preserved; validate distinct authorized user action on exact version only if required. No retry; separate physical effect. |
| P1 | Firmware internal refresh/lease semantics and 0x000c causal necessity | Old R65 effect proven for old profile; exact P128 control path and remote response not proven. |
| P1 | Exact libnice notify reject condition | Source/packet evidence, not correlation or LEN-only classification; check if needed for current failure rather than re-investigate old solved paths. |
| P1 | Full-duplex audio/Answer/Hangup | Separate protocol and physical acceptance contract; RTP audio both directions insufficient. |
| P2 | Device variants, arbitrary topology, full universal wire spec | Research outside demonstrated installation; no extrapolation of capture-specific fields. |
| P2 | VIP token onboarding enhancement (#341), mandatory browser coverage gap (#348) | Separate tasks, not necessary to re-prove currently validated protocol primitives. |

## 16. Normative working rules

1. Use latest source and exact installed identity; do not mix GitHub main, CT122 checkout, immutable candidate, historical result and loaded HA modules.
2. Offline first: use existing code/tests, frozen verified captures and derived static evidence. No live experiment to repeat proven facts. Reject malformed/foreign/ambiguous frames structurally. No capture literal replay, capture-specific runtime constants or invented call identity.
3. Preserve persistent listener, call state and media lifecycle as distinct domains. At most one upstream media owner and one native writer. Process/generation/connection/channel/sequence/address roles guard every transition. Queue, flush, readiness and terminal proof are distinct.
4. New Ring can be observed while old media teardown continues; no duplicate event for same proven physical call; no unsafe parallel media OPEN. Closing viewer/recording is not call release.
5. On-demand camera, no preload/thumbnail activation, absolute 600 s ceiling and bounded warm lease. No concealed second browser decoder; ordinary camera separate from Comelit media.
6. Match structural ACK to expected stage and current transaction; no local timeout/EOF/exit0/READY as remote release. Unknown release fails closed, preserve evidence and reservation; do not remove automatically or bypass hold.
7. Door/Gate explicit one-shot, no retry/resend or physical-success claim without independent feedback. Do not extend Gate/duplex capability based on other path.
8. Credentials live in secure HA/local stores; do not publish raw capture, private logical/device identifiers, token, SDP, camera URLs, raw application binaries or sensitive host details. Only sanitized facts and source references.
9. No physical action, live protocol operations, restart/reload/deploy, credentials change or marker disposition without its own owner authorization. Repository publication is not runtime activation.
10. Maintain traceability for every new claim: scenario, source/capture SHA, code/tests, exact installed identity, direction/channel/owner scope, expected and actual outcome, evidence class, residual unknowns. Keep superseded facts in history rather than rewrite them. Review latest [common Hermes instructions](https://github.com/alexsudakov/hermes-dev-v2/blob/main/docs/project-instructions-general.md) for workflow, and actual Comelit effective policy.

**Historical assessment (2026-12-08):** we have a functioning, experimentally substantiated subset of Comelit ViP (connection, signaling, Door/Gate under bounded profiles, incoming Ring and media transport/decoding). We do not have a complete vendor protocol specification or a physically accepted current P128–P130 lifecycle. The highest-value unfinished work is the exact current preview control/refresh/RELEASE semantics and #319 end-to-end handoff. No new operational authorization is implied by this document.


## 17. Повторный анализ первичных PCAP и проверяемые гипотезы (2026-12-08)

Base code: `0b1eea1d063d879bc2685cedbdbe9449b1b5fce0` (b31 source, not installed identity). Independent offline reconstruction by PseudoTCP byte sequence: 8 captures, 34949 packets, 12 selected lanes, 429 structurally valid CTP envelopes, 490 retransmitted stream bytes, no conflicting bytes, 15 INVITE contexts (12 outgoing / 3 incoming), 9 outgoing + 1 incoming video contexts, 15820 video RTP packets. This is sample-specific evidence; no new physical experiments, no APK re-analysis or full video decode. Capture grouping by lane/outer channel/CTP pair applies to these traces only, not a global call ID.

| Capture (local recording label) | SHA256 | packets |
|---|---|---:|
| 12 Sep 14:19 | 3e2241709ea518b277814a66c8166f52d24aae712646e9ce316e75b46363d62f | 6296 |
| 19 Sep 16:56 | 5d3733e2a41e3b175ffb4dd93373a758deae25c9a8247a43e47cff3d5fa0c8f9 | 901 |
| 19 Sep 23:34 | 107e39f517aefe3023b9c2af1047657879715ac77d7d744a1619d1155b1213cd | 7557 |
| 23 Sep 20:57 | 5645b4b0607f746b057ce6b6603f8d6165f20167894927aca5a7c8b4b744e636 | 1510 |
| 7 Oct 17:23 | 77e17b8c02aeca6feaf618d2ee2bdd1f810cc9bf28ddc61d55a9f56d3f3a6401 | 9508 |
| 4 Nov 00:21 | bf75508f7e0ef4cb0eadf5c888a624d4cb206219735f290d52a8c80117b3f8c7 | 555 |
| 4 Nov 12:06 | a77103a1c55330b7245e33a0003b877897308efa278e48574265411327775bc5 | 6759 |
| 4 Nov 12:41 | c6cc6cf4ca35efe25e0564bd9c025d43bb7d5253f1ce265ce078e539fc1f6ec5 | 1863 |

### 17.1 Additional observations

- 9/9 previews: peer 0x000c before first MEDIAREQ26 OPEN, exact matching ACK observed (20–221 ms), including sequence wrap. Bidirectional len10 OPEN before first video OPEN in all 9 contexts (independent messages may interleave/retransmit; do not impose one total ordering). In all 9 preview contexts a short MEDIAREQ channel maps to incoming PT8 RTP; this supports audio-related short form; whether signaling is necessary for receive-only is NOT_PROVEN. Handling control does not authorize audio transmission/full duplex.
- 7 Oct: 4 previews on one registration, RTP spans 19.651, 16.820, 33.659, 9.760 s, 947/801/1566/476 video packets. Separate call contexts and channels, normal re-open without bootstrap. Supports architecture P128; not a HA acceptance result.
- 4 Nov overlap: last old video → peer release +181 ms → new INVITE +311 ms, old STOP afterwards. Separate signaling contexts can coexist during teardown, not permission for two media owners. Incoming INVITE panel selector in inner body offset 2 is distinct from trailing logical address fields; no cross-registration identity derived.
- 23 Sep: three outgoing Gate attempts, no successful video OPEN; Entrance successful. No new proof of Door/Gate actuation, Gate Ring or Gate video. 19 Sep 16:56 has no selected ViP lane, not proof of protocol absence. 4 Nov init does not prove Ring.

### 17.2 Falsifiable hypotheses and acceptance

| ID | Offline observation to verify | Causal/implementation question (not proven by capture tests) |
|---|---|---|
| H1 | Empty DATA distinct from ACK; exact scoped matching ACK, no sequence increment, ~20 s intervals; long previews without periodic video OPEN | Does maintenance with empty DATA instead of periodic OPEN eliminate the ~20 s cutoff? Does the peer initiate it, and is reply sufficient? |
| H2 | 0x000c before video OPEN, scoped ACK seq+1 including wrap | Does servicing it before ACTIVE fix transaction drift? Must handle duplicate, foreign, stale, malformed and writer-busy cases without duplicate side effects. |
| H3 | Short MEDIAREQ10 exchange before video; match roles/channel/ACK; duplicates may vary piggyback ACK | Which receive-only control exchanges are mandatory, without enabling microphone/audio TX or additional media ownership? |
| H4 | Compare same-transaction ACK progression and exact RELEASE ACK; no inference from transport flush | Does missed control explain missing RELEASE ACK? Capture the actual failing candidate, not an official-trace replay. |
| H5 | Scoped CLOSE/RELEASE/STOP order, distinguish 01EF, final STOP DATA+FIN | Which teardown profile yields exact terminal proof and safe second preview? No release from timer/EOF/local close. |
| H6 | 4 sequential previews on one registration; old release/new INVITE before old STOP in overlap | Verify 2+ subsequent previews and Ring during preview on qualified implementation; no duplicate Ring, no second upstream owner, no forced reconnect or reservation removal. |

Reproduce sample-specific claims with [offline protocol checks](https://github.com/alexsudakov/comelit/blob/006e760a9556bafbe2f46b2c2bc64ecc2b413e87/safety-poc/research/media/v1/protocol_lifecycle_check.py). Raw captures are private, never committed. The executable checks must distinguish observed evidence from inference, report missing/unsupported data as BLOCKED, reject bad hashes, and report PASS/FAIL per hypothesis with no network/live I/O. Synthetic/normalized evidence is not a new physical experiment. Native harness extensions for a future implementation must test the actual C state machine (not a parallel implementation): single writer, scoped pairing/roles, modulo wrap, duplicates and late/foreign ACK, stop while startup/refresh pending, preemption and cleanup, terminal proof; official VERIFY and independent Critic required. Do not replace base-owned test suite or relax safety gates.

### 17.3 Controlled live matrix — A executed (§18); B–E NOT_RUN, separate authorization

A (installed b31 baseline executed on 2026-12-08, §18) = readback exact installed manifest/helper hash and readiness, then one preview for at least 75 s or first failure; collect sanitized transaction events, RTP counters/timing, expected vs actual CTP ACK and close proof, not raw credentials/media. after explicit owner-approved candidate installation, B = isolate H2/H3 signaling correction vs A (same profile otherwise), C = isolate empty-DATA maintenance vs repeat-OPEN with corrected signaling, D = corrected teardown profile with repeated open/close at short and >60 s durations; E = one physical Ring during active preview, one Ring event and no overlap of owners. Use one controlled operation at a time; stop on ambiguity/uncertain terminal, no automatic retry/restart/marker deletion, no Door/Gate actuation. Change one factor per causal comparison when feasible; if combined fix only, attribute outcome to combined change. These are research acceptance criteria, not permission to perform or deploy a live experiment. H1–H5 causality stays NOT_PROVEN until attributable live evidence; H6 official app feasibility already CAPTURE_VALIDATED, HA acceptance remains separate.


### 17.4 Reproducible operator checks and limits

- [Parser / hypothesis tests](https://github.com/alexsudakov/comelit/blob/006e760a9556bafbe2f46b2c2bc64ecc2b413e87/safety-poc/research/media/v1/protocol_lifecycle_check.py): Python 3 standard library, strict classic little-endian RAW IPv4 PCAP, fixed sample SHA256/packet counts, reassembly with exact byte conflict/gap rejection; no sockets, shell execution, Home Assistant or device commands. Raw mode accepts the directory containing all eight frozen PCAPs, identifies by SHA256, and returns BLOCKED if any is missing. This is intentionally a bounded corpus analyzer, not a general production parser. The 1.5 s ACK association window and other test bounds are sample-specific observations, not production timeout recommendations.
- [Sanitized fixture](https://github.com/alexsudakov/comelit/blob/006e760a9556bafbe2f46b2c2bc64ecc2b413e87/safety-poc/research/media/v1/protocol_lifecycle_fixture.json.gz.b64): gzip+base64 of JSON generated by the successful raw run, **not PCAP data**. Decoded JSON SHA256 `749d226ed23e74dbbfe11b6269fbebc295407c9e55b52796f1a0c3b36137a2cd`. Contains capture labels/counts, selected lane and call groups, relative time in ms, packet numbers, order, direction (0=client/1=peer), CTP flags/seq/ack/len/op/action, channel and logical role aliases scoped to the call, directional high bit, CLOSE opcode/status, RTP counts/time range/distinct timestamp counts. No endpoint addresses/ports, payloads, native private channel/connection identifiers, SSRC, absolute packet timestamps, credential-bearing strings or media. Decode for inspection with `base64 -d protocol_lifecycle_fixture.json.gz.b64 | gzip -dc`. Its counts include full selected-lane CTP totals; the event arrays contain INVITE contexts only. Fixture replay verifies these normalized relationships and test logic, not independent raw reconstruction. Fixture generation: `python3 protocol_lifecycle_check.py --pcap-dir /path/to/captures --write-fixture /new/path/fixture.json.gz.b64` (new file only).
- [Proxmox host runner](https://github.com/alexsudakov/comelit/blob/006e760a9556bafbe2f46b2c2bc64ecc2b413e87/safety-poc/scripts/run_protocol_lifecycle_checks.sh): `bash run_protocol_lifecycle_checks.sh` (fixture, no raw files necessary); `bash run_protocol_lifecycle_checks.sh /path/to/captures` (raw mode, files already available on host). Downloads exact evidence commit `87246659c7895d7e2d9e8625bd094da29638f4ae` and verifies both SHA256 digests before running. Optional `COMELIT_EVIDENCE_LOCAL_DIR` uses identical local bytes instead of download. Uses a new private report directory, stdout/stderr via tee, real exit code, report path and SHA256. No installed HA or Hermes files are touched. The parser's NETWORK_IO_PERFORMED=false refers to parser execution, not the runner's public GitHub download.
- Research result reproduced locally against all eight raw inputs and separately with the normalized fixture: H1–H6 PASS, parser negative selftest PASS, coverage PASS, RESULT=PASS_OFFLINE_ONLY. Local runner test using exact local inputs passed both modes; missing raw directory and missing input gave BLOCKED/exit 2. Deliberately perturbed each H1–H6 event relationship separately: corresponding check FAIL and exit 1 each time. These perturbations were local diagnostic checks, not a separately published official regression suite. At initial publication, remote download from Proxmox and physical live scenarios were NOT_RUN. Subsequent host fixture execution on 2026-12-08 13:55:42 UTC: input digests matched, H1–H6 PASS, coverage PASS, RESULT=PASS_OFFLINE_ONLY, exit 0, owner-reported report SHA256 b905371670bb111fa93ee50ed26b898205d151dc8bd668111506c252d4e655ce. Raw reparse on host NOT_RUN. Subsequent physical baseline in §18. GitHub blobs compared to locally tested parser/fixture/runner. No official Hermes VERIFY or independent Critic yet, no merge/deployment. The safety-poc paths trigger base-owned independent review policy; these are standalone research tests, not changes to the official validation command list. Research scripts and fixture remain in draft PR #376, not in this documentation-only main publication; links above pin their immutable source revision. The live observer remains separately in PR #377.

Exit 0 = PASS_OFFLINE_ONLY, 1 = observation mismatch, 2 = BLOCKED/input or launcher failure. A passing fixture is not a new experiment or a reason to clear reservations. H1–H6 LIVE_CAUSALITY=NOT_PROVEN after baseline §18; comparative candidate runs remain NOT_RUN. Candidate live matrix requires separately owner-authorized OPS; no automatic actuation or capture of private data is supplied by the offline research runner.


### 17.5 LIVE evidence on b33 — ordinary Entrance preview

Physical test on 2026-12-08 with Home Assistant running the receive-only candidate from [PR #378](https://github.com/alexsudakov/comelit/pull/378). Qualified source commit `f76703c0e59ea6bf2b5464ae8d6f2086bd4e863a`. Both captures had zero kernel-reported drops. RTP span is measured on the selected upstream flow. Playback timing in Telegram Mini App is a separate measurement.

| Observation | Evidence |
|---|---|
| Scoped CTP acknowledgements | The shorter b33 capture saw one inbound `0x000c` and one inbound `MEDIAREQ10` OPEN (`0x18`) after video OPEN. Each received the exact scoped empty ACK without a retransmission. Both sides sent empty DATA around 20 seconds after video OPEN and each received its exact ACK. No repeated video OPEN was observed in this capture. |
| Sustained video | A separate control run produced 5,397 upstream video RTP packets over 105.05 s, with a maximum observed interpacket gap of 62 ms. The user manually closed Telegram Mini App after observing moving video. The WebCodecs server recorded approximately 104 s from its first video send to `client_close`. The 75 s upstream criterion passed. |
| Ordered teardown and reservation | The passive observer recorded the video RTPC CLOSE request before local RELEASE. It observed both scoped acknowledgements and the final video `MEDIAREQ26` STOP (`0x94`, DATA+FIN `0x60`). In the 105 s run, RELEASE ACK arrived after 91 ms. The same native helper remained active and the reservation was absent after teardown without manual intervention during the run. |

These observations establish that the combined b33 profile sustained a receive-only preview and completed normal teardown in this setup. Individual effects of ACK handling, empty DATA and teardown ordering remain unisolated. A separate immediate reopen failed in the Mini App with `intercom_media_start_failed` before video delivery, while the first WebCodecs handler was still finishing. That run does not establish a CTP or device-level cause. Track immediate reopen and WebCodecs teardown in [issue #380](https://github.com/alexsudakov/comelit/issues/380). Ring handoff and reload acceptance remain outstanding.

## 18. LIVE baseline b31 — 2026-12-08: verified RX defect and incomplete teardown

### 18.1 Provenance and scope

Owner-operated Entrance preview in HA Mini App; observer started 2026-12-08 14:42:49 UTC, 145 s window. Exact observer [script at 5abbc73574e08f64992f1f484c2edaf72b9e9dc1](https://github.com/alexsudakov/comelit/blob/5abbc73574e08f64992f1f484c2edaf72b9e9dc1/safety-poc/scripts/comelit_live_check.py), research [PR #377](https://github.com/alexsudakov/comelit/pull/377), [operator documentation](https://github.com/alexsudakov/comelit/blob/658fc37856096dc78b64a9f04839ae3210ad70bd/docs/research/protocol-lifecycle-live-observation.md). Owner supplied stdout and report SHA256 `61f6a177f49bf18874d8b2a0105121fd641907a97eb7b719753be58d6af81706`; digest is reported, not independently recomputed from the host file. No raw capture file was retained; the sanitized wire trace below is the primary available observation. No private endpoint, payload, identifier, or credential is published.

- Installed manifest `1.7.32b31`, installed native SHA256 `87f650fa0f01865ba8d728b2a01dedfe224879eefc20f8d2bc3d67b3bb6dbf91`, one running matching helper with unchanged process/start identity before/after. Source baseline in header; not a new binary qualification.
- Reservation absent before, present after. One uniquely selected outgoing preview, 19 scoped CTP envelopes, 0 reassembled duplicate bytes; 8099 observed frames, 1035 IPv4 UDP, 0 kernel capture drops. Observer selected-lane continuity checks passed; this does not prove zero packet loss anywhere on the network.
- 821 selected video RTP packets, first 155 ms after first video OPEN, last 16.135 s after that OPEN, span 15.980 s, max interpacket gap 51 ms. Owner saw moving video then interruption subjectively after 20–30 s; RTP timing is not UI playback timing.
- HA_DIAGNOSTICS=BLOCKED (no reliable P130 counters from this run); recorder Ring count 0, no observed incoming INVITE; recorder not a live bus assertion. No Ring, repeat, Door/Gate, duplex or candidate A/B experiment in this run.
- RESULT=HOLD_UNCONFIRMED_TERMINAL, exit 1. This is a valid negative physical baseline, not a test execution failure.

### 18.2 Complete sanitized CTP timeline

Time relative to first INVITE; TX/RX relative to HA. Sequence and ACK are capture-local, not runtime constants. Rows preserve the supplied observer order, including same-time events.

| t ms | dir | flags | inner len | opcode/action | seq | ack |
|---:|---|---|---:|---|---:|---:|
| 0 | TX | c0 | 40 | 0001 | 0 | 0 |
| 37 | RX | 00 | 0 | empty ACK | 0 | 1 |
| 37 | TX | 40 | 8 | 0003 | 1 | 0 |
| 138 | RX | 00 | 0 | empty ACK | 0 | 2 |
| 737 | RX | 40 | 8 | 0003 | 0 | 2 |
| 793 | TX | 00 | 0 | empty ACK | 2 | 1 |
| 993 | TX | 40 | 26 | 0011/14 | 2 | 1 |
| 1001 | RX | 40 | 2 | 000c | 1 | 2 |
| 1110 | RX | 00 | 0 | empty ACK | 1 | 3 |
| 1440 | RX | 40 | 2 | 000c | 1 | 3 |
| 1440 | TX | 00 | 0 | empty ACK | 3 | 2 |
| 1629 | RX | 40 | 10 | 0011/18 | 2 | 3 |
| 2138 | RX | 40 | 10 | 0011/18 | 2 | 3 |
| 3129 | RX | 40 | 10 | 0011/18 | 2 | 3 |
| 5119 | RX | 40 | 10 | 0011/18 | 2 | 3 |
| 9120 | RX | 40 | 10 | 0011/18 | 2 | 3 |
| 16001 | TX | 40 | 26 | 0011/14 | 3 | 2 |
| 16028 | RX | 00 | 0 | empty ACK | 2 | 4 |
| 27207 | TX | 40 | 3 | 000e | 4 | 2 |

Last RTP relative INVITE 17.128 s (derived from first OPEN and last-after-OPEN); first 1.148 s. Repeat OPEN 15.008 s after first OPEN, matching ACK 27 ms later; last RTP 1.127 s after repeat. RELEASE sent at 27.207 s, no scoped RELEASE ACK in the observed window, no STOP or matching video CLOSE observed. Allocation confirmation present. No selected-lane reset/control indication in the observer result. The latter is not proof of indefinite remote ownership or successful remote release.

### 18.3 Evidence interpretation and source correspondence

| ID | Updated finding | Evidence class / remaining question |
|---|---|---|
| H1 | No empty DATA on selected preview; repeat OPEN acknowledged, video nevertheless stops. | CAPTURE_VALIDATED within live observer scope; missing refresh ACK hypothesis does not explain this run. Whether replacing repeat OPEN, adding transaction maintenance, or fixing earlier RX alone eliminates cutoff is NOT_PROVEN. |
| H2 | No 000c before video OPEN; first post-OPEN 000c has peer seq=1/ack=2, retry same seq with ack=3 is ACKed at 1.440 s. | CAPTURE_VALIDATED; PROVEN_STATIC: preview_receive checks stage ACTIVE/RELEASE and requires view.acknowledgement==preview.sequence. First rejection reason cannot be uniquely attributed without native diagnostics; do not conclude mandatory total ordering. Handle valid early/interleaved control and piggyback ACK independently of valid peer sequence. |
| H3 | Five inbound MEDIAREQ10 OPEN copies with identical seq=2/ack=3; intervals 509/991/1990/4001 ms; no outgoing ACK advancing past seq2, later outgoing ACK remains 2. | CAPTURE_VALIDATED + PROVEN_STATIC: scoped preview_receive has no MEDIAREQ10 handler, falls through without advancing/ACKing. This is a concrete implementation defect. Expected advance to 3 follows observed nonempty DATA convention; validate exact transaction and ACK semantics, not literal values. Necessity of additional local short channel signaling, exact audio STOP and causal effect on video/RELEASE need tests. No microphone TX authorization. |
| H4 | RELEASE seq4/ack2 not acknowledged; retained reservation. | LIVE_NEGATIVE for terminal success; missed inbound control is plausible contributor, not established sole cause. Local flush or elapsed time does not establish peer state. |
| H5 | No STOP/CLOSE after RELEASE; current release gate prevents them without ACK. | CAPTURE_VALIDATED + PROVEN_STATIC. Official channel CLOSE precedes local RELEASE in nine video contexts; final STOP is DATA+FIN. This observed ordering mismatch is not proof it caused missing ACK. Preserve scoped terminal proof and distinguish channel close from call release. |
| H6 | No new INVITE; repeat/handoff NOT_RUN. | Existing official feasibility remains; HA acceptance outstanding. |

Source at exact base: [preview_receive and preview_drive](https://github.com/alexsudakov/comelit/blob/0b1eea1d063d879bc2685cedbdbe9449b1b5fce0/safety-poc/research/media/v1/entrance_p128_preview.c#L380-L585). The code first scopes outer CTPP channel, reversed connection and role pair, then special-cases 000c, peer RELEASE, empty ACK and peer capabilities; otherwise it returns TRUE for that scoped transaction. There is no general valid short MEDIAREQ receive progression. The separate R54 inbound context and single P12 writer must remain distinct. Do not advance peer sequence on unknown/malformed/foreign packets merely because they share an opcode or pair. A valid scoped retransmission must not repeat state-changing work. Empty DATA no-increment convention differs from nonempty DATA. Existing ACK/flush/terminal guards need extension, not deletion.

### 18.4 Related operator recovery evidence

Earlier on 8 Dec, preflight found b31 with reservation and blocked (reported report SHA256 db4a65276c34844676b51317d38f63c11e29b8dcd82085d88399d85d18290316). Owner explicitly requested one manual deletion; it returned success locally with REMOTE_RELEASE=UNCONFIRMED. Camera stayed unavailable. Owner tried reload; HA logged Failed to shut down on-demand media during Comelit unload, `media_teardown_not_confirmed` from media_transport._async_stop_preview through media_session.async_shutdown and __init__.py attempt. Source [camera.py L325](https://github.com/alexsudakov/comelit/blob/0b1eea1d063d879bc2685cedbdbe9449b1b5fce0/custom_components/comelit/camera.py#L325), [unload L400–445](https://github.com/alexsudakov/comelit/blob/0b1eea1d063d879bc2685cedbdbe9449b1b5fce0/custom_components/comelit/__init__.py#L400-L445) confirms phase-error availability gate and that failed unload still attempts supervisor stop before returning False. Actual partial process shutdown not independently read back. Later baseline began with a different helper and absent reservation after recommended Core recovery. Do not use manual marker deletion, reload, restart or process exit as proof of remote resource release. Latest observed reservation is present again.

### 18.5 Observer corrections and next experiment

Original observer H2 deliberately counts only pre-video 000c; H3 deliberately filters short requests before first video OPEN, hence its automatic rx=0/matching_ack=0/PT8=false does not describe the entire preview. The full scalar timeline above is authoritative for the five post-OPEN requests. No conclusion that PT8 was globally absent can be drawn from that restricted metric. Extend observer H2/H3 to cover all stages; distinguish unique message from retransmission, scoped ACK before/after OPEN, piggyback progress and short-channel RTP; add explicit first unacknowledged peer DATA, capture completeness and fail-closed ambiguity. Repair HA diagnostics readback with sanitized fixed patterns, explicit transport status and bounded output; optional recorder cannot prove exactly-once live event. Add offline regression using this sanitized trace (not production literal replay). No raw PCAP exists for this run.

Priority: correct actual native RX/ACK handling for 000c and short MEDIAREQ10 (including interleaving, writer busy, wrap, retransmits) first. Then compare transaction maintenance and teardown ordering, preserving one native registration, one upstream owner, exact RELEASE and RTPC terminal proof. Resolve partial unload/lifecycle recovery consistently with ownership; don't change Door/Gate or Ring identity semantics, introduce an alternate media server, or simply enable the disabled button. Keep existing qualification/build contracts and tests. Prefer one bounded implementation task and local experimental checkpoints over repeated unmodified b31 tests. If a combined fix is tested, only attribute live results to the combined change; individual H1–H5 causal effects remain NOT_PROVEN unless isolated. §17.3 B–E still NOT_RUN. No deployment, physical operations, publication/merge or further marker disposition authorized by this document.
## 19. P136 / 1.7.32b44 — точная база и ordinary preview

Дата: 2026-12-13. Новые сведения ниже — результаты ранее разрешённых физических Test A/C и последующего read-only сбора, а не повторные эксперименты. Исходный протокольный справочник §1–18 сохранён. Источники: [PR #387](https://github.com/alexsudakov/comelit/pull/387), [release 1.7.32b44](https://github.com/alexsudakov/comelit/releases/tag/1.7.32b44), [P136 BUILD_INFO](../safety-poc/research/media/v1/P136_BUILD_INFO.txt), owner-supplied P136 final report/evidence timeline и handoff от 13 декабря; [read-only collector V2](https://github.com/alexsudakov/comelit/blob/5289686db6d8441ba91ce7638501b9dc710e8b8c/ops/p136_collector.py). Исходные частные логи, PCAP и видеозапись не публикуются. Новые цифры атрибутированы к предоставленным отчётам; повторного raw PCAP reassembly и независимого recompute SHA256 host report не было.

| Identity | Value |
|---|---|
| BASE b43 | `2615bfc42ff1762843e045ae07cf10c1cf7de80d` |
| Qualified candidate / tree | `edfeba21cca42382d857b8dac31ae7c29c8bb78a` / `92dad1f8ac92e1235da930b80654140918db1d9f` |
| Main/tag b44 | `b3ffbf61f2d1b42e8cf6f5041c940ed85afbe8d5` |
| Native v4 SHA256 | `aa486ecced2bcadfa0e011940d950a5c09f2c45f1293f225032a28593a8b8167` |
| Native media SHA256 | `b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab` |
| Install ZIP SHA256 | `ecf86e919c98a5e92f5c9c4bf273e1dc22cf059f0d63dd71e341d346e7b01732` |

Owner-reported VERIFY PASS (8 checks), Critic PASS, release/installation PASS; read-only 18:34 UTC independently read back installed manifest b44, 74/74 archive file SHA256 matches, zero extra noncache files, both native hashes match. Source qualification and physical acceptance remain distinct.

b33 had established sustained ordinary-preview RTP and normal client RELEASE (§17.5). [b34](releases/1.7.32b34-webcodecs-fast-reopen-lifecycle.md) changes registry/source cleanup ownership, not native b33 wire profile. P135 local stale reservation recovery and P136 deferred listener rotation are now normative local lifecycle rules in [PROJECT_SPEC](codex-completion/PROJECT_SPEC.md) and [ACCEPTANCE](codex-completion/ACCEPTANCE.md) at the b44 baseline. Do not infer a separate physical PASS for each intermediate release b35–b43.

### 19.1 Test A: LIVE_POSITIVE, accepted for b44 only

Two owner-authorized ordinary Entrance sessions on the same persistent listener, 30 s each:

| Metric | A1 | A2 |
|---|---:|---:|
| UTC start | 16:26:01 | 16:26:42 |
| WebCodecs units | 768 | 770 |
| Decoded frames | 767 | 770 |
| Keyframes | 9 | 9 |
| Errors | 0 | 0 |
| Terminal / reservation | PASS / absent | PASS / absent |

Both had moving video, unchanged listener identity, reconnect delta 0, call idle and no residual reservation. A2 summary was delayed after local release; subsequent read-only evidence resolved the initial reporting HOLD. Test A PASS, not to be repeated during current offline corrective work. The separate V3 automated runner received syntax/preflight PASS only, not a new live PASS. This proves normal close/reopen in these bounded runs, not every possible long-preview or failure scenario.

### 19.2 Application lifecycle refinements (b44)

Entrance is WebCodecs/WSS-only in the shared HA Card and Mini App. Ordinary surveillance retains its validated fallback. No HLS restoration for Entrance. A local consumer lease is not a second upstream media owner. Browser-source cleanup and remote terminal proof are separate.

P135 permits stale *local* reservation recovery only after termination of the old local transport, READY of a new generation and exclusion of competing local owners; never claim prior remote RELEASE or call idle from that recovery. No forced reconnect, fixed recovery timeout or old OPEN retry. P136 defers 3300 s planned listener rotation while call/media/scoped ACK/Door operation is active, with a 660 s maximum grace. Grace expiry is abnormal transport failure, not remote release. Preserve independent 600 s absolute media cap, 60 s warm lease and 120 s diagnostic watchdog. These are local bounds, not vendor protocol constants.

## 20. P136 Test C — Ring during preview, attached media and terminal

LIVE_POSITIVE for the observed handoff and single Ring; LIVE_NEGATIVE for attached viewer and terminal. The test exceeded the agreed attached opening budget (five instead of one); do not repeat it or attribute all five closes to explicit owner actions. Test B was NOT_RUN; follow-up ordinary opening after C was NOT_RUN. #319 remains open.

| UTC 13 Dec | Observed event |
|---|---|
| 16:42:23–16:43:29 | ordinary preview 1, moving video, 1353 units / 15 keyframes / 0 errors; normal close |
| 16:43:32–16:43:42 | ordinary preview 2; 218 units / 4 keyframes, interrupted by real Ring |
| 16:43:42.620 | one physical Ring, one backend comelit_ring; recorder independently counted one Ring in the collection window |
| 16:43:42.828 | adoption / attached owner active, old preview stopped, one upstream owner; scoped handoff PASS in supplied report |
| 16:43:43.315–43.355 | first attached RTP, SPS/PPS and initial complete IDR cached |
| 16:43:47–16:44:44 | five attached WSS sessions: 10/9/16/14/13 units, zero keyframes in all five, zero server errors; client_close; no visible video reported |
| 16:44:08 | retained MP4 complete, 24.36 s (target 20 s), 320×240, 3,060,626 bytes; 126 snapshot updates during call |
| 16:45:42 | 120 s watchdog; no remote release observed; diagnostic only |
| 16:53:42 | 600 s hard limit; STOP flushed, CLOSE confirmed, STOP ACK observed; attached remote terminal proof absent |
| 17:08:39 / 17:19:39 | rotation DEFERRED, then 660 s grace BOUND_EXPIRED; exit 6 / NATIVE_FAILURE, call state error |
| 17:20:35–36 | LOCAL_STALE_CLEARED, new listener READY; local admission recovery, not remote release |

Attached upstream shim observed 62,709 RTP packets over 599.506 s (first 16:43:43.315342, last 16:53:42.821673 UTC). R67 refresh sent counts progressed (7 by ~140 s); sent != matching ACK; later bounded logs incomplete. This is LIVE_POSITIVE for sustained media ingress in this incoming-call sample, not proof of universal lease semantics or an exact refresh root cause.

All five viewer activations reported 10 cached bootstrap packets / 10,779 bytes / 8 IDR packets, age 4180, 9651, 15100, 24303, 54583 ms. Local sends are not receiver receipt. The cache's last complete IDR did not advance in this observed interval; no claim that no other IDR occurred in the entire call. Server client_close is a transport event, not user close intent. Decoder error can close the socket. "Video active" backend label only reflects media attached, not rendered frames.

### 20.1 Read-only follow-up on existing evidence

At 18:34 UTC: listener READY, one v4 helper, no separate media helper, reservation absent, camera idle/media inactive, switch off; call state error / listener_failure retained. Recorder counts: Ring 1, snapshot update 126, recording complete 1. Do not synthesize idle. Raw repeated log mentions are not event counts. Report JSON SHA256 as reported by collector: `a5ed741c49b205295b9f55921926b9ab8806469edeb020998bdacdd7e7097752`. Timeline SHA256: `1f6e2091c2aae38cc0fa0acd540bf6e98bd99d0ccc20469df0e8833097c2018c`. Saved report integrity was checked by V2 on host. No new camera, physical Ring, Door/Gate, protocol TX, HA mutation or Hermes invocation.

Coverage limitations: Docker log windows 16:12–16:17 and 16:52–16:57 failed; 12/14 windows returned. CT122 inventory hit cap (60 entries, 53 frozen indices, no state rows). Some scalar strings were filtered to OTHER. For the hard-limit terminal details above use the owner-supplied original P136 timeline, not a missing interval in collector V2. Read-only collector V1 raised TypeError after saving the report; V2 reread saved bytes without recollection. These are collector limitations, not new Comelit defects.

## 21. D1: H.264 random-access contract revisited

New OFFLINE evidence reported by the host collector on the retained MP4 from this very call: 609 packets, 609 decoded frames, no decode or NAL parsing errors, AVC/320×240, duration 24.360011 s. Seven container keyframe packet times: 0.00, 0.12, 4.16, 8.20, 12.24, 16.28, 20.32 s. AVCC NAL counts: type 7 = 7, type 8 = 7, type 5 = 2, type 1 = 607, type 6 = 5. Periodic keyframe spacing 4.04 s in this sample. Type 5 NAL count is not automatically count of distinct IDR AUs; container key flag is not an independent proof of a browser-safe access point. The five type 6 NALs have not yet been individually identified as recovery-point SEI. No video bytes or images exported.

This is consistent with the previously investigated R23 phenomenon: startup IDRs followed by periodic SPS/PPS + non-IDR I points. R23's 14 tested non-IDR suffixes decoded offline; R24's qualified recovery-point injection and R25's historical HLS live result are prior evidence, not proof that all browsers accept those packets as WebCodecs key chunks. See [R23](../safety-poc/research/media/v1/P116_R23_H264_RANDOM_ACCESS_ROOT_CAUSE.md), [R24](../safety-poc/research/media/v1/P116_R24_RECOVERY_POINT_RTP_SHIM.md).

PROVEN_STATIC on b44: [h264_recovery.py](../custom_components/comelit/h264_recovery.py) caches SPS/PPS and a completed IDR AU, not a continuous dependency chain through current RTP. The late sink replays retained packets then forwards live RTP with original rewritten sequence/timestamps; UDP readiness is not proof of complete AU arrival. [webcodecs.py](../custom_components/comelit/miniapp/webcodecs.py) classifies key by packet key flag or IDR; [views.py](../custom_components/comelit/miniapp/views.py) can send initial deltas; [frontend WebCodecs](../custom_components/comelit/frontend/miniapp/webcodecs.js) attempts decode and stops on decoder error. D1 LOCALIZED_PARTIAL, ROOT_CAUSE_NOT_PROVEN. Check receiver bootstrap discontinuity, non-IDR recovery-point semantics, AU completeness, PyAV classification and browser bitstream requirements. Do not merely relabel non-IDR as IDR, fabricate key flags, restore HLS, request an unproven periodic IDR, or start a second upstream. Preserve early recording/snapshot sinks. Reproduce with existing evidence or synthetic RTP/bitstream and actual browser tests; a synthetic PASS is not physical acceptance.

### 21.1 Browser random-access compatibility and first development checkpoint

The [W3C AVC WebCodecs registration](https://www.w3.org/TR/2026/DNOTE-webcodecs-avc-codec-registration-20260608/) specifies an IDR picture plus required parameter sets for an Annex-B key chunk. Independently, [Chromium commit e8046d03459d167d6575f116187fb5bd24e33f71](https://chromium.googlesource.com/chromium/src.git/+/e8046d03459d167d6575f116187fb5bd24e33f71) (2025-10-28) adds support for immediate H.264 SEI recovery points as keyframes, including WebCodecs tests. This is implementation-specific evidence, not proof of the installed Telegram WebView version, universal support or successful rendering of this Comelit stream.

First corrective development checkpoint, not a qualified release: [commit 1c2226b6528350ad8c6d2eb9307cd2a21bf4a114](https://github.com/alexsudakov/comelit/commit/1c2226b6528350ad8c6d2eb9307cd2a21bf4a114), tree `62add87f9c364138864886c11b506c5907f26d9b`. Attached WSS path waits for the first structurally supported random-access AU; IDR or first non-IDR I slice with in-band SPS/PPS and immediate recovery-point SEI, not an arbitrary container key hint. Prior dependent AUs are discarded before hello/binary; existing session bounds and ownership remain. Ordinary preview/surveillance are unchanged. Added focused classifier and attached endpoint regressions. Local extracted-function probe passed 11/11 cases and classified the expected five points in 125 synthetic x264 open-GOP AUs; standalone FFmpeg suffix decoding exited 0 at all five, with MMCO warnings on the four non-IDR suffixes. This is not a clean decoder proof for all synthetic suffixes or a full repository test result. Browser experiment blocked by unavailable allowed secure-context navigation in local harness; actual Telegram acceptance NOT_RUN. Full candidate tests, independent review, stale bootstrap discontinuity investigation, D2 and close semantics remain outstanding. No claim D1_FIXED.

## 22. D2, explicit Mini App close and remaining acceptance

D2: at hard limit in original P136 report, P137_RELDIAG rx/envelope/current/retired/shape/cursor/window/accepted=0, proof=0; STOP flush and CLOSE confirmed, later STOP ACK; no P128_ATTACHED_TERMINAL, P128_CALL_RELEASED or R37_REMOTE_RELEASE_OBSERVED. The diagnostic prefix is present in b44; it does not mean work item P137 was started. `p137_release_candidate` counts only matching nominal RELEASE candidates on its covered dispatch path. Zero is not evidence that no RELEASE or capability-clear reached the network. The owner could not explicitly hang up on the physical panel; a controlled remote hangup was NOT_RUN. D2 ROOT_CAUSE_NOT_PROVEN.

Prior client-terminated ordinary-preview evidence (§11, §17.5) and the existing R42 incoming-call capture are the first sources for determining whether a scoped client-side termination of an unanswered attached call is supported. Distinguish client-originated call RELEASE, remote-originated release, media STOP, RTPC CLOSE, persistent CTPP, ACK flush, and local reservation disposal. Do not blindly transplant the preview profile, extrapolate raw classifier shape, or infer universal client hangup from a generic ACK. Check actual composed C state machine and exact role/sequence/generation/phase matching using frozen captures and native harness. No new live protocol operations.

### 22.1 New offline result: client-originated RELEASE exists for incoming INVITE

Re-read the previously produced normalized fixture from [immutable commit 006e760a](https://github.com/alexsudakov/comelit/blob/006e760a9556bafbe2f46b2c2bc64ecc2b413e87/safety-poc/research/media/v1/protocol_lifecycle_fixture.json.gz.b64), blob `d29a989e917aa44719bff88345e940fa13fb4724`. Gzip CRC32 and uncompressed size passed. Interpret direction, roles, sequence and ACK using the [existing corpus parser](https://github.com/alexsudakov/comelit/blob/006e760a9556bafbe2f46b2c2bc64ecc2b413e87/safety-poc/research/media/v1/protocol_lifecycle_check.py) and its scoped sample-specific 1.5 s ACK association. This is a new analysis of normalized evidence, not reassembly of raw PCAP.

All three incoming INVITE contexts in the corpus include a client-originated CTP RELEASE, DATA flags 0x40, inner opcode 0x000e, length 3, with a matching empty ACK (opposite direction, reversed logical roles and connection high bit, acknowledgement consuming the RELEASE sequence). The fixture does not retain the reason byte or UI action provenance.

| Frozen sample | Inbound video RTP packets in call | First client RELEASE after INVITE | Matching ACK delay | Terminal order in the normalized context |
|---|---:|---:|---:|---|
| N04B (official sequential) | 0 | 59.250 s | 292 ms | client CLOSE request → matching CLOSE response / RELEASE → RELEASE ACK → short STOP DATA+FIN |
| N04C (official overlap, new incoming call) | 0 | 59.380 s | 305 ms | client CLOSE request → matching CLOSE response / RELEASE → RELEASE ACK → short STOP DATA+FIN |
| S19B / R42 (official incoming with video) | 5260 | 60.645 s | 453 ms (first recorded RELEASE) | client CLOSE(s) around RELEASE, scoped ACK, short STOP(s), final video STOP DATA+FIN |

S19B contains three recorded RELEASE envelopes (two at the same timestamp), with matched ACK associations; do not infer three intentional close actions or implement retries from this trace. The fixture has no controlled user-action annotations, reason byte or complete arbitrary message bodies, so the exact unanswered-call state, UI close intent, timeout trigger and full serializer contract remain to be established from existing primary evidence. The ~59–61 s intervals are observations, not a normative client-side timer.

This closes the narrow feasibility question: an incoming transaction can receive a valid acknowledgement of a client-originated RELEASE on the existing persistent transport. It is not limited to outbound preview. In b44 [native source](../safety-poc/research/media/v1/entrance_p128_preview.c), `p128_attached_stop` / `p128_drive_attached_stop` disarm RTP and send call-bound media STOP; `p134_receive_call` has scoped remote RELEASE recognition, `p134_ack_completed` proves flush of the peer RELEASE ACK. This path does not itself originate a client call RELEASE when stopping attached media. Separate current/retired generation and the existing P12 single-writer / exact ACK guards must be preserved in any explicit client termination implementation. Never turn ordinary media STOP or viewer closure into implicit call RELEASE.

Next: recover the incoming RELEASE reason/profile and close/STOP channel relations from existing frozen raw inputs or static official serializer evidence, then extend the actual composed native state machine with a separate scoped owner-authorized client termination operation and native harness. No current live test or protocol send, no new claim of D2_FIX or physical terminal success.

Owner requirement: intentional *full* Telegram Mini App close should terminate the associated session normally; backgrounding must not terminate it. This is not the same as viewer close, switching tabs, Ignore, recording completion, visibility hidden, deactivation, pagehide, WebSocket/network loss, stale client, or local timeout. The existing PROJECT_SPEC keeps call, viewer, recording and media lifecycles independent; do not silently reinterpret "session" as unconditional global call Hangup. Determine scope (app-owned preview vs current attached call, no-viewer and multiple-client cases) before modifying protocol authority. Explicit authenticated in-app close followed by Telegram close() is a design option; distinguish delivery/intent from OS/WebView lifecycle. No guaranteed system-close signal is established. A server action must be current-session/owner/generation bound, idempotent on duplicate notification, fail closed for late/foreign/ambiguous requests, with no automatic protocol retry. Report local completion separately from remote terminal. Full-duplex/Answer/general Hangup remains separate.

Current priorities:

| Finding | Status / next evidence |
|---|---|
| D1 attached no video | BLOCKING; R23/R24-aware offline bootstrap and browser reproduction |
| D2 attached call terminal | BLOCKING; existing capture analysis and scoped client termination contract |
| D3 stale RTP entity counters | NON-BLOCKING; distinguish stale telemetry from stalled ingress |
| D4 call error after abnormal exit | Not independently established defect; preserve fail-closed |
| D5 retained 24.36 s vs target 20 s | A09 compliance to evaluate; do not mark PASS solely from retained file |
| Intentional Mini App close | New requirement; scope and protocol semantics still to establish; background non-termination invariant |
| Test B, post-C reopen, full #319 acceptance | NOT_RUN / NOT_ACCEPTED; separate authorization for physical work |

P136 physical NOT_ACCEPTED; Test A PASS preserved; Test C FAIL (D1/D2); Test B NOT_RUN; P137 NOT_STARTED; #319 OPEN. Preserve base-owned validation and independent qualification of any future exact candidate. No merge, deployment, physical operations, credentials or protocol authority are granted by this document.

## 22.2 Restored raw incoming-call captures (13 December 2026)

The owner supplied the original S19B, N04B, N04C and S19A PCAP files after two unsuccessful bounded host inventories. All four SHA256 values and packet counts match the frozen [corpus definition](https://github.com/alexsudakov/comelit/blob/87246659c7895d7e2d9e8625bd094da29638f4ae/safety-poc/research/media/v1/protocol_lifecycle_check.py). Raw inputs remain private; no packet bodies other than the protocol reason scalar, addresses, identifiers or media are published. Reassembly was performed locally using the same scoped parsing algorithm with reason extraction, not a byte-identical execution of the published operator script. The other four corpus samples were not re-parsed.

| Sample | PCAP packets | Incoming contexts | Incoming client RELEASE flags / opcode / body length / reason | First scoped ACK delay |
|---|---:|---:|---|---:|
| N04B | 6759 | 1 | 0x40 / 0x000e / 3 / 0x00 | 292 ms |
| N04C | 1863 | 1 | 0x40 / 0x000e / 3 / 0x00 | 305 ms |
| S19B | 7557 | 1 | 0x40 / 0x000e / 3 / 0x00 | 453 ms |
| S19A | 901 | 0 decoded contexts | Not applicable | Not applicable |

All three incoming INVITE contexts now have CAPTURE_VALIDATED reason 0, the same RELEASE body shape as the established ordinary-preview profile. This supersedes the reason-byte uncertainty in §22.1, not the uncertainty about triggering event, UI intent, normative timeout, or production terminal behavior. S19B has three recorded RELEASE envelopes with identical scoped sequence/ack, flags and reason, including two at the same recorded millisecond; treat these as one logical operation in this trace, not evidence authorizing application retries.

All three incoming contexts show client RTPC CLOSE request(s) before the first RELEASE, successful channel-correlated CLOSE response(s), a scoped empty RELEASE ACK, then short MEDIAREQ10 STOP action 0x98. N04B and N04C have final short STOP flags 0x60; their STOP receives an empty ACK. S19B has a short channel and video channel; the short CLOSE response precedes RELEASE, the video CLOSE response follows the first RELEASE but precedes the first matching RELEASE ACK. Short STOP flags 0x40; final video MEDIAREQ26 STOP action 0x94 flags 0x60 and matching empty ACK. The observation includes repeated frames; no mandatory total order or retry policy is inferred from capture timestamps. Preserve one P12 writer, generation-scoped call attribution, actual channel identity and independent terminal proofs. An ACK alone is not proof of firmware resource disposition.

### D1 supplementary raw RTP observation (historical S19B, not b44)

Scoped incoming video stream: 5260 PT99 packets, one SSRC, 1294 timestamp groups, 441 positive sequence discontinuities representing 520 absent sequence positions. No duplicate or out-of-order sequence was observed in the selected packet stream. Conservative AU reconstruction (contiguous within timestamp group, complete FU-A and terminal marker) accepted 895 groups and rejected 399. Among accepted groups: two IDR AUs with SPS/PPS, six non-IDR I-slice AUs with SPS/PPS; no SEI NAL observed in these accepted groups. This independently supports the historical R23/R24 random-access phenomenon, but missing RTP prevents a complete bitstream or universal late-join proof. No new FFmpeg decode result, browser decode, D1 fix, live acceptance or claim about the cause of the missing packets is made.

### Remaining semantic and implementation gates

The captured reason/profile is sufficient to support a scoped design for client-originated incoming RELEASE, not to authorize automatic Hangup. The current PROJECT_SPEC explicitly separates viewer, recording, call and media lifecycles; general Answer/Hangup is out of scope. An explicit full Mini App close must not be conflated with hiding/backgrounding, viewer close, Ignore, network loss, expiry or another client's media lease. Obtain owner disposition of current attached call and multiple-client authority before introducing call-ending behavior. Do not copy the approximately one-minute observation into a runtime timeout. D1 PR #389 remains an unqualified development candidate. D2 implementation and physical acceptance remain outstanding; P137 not started, #319 open. No HA/device operations, Hermes runs or raw input publication were performed.


## 23. P136 / 1.7.32b45 — physical Test A, D2a, B and delayed terminal (14 December 2026)

Source identity: [PR #393](https://github.com/alexsudakov/comelit/pull/393), qualified commit `18478a7cbfc3f3c1251edbc370f39ba6c3ec6580`, merge commit `59a7e5c5bbf5df6c076fc4d43da90a04e7c5c52e`, exact qualified/merge TREE `0555d0691b3fa2deeac06b149326540247fec3cb`, component TREE `088918656d22647b743c8fcd2427153fde382453`. Native comelit-v4 SHA256 `d1bc8b7684165a0164c7e16d90ff6dfd63bcd4d22ecff5ae904b5936f959d917`. Installation and b45 identity verified in prior owner-supplied operator reports; no installation in this documentation update. Sources: owner-supplied 14 December Hermes read-only/physical reports and P136 evening handoff. Raw host logs not independently re-read in this update; the S1 PCAP below was independently parsed locally.

- Test A PASS: two ordinary previews, moving video, real WebCodecs/PyAV progress, normal terminal, same listener and no residual reservation.
- D2a: owner functional PASS (moving video and automatic Mini App exit); server summary reason=cancelled, errors=0, one WSS open/close, idle and reservation absent. Original observer HOLD remains: exact app_exit_result not directly proven. No repeat permitted.
- Test B: one physical Ring, one attributed event; authoritative ringing, one attached generation, owner-confirmed single Telegram message with photo and recording. Recording target 20 s, actual 25.805 s, MP4 decoded 610 frames, 24.36 s; latest JPEG valid. At least 169 snapshot updates; Door/Gate events zero. Observer reached 180 s bound while ringing and reported HOLD. No additional physical Ring or C/D1/D2b run.

### 23.1 Test B lifecycle: media cap is independent of call release

| UTC 2026-12-14 | Reported evidence |
|---|---|
| 19:09:03.674 | CALL_INIT / authoritative ringing |
| 19:09:03.889–890 | P128_ATTACHED_OWNER=1 / ACTIVE=1 |
| 19:09:29.698 | recording complete, not call terminal |
| 19:11:03.674 | diagnostic watchdog 120 s, call unchanged |
| 19:12:03 | original Test B HOLD at observer bound |
| 19:19:03.899503 | last attached RTP, 63,102 packets, 599.496 s duration |
| 19:19:03.910–19:19:04.035 | P137_RELDIAG_HARD_LIMIT rx=0 accepted=0 proof=0; STOP_SENT, P134_ATTACHED_STOP_FLUSHED=1, CLOSE_CONFIRMED=1, STOP_ACK=1 |
| 19:19:13.898 | attached_media_stop_not_confirmed; hard_limit_stop_failed; reservation retained, ringing; no native terminal |
| 19:58:18 | diagnostic watcher stopped on owner's decision; 487 saved ticks; no production mutation |
| 20:00:58.611 | P136_LISTENER_ROTATION=DEFERRED |
| 20:09:04.184 | scoped peer RELEASE accepted (opcode RELEASE, length THREE, flags DATA_FIN); P137_RELDIAG_ACK QUEUED/FLUSHED/SENT; P134_ATTACHED_CALL_ENDED=1, P134_ATTACHED_RELEASE_ACK_FLUSHED=1, P128_CALL_RELEASED=1, P128_ATTACHED_TERMINAL=1; idle, reservation released |
| 20:09:04.205 | P136_LISTENER_ROTATION=DRAINED, not BOUND_EXPIRED |
| 20:09:51.391 | replacement listener READY; one intermediate native_exit:6 / PSEUDOTCP_CLOSED, then successful reconnect; P135_TRANSPORT_GUARD=PASS, P135_RESERVATION_RECOVERY=NO_STALE |
| 20:12:03 | postflight READY, idle, reservation absent, v4=1, media=0, reconnect_count=20 |

The reported elapsed time from CALL_INIT to attributed release is 3600.510 s. This is a single physical observation, not a normative one-hour peer timer. A received, accepted peer RELEASE and flushed ACK are evidenced, not just a timeout or rotation. Earlier rx=0 on the covered dispatch path is not a proof of absence of bytes on the network. The late release refutes an assertion that the receiver never recognizes RELEASE in this scenario. It does not prove all receive paths correct. Native terminal required release proof plus channel close; Python stop timeout followed the incomplete gate, not failure to stop RTP. Inactive media flags and zero standalone media processes did not prove the attached native owner released before the later terminal. No stale-marker clear or forced recovery occurred. Rotation deferral and drained path LIVE_POSITIVE; abnormal grace expiry and actual P135 stale recovery NOT_TESTED here. Original Test B HOLD and hard-limit teardown failure preserved; late terminal is supplementary positive evidence, not retrospective overall PASS.

## 24. S1 — official Android client, unanswered inbound call (14 December 2026)

Owner isolated HA through UI disable; read-only checks 20:26:06–20:27:10Z confirmed disabled_by=user, no comelit-v4/comelit-media in HA/CT120/CT122, reservation absent on both checks. One additional research Ring, separate from the remaining P136 physical acceptance Ring. Owner started PCAPdroid and opened the official Comelit app, then pressed the physical Ring; explicitly confirmed no smartphone interaction after Ring and the incoming call disappeared autonomously at approximately one minute. Screen recording absent, exact physical press timestamp and official app build not supplied. The INVITE timestamp is a network observation, not a measured physical button timestamp.

**CAPTURE_VALIDATED:** owner-supplied private S1 classic little-endian RAW IPv4 PCAP, LINKTYPE_RAW=101, SHA256 `a61ec240db9195f649587ffcab370d74c1b625c818ee568b31fcf33c8cb9930e`, 119209 bytes, 949 packets, 322.152 s, zero truncated records. Locally re-parsed 14 December with the existing corpus parser's structural ViP/CTP rules, per-direction PseudoTCP reassembly with conflicting-overlap and gap rejection, direction from registration markers, and scoped opposite-direction ACK with reversed logical roles/connection high bit and consumed sequence. A separate local single-capture adaptation was used, not execution of the unchanged frozen-corpus CLI; historical corpus/hash checks unchanged. No raw bytes, logical identifiers, addresses, media or credentials published. Scoped incoming transaction: one INVITE, one client RELEASE, no mapped RTP video/audio packets observed. INVITE 20:31:05.983039Z, 137.212 s after capture start.

| Relative to incoming INVITE | Direction and structural evidence |
|---|---|
| 0.000 s | peer INVITE |
| 0.912 s | client MEDIAREQ10 OPEN action 0x18; ACK 167 ms |
| 20.223 / 39.917 / 59.228 s | client empty DATA, matching ACK 156 / 171 / 151 ms |
| 59.522 s | client RTPC CLOSE request and client RELEASE (DATA 0x40, opcode 0x000e, length 3, reason 0x00) |
| 59.626 s | channel-correlated peer CLOSE response status 0 |
| 59.843 s | scoped empty RELEASE ACK (321 ms after RELEASE) |
| 59.863 s | client MEDIAREQ10 STOP action 0x98, DATA+FIN 0x60 |
| 60.004 s | matching STOP ACK (141 ms) |

S1 plus owner-confirmed absence of actions supports app-internal/lifecycle-triggered client termination of an unanswered inbound call. Historical N04B 59.250 s, N04C 59.380 s, S19B 60.645 s and S1 59.522 s are consistent with an approximately one-minute client behavior (mean 59.699 s); prior samples lack action provenance. Exact timer location/trigger and universal vendor timeout NOT_PROVEN. S1 has no attached video; it does not physically qualify an automatic video-call teardown or b45 local RELEASE implementation. No inference of a required total wire order, firmware resource disposition from ACK alone, or authorization for retries.

## 25. Owner-approved b46 requirement as of 14 December 2026

Historical snapshot taken before b46 implementation and qualification. See §26 for the implemented behavior.

Owner decision 14 December 2026: use **120 seconds** (not 60) for automatic protocol completion of an unanswered, unattended incoming call. This is a product policy, not a recovered protocol constant. It supersedes the earlier prohibition on implicit call termination only for this explicitly approved, scoped no-interaction condition; no generic Answer/Hangup, background/visibility/pagehide termination or physical action authority is introduced.

Reuse the generation-scoped client RELEASE mechanism of b45 where appropriate. At the 120 s boundary, revalidate the current call identity and absence of an active attached viewer; do not interrupt active attached video solely due to the timeout. Repeated joins must preserve the same call/owner. Explicit authenticated full Mini App close remains scoped immediate release; peer release before timeout wins without duplicate sends. Recording completion and ordinary viewer closure are not call terminal. One logical RELEASE, reason 0, actual P12 flush and matching ACK; independent media STOP/CLOSE and terminal proof before reservation disposal. No automatic retry, fake idle, stale-generation send or concurrent upstream owner. Preserve 600 s absolute media cap, 60 s warm lease, diagnostic 120 s watchdog semantics (not proof), and P136 listener rotation 3300 s / 660 s grace. The interaction between deferred timeout and later viewer departure, warm lease, absolute cap, concurrent exit and remote release must be made explicit in the implementation contract without silently expanding authority; tests must cover relevant races and negative paths.

Physical acceptance remains NOT_ACCEPTED; A PASS, D2a functional PASS/observer HOLD, original B HOLD with late terminal evidence, b45 C/D1/D2b NOT_RUN. Last acceptance Ring retained; S1 research Ring used once. #319 stays open, P137 NOT_STARTED. b46 development, qualification, publication, installation and live tests not started. HA last confirmed disabled for S1; restoration is separate owner action/readback. This documentation update grants no deployment, recovery, new physical test or production mutation authority.

## 26. P136 b46 automatic completion, variant A

The 120 s product deadline belongs to the live native incoming transaction and starts at INVITE adoption. The listener uses its monotonic clock and existing tick. At expiry it emits one generation-scoped due marker, and HA checks current attached viewer and Entrance warm park leases. Removing the last deferral rechecks the original due signal. On a tab switch the shared card sends the current attached event ID to the authenticated Entrance park endpoint, keeping the WSS open until the POST settles. The endpoint can grant a warm lease of up to 60 s to the current attached viewer's owner. Repeated requests for that owner preserve the original expiry. Native media still stops at its independent 600 s cap. Recording and snapshots confer no deferral.

A scoped auto command and authenticated explicit exit use the same release phase, transaction cursor and P12 writer. The current native transaction can send reason 0 and accept its scoped empty ACK with no RTPC channel or attached media owner. Flush advances the transmit sequence. Incoming connection, logical roles, cursor and ACK value qualify confirmation. Peer RELEASE can end the call first. A replacement INVITE separates current signaling from retained proof for a retired media owner. No uncertain release is retried. Attached STOP/CLOSE and the call terminal remain separate conditions for reservation cleanup. The 120 s watchdog remains diagnostic, and registration rotation retains its 3300 s boundary and 660 s drain bound.

The b46 offline qualification requires the generated and compiled unified-transport harness through the host build recipe `--verify-harness`, the packaged helper provenance in BUILD_INFO, and the repository Python and real browser regressions. Historical physical C/D1/D2b evidence and the original b45 HOLD are recorded in the acceptance matrix. Test B remains HOLD, and S1 is independent protocol research. b46 physical acceptance remains NOT_ACCEPTED and deployment NOT_STARTED. [Acceptance matrix](codex-completion/ACCEPTANCE.md#p136-b46-вариант-a)

### PanelPRO legacy WebCodecs bootstrap (2026-12-24)

The 1.10.0b1 physical PanelPRO call localized the failure to decoder startup after WSS received a key-marked AU. Read-only inspection of its retained MP4 found H.264 Baseline `avc1.42801E`, 320×240, two startup IDR AUs at 0 and 0.12 s, and five later `SPS/PPS/SEI/non-IDR` recovery AUs at 4.16, 8.20, 12.24, 16.28 and 20.32 s. Local replay on the real Fully Android WebView 107.0.5304.105: true IDR 25/25 frames; recovery as the first chunk 0/25 (synchronous `DataError`), independent of hardware hint or coded dimensions. A true earlier IDR seed and immediate qualified recovery, without `flush()` or waiting for the seed output, yielded 25/25 current pictures matching the continuous reference's local pixel checksums. No live camera action or external recording export was needed for replay.

A decoder seed is not a continuous RTP suffix: keep the original late-sink contiguous replay policy. For older PanelPRO WebCodecs only, a separate bounded true IDR from the same current attached shim may initialize the existing decoder before the live recovery AU. The camera changes from PPS ID 1 (IDR) to PPS ID 2 (recovery); both refer to unchanged SPS ID 0. Both pictures retain their original PPS, and any reused PPS ID must preserve its exact bytes. It is never displayed or counted as live media and does not change the main WSS sequence. See [1.10.0b2 release notes](releases/1.10.0b2.md) for scoping and physical acceptance limitations.
