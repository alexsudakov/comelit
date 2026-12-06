# Полномочия и запреты

Этот публичный документ — предлагаемая рабочая рамка передачи проекта, не credential и не разрешение обходить действующие ограничения. Владелец согласовал подготовку пакета. Фактический переход от Hermes к локальному исполнителю, независимая квалификация и конкретные production действия требуют явного определения при запуске. P129 ранее согласован repository-only до QUALIFIED_PR, merge отдельно.

| Действие | Предел |
|---|---|
| Read-only GitHub, docs/code/test/evidence analysis | Разрешено в рамках Comelit |
| Fresh read-only HA/CT120/CT122 diagnostics | В пределах предоставленного доступа и безопасного вывода |
| Local checkout/feature branch, offline edits/tests/build | После подтверждённой передачи владения, в согласованном scope |
| Repository PR publication | В пределах owner authority и effective policy, после обязательной квалификации |
| Merge | Отдельное явное решение, не по умолчанию |
| HACS release/deployment/reload/restart | Только отдельная конкретная OPS авторизация |
| Production reservation removal/recovery | Отдельная авторизация после оценки remote ownership |
| Physical Ring/Camera, new live protocol TX/capture | Отдельное разрешение с exact version, scope, attempt/time budget и abort criteria |
| Door/Gate | Отдельная явная физическая авторизация, one-shot, no retry |
| Credentials, tokens, private identifiers | Не раскрывать; замена/доступ к секретам только отдельно |
| Hermes infrastructure, other projects, upstream | Не изменять |

Не считать наличие web-консоли или GitHub credentials разрешением на все доступные действия. Не переносить старые live approvals, не менять credentials, не вмешиваться в работающую media session. Не выполнять shell команды, изменяющие HA, под видом read-only. Не создавать новых Telegram тем.

## Передача исполнения
1. Владелец подтверждает, что локальный Codex становится основным исполнителем конкретного Comelit scope. Проверить Hermes board, active runs, worktrees, pending publication и P129 status. Не менять их в рамках read-only проверки. Не начинать конкурирующую CHANGE.
2. Если есть active/held candidate, владелец отдельно решает его disposition; сохранить lineage, STOP/HOLD, результаты, незакоммиченные правки. Не создавать новую ветку для обхода corrective cap.
3. Согласовать локальный independent qualification route до принятия кандидата; штатные Hermes gates применяются к Hermes-managed candidates. Не выдавать самостоятельную проверку за native receipt.
4. После передачи действовать автономно в пределах scope. Эскалировать существенную смену архитектуры/требований, невозможность доказать release, необходимый live test/deploy, protected publication или real blocker. Обычные edits/tests не требуют повторного согласования.

## Secrets и public Git
Не коммитить VIP/OAuth tokens, API keys, Telegram initData, raw device identifiers, camera URLs, proprietary APK/DEX/native и raw captures. Не передавать их LLM/Telegram/логи. Использовать существующие безопасные credential stores и HA config. Публиковать только проверенные sanitized derived evidence; не раскрывать приватные console URLs или внутренние адреса. Независимую проверку и авторизацию не фабриковать.
