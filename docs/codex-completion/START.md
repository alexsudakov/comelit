# Стартовая команда локальному Codex

Открой локальную рабочую копию alexsudakov/comelit. Получи эту папку с GitHub (если PR ещё не merged, прочитай файлы на его точном branch/commit, но не используй документационный branch как production BASE). В новой сессии передай следующий prompt:

> Прочитай docs/codex-completion/README.md и все указанные там документы, особенно AGENTS.md, PROJECT_SPEC.md, CURRENT_STATE.md, ACCEPTANCE.md и AUTHORIZATION.md. Это единая программа завершения Comelit, не только P129. Используй уже доступный GitHub, свежий main и текущие docs/code/tests/evidence. Сначала выполни read-only preflight: проверь идентичность GitHub, незавершённые PR/Issues, текущий Hermes P129 и отсутствие конфликтующей работы, доступность CT120/CT122/HA через предоставляемые владельцем web-консоли. Не предполагай SSH или browser automation. Если прямой доступ невозможен, дай владельцу компактную самодостаточную команду для нужной консоли.
>
> Определи карту оставшихся материальных дефектов и acceptance gaps. Приоритет — P128 Test A / P129, затем полный функциональный цикл по ACCEPTANCE. Не повторяй исследование ранее доказанного. После подтверждённой передачи владения и согласования способа независимой квалификации самостоятельно исследуй, реализуй, тестируй и исправляй в пределах согласованного repository-only scope. Не останавливайся на промежуточной реализации или каждом локальном тесте. Не расширяй архитектуру и полномочия.
>
> Веди локальные PROGRESS.md, DECISIONS.md, NEXT.md. Используй точные SHA и ссылки на evidence, не копируй историю. По каждому этапу сохраняй reproducible checks, candidate identity и остаточные ограничения. Доведи каждый функциональный milestone до независимой offline qualification и разрешённой публикации PR; merge и deployment только в рамках отдельной авторизации. Затем согласуй bounded physical acceptance, анализируй результат и продолжай до завершения матрицы. Не выдавай offline PASS за live PASS. Если требуется owner decision, верни конкретный вопрос, варианты, риск и рекомендуемый путь. Не выполняй production actions без разрешения.
>
> Начни с read-only отчёта PRECHECK: actual BASE, current installed version, Hermes active/HOLD/publication status, available tooling/console, first work package, qualification route proposal, blockers. Не создавай конкурирующую CHANGE и не выполняй live actions.

## Продолжение после нового контекста
Прочитай актуальный local PROGRESS/DECISIONS/NEXT, свежий git status/refs и relevant evidence; восстанови exact candidate и pending approvals. Не считать previous plan authority для нового live test. Не перезапускай уже выполненные tests без изменения inputs или сомнения в evidence.
