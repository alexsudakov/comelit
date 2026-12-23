# Comelit #422 — PanelPRO и адаптивный Mini App

**Техническое задание · 23.12.2026 · редакция 1.0**

Статус: согласованный концептуальный план для последующей реализации. Документ не является разрешением на запуск CHANGE, merge, установку или физические испытания.

## 1. Цель и конечный результат

Подключить настенную панель PanelPRO к существующему Comelit Mini App без Telegram. Обеспечить ручной запуск из HomeHabit, автоматическое уведомление и открытие интерфейса при входящем вызове, просмотр видео, двустороннюю связь, явное управление Answer/Hangup, Door/Gate и возврат в HomeHabit. Реализовать единый адаптивный интерфейс для смартфонов, квадратных панелей, планшетов, ПК и HA Card.

PanelPRO имеет физический экран 480 × 480 пикселей (1:1). Целевой браузер — Fully Kiosk. Фактический CSS viewport, DPR, версия WebView и доступные возможности должны быть подтверждены измерениями. Не считать физическое разрешение равным CSS viewport.

## 2. Источники и исходное состояние

- Issue: https://github.com/alexsudakov/comelit/issues/422
- Репозиторий: https://github.com/alexsudakov/comelit
- Архитектура: `docs/miniapp-architecture.md`; релизный контекст: `docs/releases/1.9.1.md`.
- Общий контракт Hermes: https://github.com/alexsudakov/hermes-dev-v2/blob/main/docs/project-instructions-general.md (прочитан из GitHub main 23.12.2026; перед запуском перечитать).
- Анализ main: `custom_components/comelit/miniapp/auth.py`, `session.py`, `controller.py`, `views.py`, `config_flow.py`, `frontend/miniapp/host.js`, `styles.css` (пути относительно `custom_components/comelit`, кроме указанного полного пути).

В текущем коде `authenticate()` в host.js требует Telegram WebApp и initData; session.py хранит 900-секундные in-memory сессии с user_id и bot_id; controller.py связывает configured и session_is_allowed с Telegram-настройками. views.py использует Secure/HttpOnly/SameSite=Strict cookie, проверку сессии и одноразовый Door nonce. Host опрашивает state каждые 2 секунды, при 403 требует повторного открытия. Общая карточка и существующие HTTP/WSS media paths уже имеются. HTML находится в `miniapp/index.html` (путь установлен по controller.py, содержимое отдельно не проверялось). Перед реализацией сверить актуальный BASE, код, тесты и effective policy; данный анализ не является полным аудитом immutable candidate.

## 3. Архитектура и границы

HomeHabit → Fully Kiosk → общий Mini App → существующий HTTP/WSS API → HA-owned Comelit runtime. Telegram Mini App использует тот же frontend и backend. HA Card сохраняет штатный HA authentication path и общую карточку.

Разделить два независимых измерения: client mode (Telegram / wall-panel / HA Card) определяет вход, выход и lifecycle; layout определяется реальными размерами доступной области, а не client mode. Не создавать копию карточки, отдельный медиаплеер, Android-приложение, сервер, БД или второй P2P listener. Использовать штатные возможности HA и Fully Kiosk. Native helper и протокол не менять без доказанной необходимости и отдельного согласования архитектуры.

## 4. Сопряжение и авторизация

- Владелец через авторизованные настройки HA включает wall-panel и инициирует сопряжение. Одноразовый короткоживущий код, ограничение попыток и атомарное потребление; повторное использование, истечение, отключение режима и неверный код отклоняются. Не передавать credential в URL, логи или Telegram.
- Панель получает отдельный случайный отзываемый device credential; предпочтительно Secure, HttpOnly, SameSite cookie по HTTPS, сервер хранит только проверочный хеш в штатном HA Store. Конкретный срок credential и механизм обновления определить при реализации соразмерно single-owner модели. Не использовать HA admin token, Telegram initData или поддельный Telegram user ID для панели.
- Сохранить короткоживущие рабочие сессии (существующий TTL 900 с — исходный ориентир), автоматически получать новую сессию при действующем credential, в том числе после перезапуска HA. Не требовать повторного сопряжения при обычном рестарте. При отзыве/отключении — fail-closed, очистка клиентского состояния, повторное сопряжение только владельцем.
- Проверять тип identity и актуальные полномочия на всех HTTP/WSS маршрутах, включая bootstrap/state, Door, park, diagnostics, media grants и fallback. Wall-panel не зависит от включения Telegram; Telegram allowlist и текущая проверка подписи остаются неизменными. Не расширять доступ до произвольных HA entities/services. Сохранить существующий allowlist и серверное разрешение источников камер.
- Защитить pairing, refresh и изменяющие состояние запросы от CSRF и cross-origin; сохранить текущие marker/nonce guards и безопасные cookie. Отказы integration-owned auth не должны приводить к HA IP ban (сохранить семантику 403).
- Обновление сессии должно быть согласовано с nonce, grants, активными WSS и запросами in-flight. Не продлевать абсолютный media deadline. Отзыв доступа должен прекращать авторизованные возможности и активные viewer-сессии в ограниченный срок, не затрагивая чужие leases. Не повторять Door/Answer/Hangup автоматически после 403, timeout или неопределённого результата. Не ослаблять Telegram lifecycle.

