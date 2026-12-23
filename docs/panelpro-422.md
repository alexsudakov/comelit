# Comelit #422 — PanelPRO и адаптивный Mini App

**Техническое задание · 23.12.2026 · редакция 1.2**

Статус: концептуальный план для последующей реализации; базовая feasibility достаточна для начала repository-only разработки по отдельному разрешению; production HA→PanelPRO и deep sleep/reboot не квалифицированы. Документ не является разрешением на запуск CHANGE, merge, установку или физические испытания.

## 1. Цель и конечный результат

Подключить настенную панель PanelPRO к существующему Comelit Mini App без Telegram. Обеспечить ручной запуск из HomeHabit, автоматическое уведомление и открытие интерфейса при входящем вызове, просмотр видео, двустороннюю связь, явное управление Answer/Hangup, Door/Gate и возврат в HomeHabit. Реализовать единый адаптивный интерфейс для смартфонов, квадратных панелей, планшетов, ПК и HA Card.

PanelPRO имеет физический экран 480 × 480 пикселей (1:1). Целевой браузер — Fully Kiosk. Измерены DPR=1, CSS viewport 480×479; системное перекрытие может ограничивать видимую высоту до 431–432 px. Android 8.1, WebView 107.0.5304.105. См. раздел 12. Не считать физическое разрешение равным CSS viewport.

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

- На реальном PanelPRO в полноэкранном режиме (480×479 и консервативные 480×431/432 CSS px) все критические элементы разговора и Door/Gate доступны одновременно, без горизонтальной и вертикальной прокрутки основного экрана разговора. Полноэкранность без адресной строки обеспечивается штатной настройкой Fully Kiosk.
- Сенсорная область основных кнопок не менее 44×44 CSS px; не уменьшать её ради формального размещения. Если реальный viewport не позволяет выполнить критерии одновременно, представить владельцу измерения и варианты, а не скрывать элементы.
- Видео сохраняет исходные пропорции (contain), не растягивается и не обрезается ради заполнения экрана. Статус вызова, состояние микрофона и динамика, ошибки и недоступность действий читаемы; ошибки не перекрывают критические кнопки.
- Изменение размеров, ориентации, семантически неизменный state refresh не пересоздают активный viewer, не запускают новую media session и не прерывают звук. Не включать камеру при preload, thumbnail или автоматическом открытии страницы.
- Сохранить текущие функции и поведение Telegram и HA Card; адаптация не должна менять семантику Answer/Hangup или Door/Gate. Вкладка видеонаблюдения сохраняет существующие on-demand и fallback контракты.

### 5.3. Матрица размеров (CSS px)

320×568, 360×800, 390×844, 480×480, 480×479, 480×431, 480×432, 800×480, 768×1024, 1024×768, 1920×1080; дополнительно фактический viewport PanelPRO и узкий контейнер HA Card на широком экране. Проверить idle, ringing, answered, preview, surveillance, ошибку, недоступность media, resize и resume. Для маленьких экранов допустима разумная прокрутка некритического содержимого; не скрывать критические действия.

## 6. Ring, запуск и возврат

HA остаётся владельцем call state. Использовать `comelit_ring` и актуальный `sensor.comelit_call_state`, а не независимый детектор вызова. Существующий Ring → HomeAI → Telegram не изменять. Автоматизация HA через штатный механизм Fully Kiosk пробуждает экран, уведомляет и открывает Mini App один раз на подтверждённый Ring. Дедупликация уведомления по backend identity/event_id не превращает event_id в native call ID. Не запускать устаревший вызов после reconnect/restart; проверять актуальность состояния перед запуском. Не вводить новый сервис или постоянный polling daemon.

Автоматический запуск не означает Answer, открытие камеры, включение микрофона или Door/Gate. Пользователь явно инициирует эти действия. После подтверждённого завершения соответствующего вызова или явного выхода вернуть HomeHabit штатным способом; не закрывать интерфейс нового вызова из-за запоздалого события старого. При неопределённом Hangup показать предупреждение, не повторять команду; локальный выход не является доказательством remote release. Ручной просмотр в idle не должен автоматически завершаться из-за отсутствия вызова. Решение владельца 23.12: Fully Kiosk установлен только на PanelPRO; отдельную интеграцию Fully Kiosk Browser в HA не устанавливать. HA управляет панелью локальным REST через существующий rest_command либо узкий allowlisted серверный механизм. Секреты только на HA, ACL только для HA; не отдавать frontend, не публиковать в интернет. Независимый ограниченный рингтон не зависит от загрузки Mini App; остановка по подтверждённому Answer любого клиента, terminal/expiry или явному mute без Hangup. Не возобновлять звук завершённого вызова и не перезагружать активный viewer при повторном Ring. Обеспечить локальный выход в HomeHabit без сети. LAN foreground/return, звук и отсутствие permission modal подтверждены; обычный sleep→REST wake, уникальный URL и локальный выход подтверждены по ссылочному отчёту, указанному в разделе 13. HA→REST, token path, deep sleep/reboot и Launcher widget остаются на production квалификацию.

