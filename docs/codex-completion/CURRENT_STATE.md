# Точка продолжения

## Current 2026-12-16 update

Main `0b8ff6b7035579c7e59b49c8cdcb90aad0eeb94e`, installed b48 matches 74/74 per owner-forwarded Hermes report. [B48 physical acceptance](B48_PHYSICAL_ACCEPTANCE.md) passed for tested scope; documented limitations remain. Owner directed immediate final acceptance and stable 1.7.32 release without additional soak. Qualification, release and installation must be tracked separately. The historical checkpoint below is not current operational authority.

## Historical 2026-12-06 checkpoint

> Исторический checkpoint P129/b26 ниже сохранён для provenance. Его запрет на generation-based local reservation recovery заменён согласованным контрактом P135 в PROJECT_SPEC.md и ACCEPTANCE.md. Этот документ не подтверждает текущий deployment или квалификацию нового кандидата.

## Идентичность
Проверено через GitHub: main = 522a1d1c38d7d2f6e59b925bab39009103725ec0, tree = 65595267e74b8e706f1de83eccf5d656a25fa864. [P128 #366](https://github.com/alexsudakov/comelit/pull/366) merged, exact publication commit e6565438bb88d2a3d373d4f0c13feca5c4add426; merge 1e4ef9d78c0192834a0a08d152de37a6cf745d04, qualified tree 029a41f082e639cf75151d1455f51d93276a4fa7. Операторские отчёты: reproducible build A/B, native harness, VERIFY-2 8/8 и Critic-2 PASS. [Release #367](https://github.com/alexsudakov/comelit/pull/367) merged, изменил только manifest 1.7.32b25→1.7.32b26; GitHub checks/package PASS, native release-only VERIFY r327/r328 technical HOLD сохранены, owner-authorized one-time release-only acceptance. Не заявлять native PASS релизного дерева.

HA установлена 1.7.32b26 по последнему owner-forwarded RCA: installed content соответствует 522a1d1c, 74/74 reported; native/comelit-v4 SHA256 3c8310cd24f111b9d22b43d7a6200d7d10ac2e354664323ef5d37501fff30061. [BUILD_INFO](../../safety-poc/research/media/v1/P128_BUILD_INFO.txt) и provenance — первичные источники сборки. Старый deployed-sha marker не авторитетен. README stable release 1.7.31 не означает, что именно она установлена.

P127 исторический incomplete/HOLD, не возобновлять. P128 offline PASS, physical FAIL. P129 сформулирован как CHANGE с результатом QUALIFIED_PR, merge отдельно. Неизвестно, был ли реально запущен Hermes P129: проверить перед переходом к локальному Codex.

## P128 физический Test A и RCA
Источник — переданный владельцем отчёт Hermes 2026-12-06; первичный evidence bundle p128_testA на CT122 доступен оператору, не опубликован здесь. UTC:
- 18:25:30.016 viewer open; 18:25:30.111 reservation создан.
- 18:25:31.267 first RTP; 18:25:31.830 first_binary.
- 18:25:41.851 client_close; 518 RTP packets, 265 units, 5 keyframes, 0 errors.
- 18:25:41.9187 last RTP; 18:25:41.949 native_exit:6, PSEUDOTCP_NOTIFY_PACKET, LISTENER_READY, terminal PseudoTCP open=true, intentional_stop=false.
- Native process exit → runtime owner.finish(released=False) → async_stop_preview False до 16 s timeout → media_teardown_not_confirmed → media_phase=error; 18:25:46.929 session_close, normal client_close summary.
- Reconnect #1 отказал на STARTUP: PSEUDOTCP_CLOSED / error 110; 18:26:37.956 listener READY. Камера остаётся unavailable. После последующей штатной ротации последняя read-only проверка 19:26:46Z: listener ready, reconnect_count=4, consecutive_failures=0, call idle, media owners 0, persistent reservation присутствует, switch error.
- Tests B/C NOT RUN; физические Ring и повторное открытие не проверены в P128.

ROOT_CAUSE=PARTIAL. Не доказано, какой inbound packet libnice 0.1.22 отверг, был ли конкретный RELEASE отправлен и вызвал ли он отказ, соответствует ли последовательность teardown официальному приложению. 98 ms — временная корреляция, не доказательство причинности; не полагаться на предположение о количестве ticks как wire evidence.

Доказано кодом: preview terminal требует scoped peer release/ACK + RTPC close confirmation, при гибели процесса без подтверждения runtime завершает reservation unreleased; O_CREAT|O_EXCL marker сохраняется между рестартами и блокирует следующие preview/attached. Это намеренный fail-closed, но отсутствует безопасный recovery при доказанном освобождении. Не считать отрицательный terminal verdict ложным только из-за локального exit. Не удалять legacy marker автоматически.

## Приоритетный work package
P129 — обычный preview teardown + корректный terminal lifecycle + reservation/recovery. Сопоставить existing frozen captures, release/STOP/CLOSE generation/ordering, sequence/ACK, channel attribution, P12 single writer, libnice notify failure и native/Python lifecycle. Исправить связанные подтверждённые дефекты единым функциональным кандидатом. При неизвестном remote release допустима явная операторская блокировка; не изобретать автоматическую очистку. Доказывать normal close → listener survives → next open; failure → explicit uncertain; release proof → safe admission. Сохранить #319 handoff, Ring dedup, attached recording и все public contracts. Не возобновлять live B/C до исправления и новой квалификации.

## GitHub backlog на срезе
- [#319](https://github.com/alexsudakov/comelit/issues/319) OPEN — основной end-to-end handoff/Ring; не закрывать по offline PASS.
- [#355](https://github.com/alexsudakov/comelit/issues/355) OPEN — call identity/dedup gap в [#354](https://github.com/alexsudakov/comelit/pull/354), который остаётся OPEN/unmerged. Не merge старый emitter как shortcut; проверить P128 фактический delta.
- [#356](https://github.com/alexsudakov/comelit/issues/356), [#360](https://github.com/alexsudakov/comelit/issues/360) OPEN; fixes объединены через [#365](https://github.com/alexsudakov/comelit/pull/365) (merged); проверить actual acceptance, не переделывать автоматически.
- [#348](https://github.com/alexsudakov/comelit/issues/348) OPEN — browser regression coverage gap в mandatory Native VERIFY; не менять общую Hermes инфраструктуру в доменной задаче.
- [#341](https://github.com/alexsudakov/comelit/issues/341) OPEN — отдельное enhancement VIP token acquisition, не включено автоматически.
- [#349](https://github.com/alexsudakov/comelit/pull/349) OPEN — исторический FINALIZE PR; проверить identity и назначение, не merge по названию.

Следующая сессия перечитывает свежие main, PR/Issues, P129 status и deployed runtime. Никакое значение из этого среза не считается актуальным автоматически.

## Current 2026-12-07 update

See [P129 ACK follow-up](P129_ACK_FOLLOWUP.md). The b30 candidate is local and offline-qualified only; independent review, publication, installation, and physical acceptance remain pending. The b29 physical release failure remains preserved.