## 5. Общий frontend и адаптивный интерфейс

Выделить различия окружения в host adapter: authenticate, refresh, visibility/resume, close/return. Не дублировать общую карточку, управление состоянием или media. Для wall-panel не загружать Telegram SDK без необходимости. Не считать query parameter доказательством identity.

### 5.1. Компоновки

| Область | Вертикальный смартфон | Квадратная панель | Широкий экран |
|---|---|---|---|
| Видео | Основная область сверху | Максимум оставшейся площади | Слева, если достаточно места |
| Answer / звук / микрофон / Hangup | Под видео | Компактный ряд | Справа или под видео |
| Door / Gate | Отдельный ряд | Нижний ряд | Отдельная зона управления |
| Навигация и статус | Обычные | Компактные | По доступной площади |

Компоновка иллюстративная: не фиксировать конкретные breakpoints до измерения viewport. Использовать штатные CSS Grid/Flexbox и совместимые media/container-подходы; при необходимости fallback для старого WebView. Учитывать Shadow DOM общей карточки, размеры контейнера HA Card, safe areas Telegram, браузерные панели, DPR и изменение ориентации. Не полагаться исключительно на dvh или новые CSS API без проверки поддержки.

### 5.2. Обязательные UX-критерии

- На реальном PanelPRO в полноэкранном режиме 480×480 все критические элементы разговора и Door/Gate доступны одновременно, без горизонтальной и вертикальной прокрутки основного экрана разговора. Полноэкранность без адресной строки обеспечивается штатной настройкой Fully Kiosk.
- Сенсорная область основных кнопок не менее 44×44 CSS px; не уменьшать её ради формального размещения. Если реальный viewport не позволяет выполнить критерии одновременно, представить владельцу измерения и варианты, а не скрывать элементы.
- Видео сохраняет исходные пропорции (contain), не растягивается и не обрезается ради заполнения экрана. Статус вызова, состояние микрофона и динамика, ошибки и недоступность действий читаемы; ошибки не перекрывают критические кнопки.
- Изменение размеров, ориентации, семантически неизменный state refresh не пересоздают активный viewer, не запускают новую media session и не прерывают звук. Не включать камеру при preload, thumbnail или автоматическом открытии страницы.
- Сохранить текущие функции и поведение Telegram и HA Card; адаптация не должна менять семантику Answer/Hangup или Door/Gate. Вкладка видеонаблюдения сохраняет существующие on-demand и fallback контракты.

### 5.3. Матрица размеров (CSS px)

320×568, 360×800, 390×844, 480×480, 800×480, 768×1024, 1024×768, 1920×1080; дополнительно фактический viewport PanelPRO и узкий контейнер HA Card на широком экране. Проверить idle, ringing, answered, preview, surveillance, ошибку, недоступность media, resize и resume. Для маленьких экранов допустима разумная прокрутка некритического содержимого; не скрывать критические действия.

## 6. Ring, запуск и возврат

HA остаётся владельцем call state. Использовать `comelit_ring` и актуальный `sensor.comelit_call_state`, а не независимый детектор вызова. Существующий Ring → HomeAI → Telegram не изменять. Автоматизация HA через штатный механизм Fully Kiosk пробуждает экран, уведомляет и открывает Mini App один раз на подтверждённый Ring. Дедупликация уведомления по backend identity/event_id не превращает event_id в native call ID. Не запускать устаревший вызов после reconnect/restart; проверять актуальность состояния перед запуском. Не вводить новый сервис или постоянный polling daemon.

Автоматический запуск не означает Answer, открытие камеры, включение микрофона или Door/Gate. Пользователь явно инициирует эти действия. После подтверждённого завершения соответствующего вызова или явного выхода вернуть HomeHabit штатным способом; не закрывать интерфейс нового вызова из-за запоздалого события старого. При неопределённом Hangup показать предупреждение, не повторять команду; локальный выход не является доказательством remote release. Ручной просмотр в idle не должен автоматически завершаться из-за отсутствия вызова. Конкретный механизм wake/launch/return подтвердить на Fully Kiosk, включая background и выключенный экран; не предполагать доступность API или лицензии.

## 7. Media и физические действия: неизменяемые инварианты