## 7. Media и физические действия: неизменяемые инварианты

- Persistent listener, call state и media lifecycle разделены. Не более одного upstream media owner, scoped ownership/generation, безопасный handoff и fail-closed при неоднозначности. Не допускать повторного comelit_ring для одного доказанного физического вызова.
- Сохранить абсолютный media cap 600 с, ограниченные warm leases (до 60 с там, где предусмотрено текущим контрактом), независимые recording/snapshot leases и cleanup. Закрытие viewer, EOF, STOP, таймер или exit0 не доказывают завершение вызова или remote release.
- Переиспользовать WebCodecs, существующий аудиотракт, Answer/Hangup и media fallback. Не расширять registry concurrency ради панели: при конкуренции Telegram/PanelPRO/HA Card применять существующий admission, безопасный отказ и понятный UI. Проверить, что закрытие одного viewer не освобождает чужого владельца.
- Door/Gate: одно явное нажатие, один принятый запрос, без retry; не заявлять физический эффект по HTTP success. Сохранить одноразовый nonce и существующие блокировки.
- Не раскрывать VIP token, OAuth credentials, device IDs, camera URLs, raw captures и credentials. Не изменять протокол, native binaries, HA runtime, HomeAI transport или Gate call profile вне согласованного scope. Gate #400 остаётся отдельной задачей физической приёмки.

## 8. Feasibility и открытые вопросы

Результаты проверки от 23.12.2026 приведены в разделе 12. Подтверждены viewport, synthetic hardware H.264, динамик, захват микрофона, fullscreen, HTTPS/basic WSS, ADB wake/launch/return, LAN REST foreground/return и независимый рингтон. Не повторять доказанное без причины. Дополнение (раздел 13): permission modal закрыт для Fully 62; обычный sleep→REST wake, уникальный URL и локальный выход отмечены PASS со ссылкой на отдельный отчёт, первичный отчёт здесь не приложен. Остались HA→REST, API token path, deep sleep/reboot и ручной Launcher widget. Реальный Comelit stream/duplex, pairing/refresh/revoke и media handoff — последующая приёмка. Не вводить Android bridge или новый транспорт спекулятивно.

## 9. Реализация и квалификация

Логические workstreams: feasibility/readback; pairing/session lifecycle; host adapter; адаптивная общая карточка; HA automation и конфигурация Fully Kiosk; тесты и документация. Это не обязательная последовательность ролей и не отдельные Developer-карточки. Базовая feasibility достаточна для начала repository-only реализации; остаточные production проверки не блокируют офлайн разработку, но блокируют итоговую физическую приёмку. По отдельному разрешению — одна outcome-oriented CHANGE в Comelit Native Auto; Hermes выбирает маршрут, роли и Developer mode. Разрешить исследование и исправления связанных lifecycle/race/error paths в рамках цели. Не диктовать алгоритм или перечень редактируемых файлов.

Расширить существующие тесты без дублирования/ослабления: pairing expiry/replay/attempt limits, revoke/restart/refresh, cross-origin и неверная identity, allowlist, nonce/replay, concurrent refresh/action, active WSS/grants, reload/unload, stale state, competing viewers, cleanup/cancellation, Ring dedup и resize без media reopen. Проверить матрицу viewport и Telegram/HA Card regression. Synthetic PASS не является физическим доказательством.

Использовать base-owned `.dev/hermes-dev.yaml`, digest-pinned официальный VERIFY (miniapp, compileall, JS, offline-safety) и независимый Critic на одном immutable candidate, GitHub checks test/offline-safety/validate-hacs по effective policy. Сверить установленный Native Auto skill, AGENTS.md и runtime policy. Preliminary_verify допустим для диагностики, но не заменяет официальные проверки; не запускать candidate validation напрямую в Codex shell. Сохранить corrective lineage, STOP/HOLD и Publication HOLD. Не пересобирать native helper при неизменных inputs.

