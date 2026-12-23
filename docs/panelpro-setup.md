# PanelPRO в Comelit Mini App

## Доступ панели

Используйте один HTTPS origin для страницы, API и WSS. В настройках Comelit в HA включите PanelPRO и сохраните. Снова откройте настройки, выберите показ одноразового кода и введите восемь цифр на странице `/api/comelit/miniapp?host=panel`. Код живёт пять минут, допускает пять попыток и потребляется атомарно. Успешное сопряжение заменяет credential предыдущей панели. Закройте экран кода через «Отправить». Изменения остальных настроек сохраняйте отдельно.

В HA Store хранится хеш случайного credential. Браузер держит credential до года в cookie Secure, HttpOnly, SameSite=Strict, с областью только `/api/comelit/miniapp/panel/session`. Рабочая cookie с теми же флагами действует 900 секунд. Повторный refresh в пределах срока использует текущую сессию и её nonce. HA выдаёт новую сессию по действующему credential после истечения срока или рестарта. Сроки уже выданных grants и активных WSS сохраняются. Открытие нового viewer зависит от действующих правил admission и абсолютного лимита медиа.

Для отзыва сохраните опцию **Revoke PanelPRO access** или выключите PanelPRO. Поколение в настройках HA меняется, поэтому включение панели снова требует нового кода. HTTP-запросы проверяют права при входе, а длинные запросы панели перепроверяются раз в секунду и завершаются со штатным освобождением viewer. Уже принятая физическая команда может завершиться после отзыва. Тёплая аренда после явного переключения вкладки остаётся ограничена существующим таймером. UI при отказе refresh уничтожает оба вида viewer и предлагает новое сопряжение.

## Настройка после отдельного разрешения

1. Назначьте панели постоянный LAN-адрес. В Fully Kiosk 62 настройте fullscreen и стабильный HTTPS Start URL с `?host=panel`. Для ручного входа назначьте Launcher widget в HomeHabit на Fully с этой страницей. Проверьте native Android Back/Home и локальную кнопку «В HomeHabit» с отключённой сетью. Кнопка завершает локальный просмотр и передаёт Android intent для пакета `app.homehabit.view`. Доступность intent зависит от Fully и Android, жесты Back/Home доступны отдельно.
2. Согласуйте включение локальной Remote Administration и ограничьте доступ IP-фильтром Fully и сетевым ACL до HA. Не публикуйте порт 2323 и не подключайте Fully Cloud или отдельную HA-интеграцию. Если локальный REST идёт без TLS, изолируйте его сетевой сегмент. Используйте секрет только на HA и не выводите команды или ответы в общие логи.
3. В **Settings → Other Settings → Denied Permissions** сохраните список из ТЗ §13.1. Оставьте разрешённый микрофон для явного пользовательского действия. Не включайте Get All Runtime Permissions, device owner, kiosk lockdown или JS Interface. Перезапустите только процесс Fully после смены настроек и проверьте REST readback, runtime grants и отсутствие permission modal.
4. Подключите пример [пакета HA](../examples/home-assistant/packages/comelit_panelpro.yaml). Сначала проверьте на установленной версии Fully авторизацию заголовком, поле `currentPage` в ответе `getDeviceInfo` и `status: OK` в ответах `loadUrl` и `toForeground`. Поддержка этого пути из HA, включая вариант с API token, требует production-квалификации. При несовместимости сохраните автоматизацию выключенной до согласования поддерживаемой авторизации вне URL.

Шаблон ключей `secrets.yaml`. URL содержат команды и параметры. Замените заголовок и формат значения в `comelit_panel_auth_headers` на подтверждённый для Fully API token. Пример Bearer показывает структуру HA secrets. Способ передачи токена установленной версией Fully должен быть квалифицирован отдельно.