- Persistent listener, call state и media lifecycle разделены. Не более одного upstream media owner, scoped ownership/generation, безопасный handoff и fail-closed при неоднозначности. Не допускать повторного comelit_ring для одного доказанного физического вызова.
- Сохранить абсолютный media cap 600 с, ограниченные warm leases (до 60 с там, где предусмотрено текущим контрактом), независимые recording/snapshot leases и cleanup. Закрытие viewer, EOF, STOP, таймер или exit0 не доказывают завершение вызова или remote release.
- Переиспользовать WebCodecs, существующий аудиотракт, Answer/Hangup и media fallback. Не расширять registry concurrency ради панели: при конкуренции Telegram/PanelPRO/HA Card применять существующий admission, безопасный отказ и понятный UI. Проверить, что закрытие одного viewer не освобождает чужого владельца.
- Door/Gate: одно явное нажатие, один принятый запрос, без retry; не заявлять физический эффект по HTTP success. Сохранить одноразовый nonce и существующие блокировки.
- Не раскрывать VIP token, OAuth credentials, device IDs, camera URLs, raw captures и credentials. Не изменять протокол, native binaries, HA runtime, HomeAI transport или Gate call profile вне согласованного scope. Gate #400 остаётся отдельной задачей физической приёмки.

## 8. Feasibility и открытые вопросы

До реализации использовать уже собранные результаты испытаний PanelPRO/Fully Kiosk, не повторять доказанное без причины. Полный отчёт в текущем диалоге отсутствует: отдельные сообщения владельца о звуке и нажатии микрофона не являются доказательством полного end-to-end PASS.

Нужны факты: реальный viewport/DPR; H.264 VideoDecoder и декодирование фактического потока; аудиовывод и захват микрофона с разрешениями и пользовательским жестом; HTTPS и сохранение cookie после перезапуска; fullscreen, wake, foreground launch, возврат HomeHabit; поведение при background/sleep. Если essential capability недоступна, представить минимальные альтернативы владельцу до смены архитектуры. Не добавлять Android bridge или новый media transport спекулятивно.

## 9. Реализация и квалификация

Логические workstreams: feasibility/readback; pairing/session lifecycle; host adapter; адаптивная общая карточка; HA automation и конфигурация Fully Kiosk; тесты и документация. Это не обязательная последовательность ролей и не отдельные Developer-карточки. После закрытия существенных feasibility-вопросов — одна outcome-oriented CHANGE в Comelit Native Auto; Hermes выбирает маршрут, роли и Developer mode. Разрешить исследование и исправления связанных lifecycle/race/error paths в рамках цели. Не диктовать алгоритм или перечень редактируемых файлов.

Расширить существующие тесты без дублирования/ослабления: pairing expiry/replay/attempt limits, revoke/restart/refresh, cross-origin и неверная identity, allowlist, nonce/replay, concurrent refresh/action, active WSS/grants, reload/unload, stale state, competing viewers, cleanup/cancellation, Ring dedup и resize без media reopen. Проверить матрицу viewport и Telegram/HA Card regression. Synthetic PASS не является физическим доказательством.

Использовать base-owned `.dev/hermes-dev.yaml`, digest-pinned официальный VERIFY (miniapp, compileall, JS, offline-safety) и независимый Critic на одном immutable candidate, GitHub checks test/offline-safety/validate-hacs по effective policy. Сверить установленный Native Auto skill, AGENTS.md и runtime policy. Preliminary_verify допустим для диагностики, но не заменяет официальные проверки; не запускать candidate validation напрямую в Codex shell. Сохранить corrective lineage, STOP/HOLD и Publication HOLD. Не пересобирать native helper при неизменных inputs.

## 10. Критерии завершения и полномочия

Офлайн-квалификация: реализованы и документированы все согласованные функции, обязательные тесты PASS, нет blocking findings, exact BASE/TREE/candidate и evidence сохранены. Предоставить итог, PR/commit SHA, результаты VERIFY/Critic, publication status, ограничения и непроверенное. Публикация только по effective policy и отдельному разрешению на merge; данный документ не выдаёт такое разрешение.

Физическая приёмка — отдельный OPS после разрешения владельца: сопряжение, restart/refresh/revoke, ручной запуск, Ring wake/launch один раз, 480×480 без прокрутки, реальное видео, двусторонняя связь, mute/unmute, Answer/Hangup и terminal cleanup, возврат HomeHabit, конкуренция клиентов, регрессия Telegram и HA Card. Физические Door/Gate проверять только при явном разрешении. Установка через HACS, reload/restart HA и изменение Fully Kiosk/HomeHabit требуют отдельного разрешения. Не закрывать #422 только по offline PASS: нужны подтверждённые обязательные физические сценарии или явное решение владельца об остаточных ограничениях.

## 11. Решения, требующие уточнения при реализации

Конкретные сроки device credential и pairing, способ безопасного refresh с активным media, точные CSS breakpoints, штатный механизм возврата HomeHabit и фактические возможности Fully Kiosk определяются по evidence. Это проектные предложения, не утверждение о существующей реализации. Не изменять требования или архитектуру без владельца при существенном конфликте. Документ подготовлен без изменения кода, Issue #422 или HA.