## 10. Критерии завершения и полномочия

Офлайн-квалификация: реализованы и документированы все согласованные функции, обязательные тесты PASS, нет blocking findings, exact BASE/TREE/candidate и evidence сохранены. Предоставить итог, PR/commit SHA, результаты VERIFY/Critic, publication status, ограничения и непроверенное. Публикация только по effective policy и отдельному разрешению на merge; данный документ не выдаёт такое разрешение.

Физическая приёмка — отдельный OPS после разрешения владельца: сопряжение, restart/refresh/revoke, ручной запуск, Ring wake/launch один раз, 480×479 и 480×431/432 без прокрутки и перекрытия критических кнопок, независимый рингтон и его остановка, отсутствие permission modal, sleep/reboot, реальное видео, двусторонняя связь, mute/unmute, Answer/Hangup и terminal cleanup, возврат HomeHabit, конкуренция клиентов, регрессия Telegram и HA Card. Физические Door/Gate проверять только при явном разрешении. Установка через HACS, reload/restart HA и изменение Fully Kiosk/HomeHabit требуют отдельного разрешения. Не закрывать #422 только по offline PASS: нужны подтверждённые обязательные физические сценарии или явное решение владельца об остаточных ограничениях.

## 11. Решения, требующие уточнения при реализации

Конкретные сроки device credential и pairing, способ безопасного refresh с активным media, точные CSS breakpoints, штатный механизм возврата HomeHabit и фактические возможности Fully Kiosk определяются по evidence. Это проектные предложения, не утверждение о существующей реализации. Не изменять требования или архитектуру без владельца при существенном конфликте. Документ подготовлен без изменения кода, Issue #422 или HA.

## 12. Evidence: результаты проверки PanelPRO (23.12.2026)

Дата: 23.12.2026. Исторический отчёт первого этапа; актуальный статус и решения владельца в разделе 13. Статус на момент теста: feasibility частично подтверждена; управляющий путь Fully Kiosk из LAN и независимый рингтон подтверждены, остались sleep/permission UX и HA integration. Не является разрешением на CHANGE, merge, deploy или физические операции.

### 12.1. Подтверждённая конфигурация
- PanelPRO: Android 8.1.0, px30_evb, arm64, WebView 107.0.5304.105. Физический экран 480×480, density 160 dpi.
- Fully Kiosk Browser 62, штатный HomeHabit 39.3 (пакет `app.homehabit.view`). Fully работает отдельно, без блокировки Android и замены HomeHabit.
- Фактический HTML-тест с meta viewport width=device-width, initial-scale=1: innerWidth/innerHeight = 480×479, documentElement clientWidth/clientHeight = 480×479, visualViewport = 480×479 при scale=1, DPR=1, screen=480×480. В доступной Android области при проверке WebView видимая граница была [0,1]–[480,432], что оставляет 48 px снизу под системную навигацию/перекрытие. Не считать JS viewport гарантией полной видимости нижнего ряда.
- Требование к layout: проверить 480×479 и консервативный вариант 480×431/432, включая нижние кнопки Door/Gate. Повторно измерить после окончательной конфигурации immersive mode; видимость и нажатие критических кнопок проверить физически. Не уменьшать touch targets ниже 44 CSS px.
- H.264 WebCodecs: аппаратный режим synthetic PASS (2/2 декодированных кадра, ненулевое изображение, 557 цветов); software-only режим не подтверждён. Не заменять текущий транспорт. Реальный Comelit H.264 profile/stream, latency, длительная работа, аудио full-duplex и управление вызовом — только в отдельной физической приёмке.
- Динамик: подтверждено пользователем. Микрофон: живой сигнал RMS=0.2501 в Fully после включения Enable Microphone Access (PLUS) и разрешения Android; тест с явным пользовательским жестом. Аудиозапись не сохранялась.
- Fullscreen без адресной строки: PASS. ADB: сон OFF → wake ON → запуск Fully → возврат в HomeHabit PASS. `am start -W` ранее зависал в ожидании несмотря на фактическое открытие; не использовать как критерий успеха. ADB только диагностика, не production dependency.