```yaml
comelit_panel_page: "https://ha.example.invalid/api/comelit/miniapp?host=panel"
comelit_panel_auth_headers:
  Authorization: "Bearer <TOKEN>"
comelit_panel_wake_url: "http://panel.example.invalid:2323/?cmd=screenOn&type=json"
comelit_panel_inspect_url: "http://panel.example.invalid:2323/?cmd=getDeviceInfo&type=json"
comelit_panel_load_url: "http://panel.example.invalid:2323/?cmd=loadUrl&type=json&url=https%3A%2F%2Fha.example.invalid%2Fapi%2Fcomelit%2Fminiapp%3Fhost%3Dpanel%26auto%3D1"
comelit_panel_foreground_url: "http://panel.example.invalid:2323/?cmd=toForeground&type=json"
comelit_panel_home_url: "http://panel.example.invalid:2323/?cmd=startApplication&type=json&package=app.homehabit.view"
comelit_panel_play_url: "http://panel.example.invalid:2323/?cmd=playSound&type=json&url=<ENCODED_SHORT_LOCAL_SOUND_URI>&loop=false"
comelit_panel_silence_url: "http://panel.example.invalid:2323/?cmd=stopSound&type=json"
```

Выберите короткий локальный звук с известной длительностью. HA последовательно обрабатывает события, дедуплицирует попытки по `event_id` и проверяет актуальность Ring перед показом. Fully воспроизводит звук независимо от браузера. Подтверждённый Answer, terminal и кнопка отключения звука останавливают рингтон через HA. По истечении длительности локального файла звук останавливается сам, в том числе при сбое REST stop. Mute можно повторить вручную после ошибки запроса Mini App. Он отправляет только запрос на остановку рингтона.

Если Fully уже хранит страницу Mini App, HA поднимает её без перезагрузки. После ответа `toForeground` с HTTP 200 и `status: OK` HA запоминает `event_id` показа до его завершения или перезапуска HA. На подтверждённом переходе соответствующего вызова в idle HA однократно возвращает HomeHabit, если Fully всё ещё хранит страницу Mini App и переход в idle всё ещё актуален после REST readback. Это работает для `?host=panel` и `?host=panel&auto=1`. Ручное открытие само по себе не даёт права на автоматический возврат. При сбое REST автоматизация не повторяет попытку, доступен локальный выход.

После кнопки «В HomeHabit» сохранённая страница при следующем показе заново проверяет cookie панели, читает состояние и восстанавливает карточку. Следующий показ также позволяет повторить запуск после временной ошибки связи при первой загрузке. Камера, микрофон, ответ и открытие двери требуют отдельного действия пользователя. При неопределённом Hangup UI оставляет предупреждение. Явный выход завершает локальное отображение без утверждения о состоянии вызова на домофоне.

## Приёмка

Матрица CSS px из ТЗ §5.3 включает 320×568, 360×800, 390×844, 480×480, 480×479, 480×431, 480×432, 800×480, 768×1024, 1024×768, 1920×1080 и узкий контейнер HA Card. На каждом размере проверьте idle, Ring, разговор, предпросмотр, наблюдение, ошибку и отсутствие источника. Повторите при смене ориентации и после выхода из фона. Сценарий WebCodecs в GitHub CI измеряет отрисованную геометрию в Chromium, включая Shadow DOM, зоны нажатия от 44×44 CSS px, перекрытия и прокрутку на квадратных размерах. Сценарий также проверяет `contain`, сохранение viewer и WSS при resize, эквивалентном refresh и resume. Размеры в Fully Kiosk и Android-перекрытия измеряются на самой панели.

После отдельного разрешения остаются production pairing/refresh/revoke, HA→Fully REST и token path, глубокий сон и reboot, Launcher widget и локальный выход, реальный входящий Ring, Comelit video/duplex, terminal/return, конкуренция Telegram/PanelPRO/HA Card, физические Door/Gate. Synthetic H.264, LAN REST и ordinary sleep из ТЗ описывают только проверенные сценарии тех проб. Они не подтверждают рабочую production конфигурацию.

Для проверки автоматизации последовательно проверьте Ring при другой странице Fully, затем на сохранённых `?host=panel` и `?host=panel&auto=1`. Для каждого успешного показа ожидается один возврат по terminal этого вызова. Повторный Ring того же вызова не перезагружает страницу и не запускает звук снова. Проверьте ручной idle-просмотр после предыдущего возврата и запоздалый terminal после начала следующего вызова. В обоих случаях автоматического возврата быть не должно. При недоступности REST или ответе foreground без `status: OK` проверьте отсутствие повторной доставки Ring и возврата по этой попытке.
