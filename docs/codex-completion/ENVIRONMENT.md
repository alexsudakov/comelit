# Среда и способ доступа

Владелец сообщил: локальному Codex уже доступен GitHub; доступы к HA, CT122 и CT120 может предоставить через web-консоль. Не предполагаем наличие SSH, API, browser automation или возможности прямого upload на host. Проверить фактические инструменты локального Codex и доступность нужной консоли; если управление браузером недоступно, владелец запускает подготовленные команды вручную и возвращает безопасный вывод.

| Среда | Назначение | Начальные права |
|---|---|---|
| Компьютер владельца | Codex, clone, branch, offline development, local tools | Рабочая копия и GitHub в согласованном scope |
| GitHub alexsudakov/comelit | Public source, history, docs, CI, PR | Existing auth; не выводить токен |
| GitHub alexsudakov/hermes-dev-v2 | Контракт и инструменты квалификации | Read-only для Comelit |
| CT120 | Frozen PCAP, DEX/native research, offline tooling, builds | Сначала read-only inventory; isolated build/test после разрешения |
| CT122 | Hermes, historical worktrees, Test A/RCA evidence, supported build/VERIFY | Сначала read-only; не вмешиваться в active runs |
| HAOS | Единственный production runtime, entities/logs, HACS | Read-only diagnostics; OPS отдельно |

Конкретные console URLs, login, локальные пути, secrets владелец передаёт отдельно. Известные названия для локатора: checkout comelit, Test A bundle p128_testA, CT120 comelit-static/comelit-artifacts/comelit-door-diag-repo. Проверить существование и актуальные абсолютные пути в консоли; не публиковать частные сетевые адреса и идентификаторы. Не читать секретные файлы wholesale. Если владелец авторизует доступ к raw capture, анализировать на контролируемой машине, в LLM передавать только redacted derived evidence.

## Скрипты для web-консолей
- Явно указывать целевую среду (HAOS, CT120, CT122 или Proxmox host, если отдельно предоставлен), пользователя, purpose и side effects. Не предполагать, что терминал HAOS равен host shell.
- Давать одну завершённую copy/paste команду или полный self-contained script. Для длинного script предпочтительно fetch из проверенной GitHub ветки/точного commit, verify SHA256, показать команду запуска; не предполагать upload на Proxmox.
- Не вставлять credentials в скрипт, argv, URL, shell history, prompt. Не включать set -x. Временные файлы с restrictive permissions; вывод только необходимый, bounded/redacted. Не печатать env, config entry, raw logs, payload.
- Bash: корректные quoted heredocs, set -euo pipefail там, где это соответствует логике; явные ошибки и EXIT_CODE, проверка prerequisite и identity, без опасных glob/delete/kill/retry. Python heredoc проверять на синтаксис в безопасной среде. Не выдавать команду с незаполненным критичным значением как ready-to-run.
- Read-only diagnostics не должны менять config, checkout, Kanban state, reservation или вызывать live protocol; проверять, что выбранная команда действительно read-only. Не запускать status API, если он инициирует refresh/operations.
- Отчёт: точный UTC, environment identity, checks, result, bounded failure reason. При большом отчёте собрать целевой extracted summary, не требовать десятки ручных страниц.

## Сборка и проверка
На P128 используется safety-poc/research/media/v1/build_p128_unified_transport.sh, P128_BUILD_INFO.txt и P128_BUILD_PROVENANCE.txt. Проверить recipe, pinned base/transform, Alpine image/dependency manifests, architecture, interpreter и bundled libs; не собирать произвольным desktop compiler вместо штатной среды. Не изменять frozen prior transforms без обоснованной lineage. На Windows использовать поддерживаемую изолированную Linux build среду или разрешённую консоль; не предполагать WSL/Docker доступность.

Проверка Hermes runtime: свежий [общий контракт](https://github.com/alexsudakov/hermes-dev-v2/blob/main/docs/project-instructions-general.md), deployed SHA/service pins, installed skill, effective project board/target/publication state, active runs/worktrees. Смена владельца разработки не означает остановку общего gateway, изменение других проектов или снятие HOLD. Не использовать credentials Hermes из локального Codex.