### 12.2. HTTPS/WSS
В настройках HA подтверждён уже настроенный внешний HTTPS origin. С  PanelPRO/Fully Kiosk он открыл страницу входа HA без отображения предупреждения. Пробный WebSocket на `wss://<configured-ha-host>/api/websocket` из отдельной локальной диагностической страницы: OPEN, ответ `auth_required`; токен не отправлялся, соединение закрыто. Это подтверждает доступность TLS/WebSocket к HA через существующий reverse proxy, но не прохождение авторизации Comelit или media WSS. Локальный HTTP origin не годится для безопасного browser credential и mic.
- Использовать один постоянный HTTPS origin для page/API/WSS; не включать игнорирование TLS-ошибок и не добавлять публичные маршруты без необходимости. Предпочтителен существующий origin, при необходимости устойчивый локальный DNS/TLS (без обхода проверки сертификата). Не записывать персональные адреса, токены, device credentials в публичную документацию.
- Проверить при физической приёмке: wall-panel page без Telegram initData; session cookie Secure/HttpOnly/SameSite и успешный refresh при фоне, уничтожении процесса, перезагрузке панели и HA; revoke, ошибка TLS, отсутствие сети. Не путать открытие HA login с рабочим wall-panel authentication.
- Действующий Mini App по прямой HTTPS-ссылке не дал видимого интерфейса в пробе без Telegram; это не является ни подтверждением загрузки приложения, ни основанием менять media transport.

### 12.3. HA → Fully Kiosk: результаты разрешённого локального теста
Владелец отдельно разрешил временно включить Remote Administration. Настроен случайный тестовый пароль и IP allowlist только для ноутбука; Fully Cloud не включался. Проверялся REST непосредственно из LAN ноутбука, **не вызовы интеграции HA**, и не использовались физический звонок, Answer, Door/Gate. Операции запускались сетевыми запросами, ADB использовался для наблюдения.

| Сценарий | Результат |
|---|---|
| REST `?cmd=getDeviceInfo` с паролем | PASS, HTTP 200 и состояние экрана |
| `startApplication` для HomeHabit | PASS, фактическое приложение foreground |
| `toForeground` из HomeHabit | PASS, фактический foreground FullyActivity |
| `loadUrl` локальной тестовой страницы | HTTP 200, OK; страница видна после отмены диалога дополнительных разрешений. Не доказано открытие отличного от Start URL адреса. |
| Возврат `startApplication` HomeHabit | PASS, фактический foreground |
| `playSound` со встроенной короткой мелодией Android, loop=true, 7 с; затем `stopSound` | PASS, оба API OK, владелец физически подтвердил слышимый звук. Звук воспроизводился из HomeHabit, не через WebAudio. |
| `screenOn` | HTTP 200/OK при уже включённом экране; пробуждение спящего устройства посредством REST не доказано. |
| `screenOff` | Error, экран остался Awake. Не требуется для запуска звонка; для отдельного теста подготовить sleep физически или ADB, затем запрос screenOn по LAN. |

Установленный Fully при возврате на передний план показывал диалог дополнительных разрешений Remote Administration; требовал, в частности, device administrator, prevent device from sleep, overlay, usage data, modify system settings и install APK. Такие права нельзя выдавать пакетом без обоснования. Диалог отменён; это отдельный acceptance blocker для автоматического UX без ручных действий. Исследовать минимально необходимую конфигурацию, включая возможность не показывать диалог после осознанного отказа от ненужных прав. Не делать Fully device owner или Kiosk lock. После теста мастер Remote Administration и Local Network выключены, порт 2323 недоступен, HomeHabit foreground. В настройках остались неактивные случайный тестовый пароль и IP allowlist; при production setup заменить пароль/credential и ограничить HA.

