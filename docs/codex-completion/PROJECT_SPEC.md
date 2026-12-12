# Целевая функциональность и архитектура

## Источники и границы
Актуальные продуктовые контракты: [README](../../README.md), [frontend requirements](../frontend-functional-requirements.md), [camera lifecycle](../camera-owned-media-lifecycle.md), [intercom lifecycle](../intercom-media-session-architecture.md), [card architecture](../custom-card-architecture.md), [Mini App](../miniapp-architecture.md), [WebCodecs](../miniapp-webcodecs-live-tab.md), [Ring/Telegram](../ring-telegram-ha-automation-current.md), [reference automation](../../examples/home-assistant/packages/comelit_ring_telegram_live.yaml). [Original target architecture](../ha-integration-target-architecture.md) историческая: старые сроки и миграционный backend не являются текущим контрактом. При конфликте runtime P128 и старого описания не возвращайся к старой архитектуре без решения владельца.

## Архитектура
Один владелец, HAOS. HA непосредственно владеет cloud P2P, persistent Comelit listener, Ring, Door/Gate, on-demand media, auth и UI. CT120/CT122 используются только для разработки и диагностики. Никакого отдельного Comelit application server, внешнего gateway или обязательного LLM в production path. HACS — установка и обновление; native helper и библиотеки поставляются в integration.

P128 ввёл единый persistent PseudoTCP/CTPP runtime с preview и attached media на одном transport, единым P12 writer и native generation-scoped ownership. Это действующая архитектурная база. Предыдущий отдельный media helper и pause/resume listener — исторические реализации, не целевой путь P128. Сохраняй public API и совместимость существующих установок.

## Ring и call state
- Persistent listener готов независимо от наличия viewer. Доставлять реальный comelit_ring без потери и без повторной публикации для одного доказанного физического вызова.
- sensor.comelit_call_state — авторитетный backend state (idle/ringing/error; будущие answering/in_call/ending не синтезировать). Active panel и event_id — атрибуты приложения, не доказанный native physical call ID.
- Вызов, recording, snapshot, viewer и native media имеют разные lifecycle. Closing viewer, Ignore, окончание записи и локальные таймеры не завершают вызов. Watchdog 120 s диагностический: не завершает активный call, handoff или media. ringing→idle требует backend remote-release evidence; abnormal failures могут перейти в error.
- Не выводить физическую call identity из frame SHA, event_id, времени, opaque field или generation. Использовать только доказанную transaction attribution; при неоднозначности fail-closed. Не требовать непрерывности старого RTP при новом вызове, но сохранять корректную доставку Ring и безопасный переход владельца.

- P136 listener rotation: 3300 s остаётся плановой локальной границей. При активном call, media owner, незавершённых scoped ACK или Door write ротация откладывается до безопасного завершения на существующем native tick, максимум на 660 s от первого достижения границы. Истечение отсрочки — abnormal transport failure, не remote release. Не очищать reservation и не синтезировать call idle; 600 s media cap и 60 s warm lease не продлеваются. 660 s — локальный operational bound, не доказанное ограничение протокола.

## Media
- camera.comelit_entrance открывается только явным действием или легитимным входящим Ring, не thumbnail, entity picture, preload или HA startup.
- Не более одного upstream media owner, совместное использование существующего inbound media для viewer/snapshot/recording без второго подключения. Attached viewer join-only, не инициирует attached channel из idle.
- Удержание video через lease и session manager; absolute 600 s, без продления новыми leases, snapshot или recording. Entrance warm park при уходе с вкладки на surveillance — до 60 s, браузерный viewer закрывается; возврат использует тот же transport при наличии валидного lease. Закрытие обычной surveillance камеры не удерживает её скрытым viewer.
- Штатное закрытие preview прекращает RTP, подтверждает release, возвращает inactive, оставляет listener READY и разрешает следующее явное открытие. Не путать readiness, local process exit и remote release.
- Аварийный teardown (P135): transport loss, локальный exit, reconnect, EOF, таймер или пустой PID не доказывают освобождение remote resource. Сохранять локальную reservation до подтверждённого прекращения старого local media/control/refresh и P2P, READY нового P2P и исключения конкурирующего local owner. Только тогда разрешается освободить stale local reservation, включая проверенную legacy empty marker после restart/reload. READY того же поколения, один счётчик reconnect или повторный READY не дают такого допуска. При неоднозначной identity, незавершённом старом transport или ошибке I/O — fail closed.
- P135: это восстановление local admission, не remote RELEASE, не call terminal. Допустима остаточная неопределённость remote ownership после loss; новый штатный явный запрос или новый атрибутированный Ring допускает одну обычную media-попытку, без автоматического retry старой. При отказе — штатный bounded cleanup и диагностика. Не вводить recovery timeout, не форсировать reconnect ради удаления marker, не изменять release classifier без evidence. Штатный terminal остаётся самостоятельным путём и не требует нового P2P.
- Deprecated switch.comelit_entrance_camera — совместимость и диагностика, не обязательная часть нормального UX.

## Ring media и Telegram
Использовать integration-owned snapshots, shared stream и retained 20 s recording. Отправлять одно Telegram фото на вызов, обновлять это сообщение, доставлять retained recording по comelit_recording_complete. Текущий reference automation опирается на sensor.comelit_call_state и тот же event_id, не на switch и не на локальный 30/60 s таймер. Ignore не останавливает attached media. Open — ровно одно button.press после явного запроса.

## UI
Одна bundled HA Custom Card и embedded Telegram Mini App, одинаковый функциональный UX. Surveillance по HA label или явному allowlist, не auto-discover всех камер. Обычные camera.* остаются HA-owned; открытие Entrance явно, incoming authoritative ringing один раз фокусирует intercom и подсвечивает panel, ручной уход на surveillance не сбрасывается повторными state updates. Без скрытого browser decoder и лишних media owners.
Mini App: серверная проверка Telegram initData Ed25519 + bot ID/user allowlist, short-lived sessions, semantic authorized endpoints. Не требовать HA long-lived token в браузере. WebCodecs/WSS primary; ordinary H.264 fallback MSE→WebRTC→HLS, Entrance WebCodecs→HLS, HA standard player допустим по текущему контракту. Не передавать camera URLs, credentials, raw go2rtc access или HA HLS capability tokens. Не заменять validated fallback непроверенным.

## Door/Gate и credentials
Door/Gate — явное действие, semantic entrance/gate mapping, one-time nonce в Mini App, один принятый запрос/одно button.press, никаких retry. Протокольный ACK или service completion не подтверждает физическое открытие. Сохранять существующие fail-closed ограничения в зависимости от активного native owner. Не выполнять физическую проверку без отдельного согласия.
OAuth refresh и persistence средствами HA; действующий VIP token управляется безопасным config-entry/reconfigure путём. Не раскрывать или менять credentials без разрешения.

## Scope окончания
Текущая задача — надёжная эксплуатация перечисленных уже согласованных функций. #341 (автоматическое получение/renew VIP token), microphone/full-duplex, Answer/Hangup — отдельные задачи; не внедрять без согласования. Не считать отказ внешнего Telegram API дефектом integration без доказательств. Обязательные ограничения и непроверенные live сценарии фиксировать явно.