**Историческая рекомендация (отменена владельцем, не реализовывать)**: штатная интеграция [Fully Kiosk Browser](https://www.home-assistant.io/integrations/fully_kiosk/) в HA; использовать screen switch, `fully_kiosk.start_application`, `fully_kiosk.load_url` и поддерживаемый механизм звука. Поддержку каждого действия проверять на установленной HA и Fully. При необходимости локальный [REST API Fully (PLUS)](https://www.fully-kiosk.com/docs/en/api/rest) только из HA; секреты не отдавать frontend, интерфейс не публиковать в интернет. IP панели закрепить, ACL ограничить HA. PLUS необходим для Remote Admin и mic; лицензия пока не приобретена, работает пробный режим с водяным знаком.

**Остаточные preflight/OPS на момент первого теста (актуализация в разделе 13):** синтетический sleep OFF → screenOn с фактическим readback; foreground/loadURL уникальной диагностической страницы, без permission modal; повтор после reboot и длительного сна; ручной запуск из HomeHabit; проверить вызовы непосредственно из HA. Если штатный путь неприменим, это блокер для автоматического открытия; согласовать альтернативу отдельно, не вводить ADB-демон или Android bridge заранее.

### 12.4. Дополнение к lifecycle и критериям
- Ring: HA authoritative call state и comelit_ring; один запуск и ограниченный звук на действительный event_id. Перепроверять актуальность до запуска. Не создавать физический звонок тестовым событием.
- Рингтон останавливается по подтверждённому Answer из любого клиента, terminal/expiry, явному отказу пользователя (если это UI-only mute, не путать с Hangup). Прерывание/повторное событие не возобновляет звук для завершённого вызова.
- Не перезагружать уже открытый активный viewer по повторному Ring, resize, resume. При недоступности HA/сети или сессии отображать понятный статус; отключать команды с неизвестным outcome; не пытаться повторить Door/Answer/Hangup. Должен быть ручной выход в HomeHabit без необходимости успешного сетевого запроса: штатный Android back/home или проверенная локальная интеграция, без выдачи Remote Admin credential frontend.
- Возврат после terminal только если интерфейс относится к завершённому вызову; не закрывать ручной idle preview или новый вызов. Сетевой сбой не доказывает remote release. Сбой Mini App не должен лишать панель независимого звукового уведомления.
- Домашняя панель после reboot: HomeHabit доступен владельцу, Fully доступен для внешней команды и сохраняет paired session (кроме отзыва). Целевые значения задержек ring-to-sound, ring-to-screen и terminal-to-return определить по реальным измерениям; зафиксировать median/max, ошибки и результат.
- Не изменять Mini App/Comelit, HomeAI Telegram, native viewer и HA конфигурацию в feasibility. Readback на конец текущей проверки: HomeHabit foreground, экран Awake, временные диагностические файлы удалены; Remote Administration и Local Network выключены, TCP 2323 закрыт. 

### 12.5. Gate для перехода к разработке
PASS: viewport измерен, тестовый аппаратный H.264, выход звука и захват микрофона подтверждены, HTTPS и базовый WSS доступны, ручное пробуждение/запуск/возврат через ADB подтверждены.
PASS дополнительно: REST из LAN, переключение HomeHabit ↔ Fully, независимый слышимый рингтон.
Исторический HOLD (актуализация в разделе 13): пробуждение из фактического sleep именно по LAN, отсутствие диалогов дополнительных разрешений, отдельное открытие URL и запуск через HA; deep sleep/reboot не квалифицированы.
DEFER TO IMPLEMENTATION/OPS: новая pairing/session cookie после рестарта (функция ещё не создана), реальный Comelit поток и duplex, handoff между клиентами, physical Door/Gate, фактическое взаимодействие с HA service automation, физический звонок. Не требовать повторения уже пройденных synthetic тестов без причины. Не закрывать #422 по этому supplement.

## 13. Evidence: устранение permission modal и решение владельца (23.12.2026)

Дата: 23.12.2026. Дополнение к [ТЗ](https://github.com/alexsudakov/comelit/blob/main/docs/panelpro-422.md) и отчёту дополнительной квалификации PanelPRO. Только evidence; не разрешение на CHANGE, merge, deploy или физические операции.

### 13.1. Решение
В Fully Kiosk Browser 62 появилась штатная настройка **Settings → Other Settings → Denied Permissions** (источник: [история версий Fully](https://www.fully-kiosk.com/docs/en/features/version-history), пункт Set Permissions to Deny). В опубликованном APK v62 подтверждён параметр `deniedPermissions`, описание: выбор разрешений, которые приложение не должно запрашивать повторно.

На реальном PanelPRO сохранены запреты:
- Device Administrator, Device Administrator (2);
- Camera Access, Coarse Location Access, Fine Location Access, Phone State Access;
- Display Over Other Apps, Modify System Settings, Usage Data Access, Change Do Not Disturb Mode, Install Apps from APK Files;
- Prevent Device from Sleep, Access Notifications, Manage Phone Calls, Disable Permission Auto-Revoke.

Микрофон (Microphone Access), штатные Read/Write Device Storage не запрещены: они уже использовались в предыдущих тестах. Не включать Get All Runtime Permissions. Не использовать device owner, kiosk lockdown, широкое JS Interface или автоматическое получение root. Настройка Denied Permissions сохранена на устройстве. После завершения настройки потребовался единоразовый **перезапуск процесса Fully**: до перезапуска при включённых переключателях мастер/LAN не слушался порт; после force-stop/start штатный REST заработал. Это не перезагрузка Android или HA.

### 13.2. Проверки и результаты
Временный Remote Admin снова настроен с случайным тестовым паролем и IP-фильтром только для ноутбука, без Fully Cloud, без HA config changes и без физического вызова.

| Сценарий | Результат |
|---|---|
| Сохранение Denied Permissions | PASS: при повторном открытии настройки Device Administrator/2, Camera, Coarse Location отмечены, Microphone и Read/Write Storage не отмечены |
| Выход из Remote Administration Settings | Permission modal отсутствует; REST до перезапуска не доступен |
| Перезапуск только процесса Fully | PASS: permission modal отсутствует; после запуска TCP 2323 слушается; authenticated getDeviceInfo HTTP 200 |
| Первый LAN toForeground из HomeHabit | PASS: HTTP 200/status OK, FullyActivity foreground, permission modal отсутствует |
| Возврат HomeHabit | PASS: HTTP 200/status OK, HomeHabit foreground |
| Второй LAN toForeground из HomeHabit | PASS: HTTP 200/status OK, permission modal отсутствует |
| Минимальные права (readback package manager) | RECORD_AUDIO granted=true; из ранее проблемных CAMERA, COARSE/FINE LOCATION, READ_PHONE_STATE ни одно не granted |
| Завершение теста | PASS: temporary password очищен, мастер Remote Admin OFF, Local Network OFF, TCP 2323 недоступен, HomeHabit foreground, временный XML и копия APK удалены |

**Итог:** прежний blocker unattended foreground (permission modal) закрыт для проверенного сценария на установленной версии Fully 62. Настройка сохраняется, процесс перезапущен, два последовательных сетевых запуска прошли без ручной отмены окна. Не считать этим доказанными полноценный reboot Android, глубокий/длительный сон, физический Ring, Comelit pairing/stream/duplex. Обычный sleep → REST wake, уникальный URL и локальный выход ранее подтверждены в отдельном отчёте; повторно с данным deny-list длительный сон не тестировался.

### 13.3. Уточнения для редакции ТЗ
- Решение владельца от 23.12: отдельная интеграция Fully Kiosk Browser в HA **не нужна и не должна устанавливаться**. Fully установлен только на PanelPRO. HA управляет устройством через локальный REST существующим `rest_command` или узким allowlisted серверным механизмом. Секреты остаются на HA, не в браузере или Git; API token версии 62 и вызов непосредственно из HA квалифицировать при production настройке. 
- Разделы 6/8/12: закрыть HOLD обычного sleep→wake, загрузки уникального URL и permission modal. Оставить deep sleep/reboot, HA→PanelPRO REST, token path, ручной Launcher widget и production pairing/stream/duplex на последующую квалификацию.
- Для production после включения Remote Admin, фиксации ACL только для HA и настройки Denied Permissions обязательно перезапустить Fully и проверить фактическую доступность REST, отсутствие модального окна и runtime grants. Не покупать PLUS, не устанавливать компоненты HA и не оставлять Remote Admin доступным до согласованного production этапа.
- Если в будущем при длительном sleep понадобится исключение из Android battery optimization, разрешать только отдельно обоснованное конкретное право (Prevent Device from Sleep), не весь пакет. Остальные ненужные разрешения оставить запрещёнными.

### 13.4. Актуальный план реализации

1. Repository-only CHANGE после отдельного разрешения: pairing/session/revoke, общий host adapter, адаптивная карточка, Ring lifecycle и HA REST automation с узким набором действий; без установки Fully Kiosk integration в HA.
2. Offline qualification: существующие тесты, официальный VERIFY и независимый Critic на одном frozen candidate; публикация по effective policy и отдельному разрешению.
3. Отдельный production OPS: ACL только HA, секреты на HA, Denied Permissions, перезапуск процесса Fully, REST readback и token path, Launcher widget, deep sleep/reboot. PLUS не покупать без разрешения. Проверить минимальные runtime grants.
4. Физическая приёмка: pairing, реальный Ring, видео/duplex, terminal/return, конкуренция клиентов и регрессии; Door/Gate только отдельно разрешённо. Остаточные production вопросы не считать PASS до проверки. Issue закрывать только после приёмки.
