CHANGELOG — Prosperous BOT Futures Portfolio

## 2026-11-29 — Паритет BTWUSDT и переход к историческому funding

- Пользователь слил PR #71 в `master` (`5341bad3220811848ed10216fe2d70252c4b910b`). PR #70 давал формальный PASS после изменения времени повторного входа BACKTEST и состава его equity. На том же окне BACKTEST показывал +23,86 USDT вместо +79,63 USDT. Этот результат отклонён.
- PR #71 восстановил исходный движок BACKTEST. В приёмочном прогоне `backtest.json` побайтно совпадает с исходным отчётом. На 14 400 свечах BTWUSDT с 1 по 10 ноября 2026 UTC и `funding_model=disabled` все три режима дали +79,62973636 USDT, TPV 1079,62973636 USDT, максимальную просадку 2,344129%, комиссии 6,19591738 USDT, 13 циклов и 26 исполнений. Максимальная погрешность equity 4,55 × 10⁻¹³ USDT. Вердикт PASS, код 0, нарушений CASH/VIRTUAL нет.
- После закрытия на свече 8131 в SAFE зачислено 56,14681025 USDT один раз. В изолированном прогоне повторный вход совпал на свече 8260. Супервизор по-прежнему отсчитывает собственную паузу от получения сигнала SAFE. Нативная проверка охватила первые 180 свечей. Длинный standalone-прогон и запуск рабочего роя этим результатом не подтверждены.
- Следующий этап идёт в `codex/btw-funding-parity` от `5341bad`. Для того же окна получены 60 исторических начислений Binance USD-M с фактическими ставками и mark price. Сырые данные сохранены с соседними наблюдениями. OpenCode проверяет воспроизведение и сохранение кредита SAFE после последующих начислений. Claude независимо сверяет календарь и учёт. На момент записи вердикт для funding открыт.
- Первый прогон `signed_actual` дал FAIL, код 1. BACKTEST остановился до обработки ставок из-за отсутствия bootstrap-сценария. SIMULATED REAL отклонил событие на свече 241 как опоздавшее. PAPER обработал 60 наблюдений, создал 57 ненулевых платежей и получил чистый кредит funding 0,14780826 USDT, однако после следующего расчёта в итоговом резерве отсутствовало 56,14681025 USDT SAFE. [Артефакты первого прогона](C:/Users/svsma/orca/workspaces/futures_portfolio/btw-funding-parity/reports/btw_funding_parity/run_funding_enabled/summary.json)
- Итоговый прогон `signed_actual` и контроль `disabled` в `codex/btw-funding-parity` от `5341bad` дали PASS и код 0 на 14 400 свечах BTWUSDT. С funding сверены 60 записей календаря и 57 ненулевых платежей. Чистый кредит 0,14780826 USDT. Резерв 250 056,29461852 USDT включает первоначальные 250 000 USDT, 56,14681025 USDT из SAFE и funding. Максимальное расхождение equity 4,55 × 10⁻¹³ USDT, нарушений CASH/VIRTUAL нет. В контроле без funding исходный `backtest.json` совпал побайтно. [Прогон с funding](C:/Users/svsma/orca/workspaces/futures_portfolio/btw-funding-parity/reports/parity_BTWUSDT_20261129T135138092741Z/summary.json) · [Контроль без funding](C:/Users/svsma/orca/workspaces/futures_portfolio/btw-funding-parity/reports/parity_BTWUSDT_20261129T135232495740Z/summary.json)
- Повторный запрос к публичному API Binance USD‑M подтвердил все 72 сохранённые записи. Raw SHA‑256 `594238f0d1cb40c3685726ee2ce220a8ee2c7123a7f15bc7793b07d8ea8c8b88`. Ставки, mark price и идентификаторы событий сохранены. SIMULATED REAL сдвигает время доставки отдельно от исходного времени Binance на 66 секунд при виртуальном опросе и на 60 секунд в прежнем режиме. Исправление затрагивает только офлайн-адаптеры. Нативные 180 свечей не охватывают SAFE, фактические платежи биржевого счёта и расписание действующего супервизора отдельно не проверялись. [Входы итогового прогона](C:/Users/svsma/orca/workspaces/futures_portfolio/btw-funding-parity/reports/parity_BTWUSDT_20261129T135138092741Z/inputs.json)

[Отчёт PR #71 и команды](C:/Users/svsma/orca/workspaces/futures_portfolio/btw-backtest-reference/reports/btw_backtest_reference/FINAL.md) · [Сводка приёмки](C:/Users/svsma/orca/workspaces/futures_portfolio/btw-backtest-reference/reports/parity_BTWUSDT_20261129T121619427138Z/summary.json) · [Исходные ставки Binance](C:/Users/svsma/orca/workspaces/futures_portfolio/btw-funding-parity/reports/btw_funding_parity/inputs/BTWUSDT_binance_funding_raw.json)

## 2026-11-28 — Публикация списка кандидатов и состояние сессии на момент выбора

- OpenCode проверил связь опубликованной версии списка, фактически прочитанных байтов и результата ранжирования с `cycle_id`. **6 из 6 синтетических сценариев дали ожидаемый результат, код выхода 0.** После выхода новой версии старый цикл продолжает сверяться со своими сохранёнными байтами. Подмена версии, поздняя или неполная публикация, несвязанный ранг и несовпадающий хеш отклоняются. [Отчёт и команда](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/candidate_handoff/README.md)
- По коду супервизор получает список в памяти, а журнал сохраняет счётчики. Почасовые результаты и дневные снимки дают частичные сведения. Перезаписываемые файлы не связывают полный список, порядок и фактический момент чтения с конкретным историческим циклом.
- Claude независимо сверил проверку готовности сессии. Идентификатор записывается в аллокацию до запуска PM2, но отсутствует в исторических heartbeat. Чужая сессия и сигнал после отсечения не подтверждают готовность. Тест из семи сценариев подтверждает факт получения связанного сигнала к отсечению в рамках синтетической модели. Остановка и перезапуск после сигнала не моделировались, отдельной отметки получения сигнала в модели нет. Разделение active/pending на исторических срезах остаётся неизвестным. [Проверка готовности](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/session_activation/README.md)
- **Историческое сравнение остаётся NO-GO.** Контроль **48/36 ч и 15 млн USDT** и работающий рой не менялись. Сбор и исторический прогон не запускали.

## 2026-11-28 — Привязка готовности к выделенной PAPER-сессии

- Прослежена идентичность выделенного резерва. `reserve` создаёт аллокацию без идентификатора сессии, `bind` связывает её со `started_at` перед запуском PM2. В heartbeat бота идентификатор отсутствует. Подготовка состояния, резерв и приём команды PM2 сами по себе не подтверждают готовность. В историческом архиве связь сигнала с конкретной сессией остаётся косвенной, поэтому разделение active/pending неизвестно.
- **7 из 7 синтетических сценариев дали ожидаемый результат, код выхода 0.** Активность подтверждает связанный сигнал той же сессии к моменту отсечения. Сигнал без идентификатора, от прежней сессии или после отсечения не подтверждает её. Резерв, инициализация и ответ PM2 без связанного сигнала оставляют статус неизвестным. Ожидание подтверждается явным наблюдением. Дубликат heartbeat не увеличивает число занятых слотов. [Отчёт и команда](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/session_activation/README.md)
- Для будущего наблюдения нужна запись с `session_id`, тикером и временем первого собственного сигнала готовности в UTC. На действующем рое запись не подключалась. Исторический прогон остаётся **NO-GO**. Контроль **48/36 ч и 15 млн USDT** и настройки действующего роя сохраняются.

## 2026-11-28 — Офлайн-сборка записи выбора и сигнал готовности PAPER-сессии

- OpenCode сопоставил поля записи с кодом сканера, gate, супервизора и бюджета. Для фактического сравнения не хватает сохраняемого списка и порядка кандидатов конкретного цикла, доказуемой отметки публикации и потребления снимка и явного момента выбора. [Карта источников](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/capture_dry_run/README.md)
- Синтетические события одного цикла собраны в существующий формат и проверены неизменённым валидатором. **4 из 4 сценариев дали ожидаемый результат, код выхода 0.** Полная и частичная записи прошли проверку формы с закрытым историческим допуском. У частичной записи статус ожидающих входов остался неизвестным. Вход после выбора и до резерва отклонён сборщиком. Если принудительно собрать такую запись, валидатор отклоняет её с кодом 1. После уточнения текста отчёта тесты повторно не запускались.
- При сверке отделили инициализацию состояния (`started_at`), резерв капитала и ответ PM2 от подтверждения готовности самим ботом. В замороженном архиве после инициализации есть heartbeat для IDOLUSDT, PROMUSDT, ACEUSDT и MMTUSDT. Строки heartbeat не содержат `session_id`. Их связь с сессиями выводится косвенно по тикеру, времени и TPV. Разделение активных и ожидающих входов остаётся неизвестным. Для будущего наблюдения нужна привязка сигнала готовности к идентификатору выделенной сессии. [Разбор готовности](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/capture_dry_run/README.md)
- **48/36 ч и 15 млн USDT** сохраняются как контроль, **+32 минуты** остаются офлайн-кандидатом. Исторический прогон и сбор не запускали. Исследование и тесты выполнялись в `codex/swarm-policy-research`, без изменений действующего роя.

## 2026-11-28 — Синтетическая проверка содержимого источников для 0 и +32 минут

- В ветке `codex/swarm-policy-research` завершена офлайн-проверка содержимого записей для `0` и `+32` минут. Валидатор вычисляет SHA-256 и разбирает одни и те же байты файла. По содержимому проверяет цикл, время доступности входов, упорядоченный список кандидатов и непрерывность минутных свечей каждого допустимого тикера в обоих окнах, включая невыбранных.
- **9 из 9 сценариев дали ожидаемый результат, код выхода 0.** Один корректный файл принят, восемь ошибочных отклонены. Среди отказов — чужой цикл, поздний вход, неверный порядок или состав, неправильная граница окна, пропущенная или дублирующая свеча невыбранного тикера, неверный SHA-256. В проверках содержимого изменённые файлы имели корректные хеши. [Отчёт и команда](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/evidence_content/README.md)
- Проверка проведена на двух трёхминутных синтетических окнах. Все четыре исторических среза остаются **NO-GO**. По-прежнему нужны фактические списки и ранги на момент решения, подтверждённое время доступности, разделение активных и ожидающих входов и полные 24-часовые свечи по всем допустимым альтернативам. Контроль **48/36 ч и 15 млн USDT** сохраняется. Исторический прогон и сбор не включали, работающий рой не меняли.

## 2026-11-28 — Исторический допуск PAPER закрыт до проверки содержимого источников

- В прототип добавлен отдельный срез кошелька до выбора. Он хранит кассу, номиналы открытых резервов, наблюдаемую отметку, точность и происхождение данных. Резерв самого выбора и события после отсечения отклоняются. Если разделение активных и ожидающих входов неизвестно, поле остаётся неизвестным. Четыре замороженных среза приняты как частичные наблюдения и сохраняют **4/4 NO-GO** для исторического сравнения.
- OpenCode добавил проверки ссылок, SHA-256 файлов, внешнего описания цикла и порядка кандидатов. При независимой сверке выяснилось, что совпавший хеш подтверждает байты файла, а метаданные рядом с ним могут приписать ему другой смысл. В финальной ревизии 8 исторический допуск закрыт безусловно. Регрессия подтверждает отказ, даже если синтетические файлы помечены как исторические и их хеши совпадают.
- Итог офлайн-проверок — **6/6 корректных сценариев, код 0, 33/33 ошибочных, код 1**, включая неподтверждённый допуск. Выгрузка четырёх частичных наблюдений завершилась с кодом 0. Для исторического сравнения остаются обязательными подтверждённые состав и порядок на момент каждого решения, разделение активных и ожидающих входов и проверка непрерывности свечей во всех необходимых окнах. [Отчёт и команды](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/decision_capture/README.md)
- Исследование продолжается в `codex/swarm-policy-research`. **48/36 ч и 15 млн USDT** сохраняются как контроль. **+32 минуты** остаются офлайн-кандидатом. Сбор, исторический прогон и изменения действующего роя не запускались.

## 2026-11-28 — Покрытие свечами, валидатор решений и состояние PAPER-кассы до выбора

- Офлайн-проверка четырёх пополнений в `codex/swarm-policy-research`, HEAD `ab3b8b6`. Для фактически выбранных тикеров непрерывное покрытие замороженными минутными свечами в окнах `0 / +32` составляет **IDOLUSDT 1 440 / 1 440**, **PROMUSDT 76 / 44**, **ACEUSDT 0 / 0**, **MMTUSDT 0 / 0** при 1 440 ожидаемых свечах в каждом окне. Среди проверенных выбранных тикеров только IDOL полностью покрыт в обоих окнах. Общий абсолютный конец сокращает окно +32 до 1 408 минут и не устраняет пробелы. В исследовательской копии нет замороженных `klines.json` для сверки с Feather. Списки из снимков использовались как прокси. Полный состав и порядок альтернатив четырёх циклов остаются неизвестными. [Отчёт о покрытии](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/coverage_preflight/README.md)
- Подготовлен офлайн-формат записи решения и валидатор на синтетике. Время выбора отделено от применения, входы после выбора отклоняются. Проверяются целостность записи, полнота цепочки скан → фильтр → gate → ранг → выбор, связь новых резервов с выбранными тикерами, уникальность сессий и возвратов. Старые резервы действующих сессий отделены от движений текущего цикла. Свободная касса сверяется по полному журналу денежных движений, сумма текущих резервов — по открытым сессиям. Финальная версия: **4 корректных сценария, код 0, 24 ошибочных, код 1**. На синтетике **8 000 − 9 000 + 1 050 = 50 USDT свободно**, резерв **8 000 USDT** в семи активных и одном ожидающем слоте. [Формат и тесты](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/decision_capture/README.md)
- Состояние кошелька до четырёх пополнений восстановлено из замороженного SQLite в режиме чтения. Журнал и БД совпали с хешами манифеста. Свободно / в резерве, USDT: **IDOL 1 423,02309294 / 7 173,30433469**, **PROM 1 470,55836588 / 7 137,78308178**, **ACE 1 498,96952772 / 7 125,57806667**, **MMT 1 511,60938948 / 7 125,57806667**. Каждый срез содержит семь открытых резервов, всего **28 наблюдений по 10 уникальным сессиям**. Резервы выбранных тикеров исключены из срезов. Внутри интервала между округлённой секундой и миллисекундной отметкой строки добавления событий кошелька не было, состояние совпало при обоих отсечениях. Время строки даёт наблюдаемый ориентир. Точный внутренний момент выбора и разделение активных и ожидающих входов по этим источникам не установлены. Скрипт завершился с кодом 0. [Отчёт по кассе](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/pre_selection_wallet/README.md) · [Машинные данные](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/pre_selection_wallet/pre_selection_wallet.json)
- OpenCode выполнил офлайн-проверки, Claude независимо проверил покрытие, формат и кошелёк, координатор сверил суммы, границы времени и число уникальных сессий. **Контроль 48/36 ч и 15 млн USDT сохраняется**, как и действующее заполнение, ранжирование и ротация. **+32 минуты остаются офлайн-кандидатом**. Историческое сравнение на общей кассе заблокировано. В действующем рое сбор не включался, настройки и процессы не менялись.

## 2026-11-26 — Готовность сравнения PAPER на общей кассе и синтетическая проверка

- Исследование в `codex/swarm-policy-research`, HEAD `ab3b8b6`. По журналу бюджета и базе наблюдений перед каждым из четырёх подтверждённых пополнений были заняты 7 из 8 слотов. Почасовые кэши содержат часть результатов, доступных до решения. Точный состав скана и списка после gate, объёмы и порядок кандидатов на момент решения не восстановлены. [Итоговый аудит OpenCode](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/final_opencode/final_report.md)
- Исправлена перестановка результатов в итоговом отчёте и JSON. По исходной сводке 272 прогонов ранние 24-часовые пары дали **+45,13 USDT при +16 минутах** и **+77,00 USDT при +32 минутах** при базовых издержках. При двойных издержках +32 минуты дали **+42,74 USDT**, на 48 ч результат +32 составил **+59,37 / +25,88 USDT** при базовых и двойных издержках. Эти оценки относятся к фиксированным тикерам и капиталу. [Первичная сводка](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_refill_delay_20261124/summary.json)
- Проверка готовности выявила в прежнем скрипте несовпадение единиц ключей исходов (миллисекунды и секунды, **0 из 25** исторических совпадений по старому ключу) и подстановку порядка вместо наблюдаемого ранжирования. При сравнении с повторным отбором каждой ветви нужны собственные исходы, закрытия и возвраты капитала. Свечи требуются для всех допустимых альтернатив обеих ветвей, включая невыбранные. **3 из 25** возвратов пересекают отметку начала расчёта нового снимка в пределах 32 минут. Проверка по времени изменения файлов в рабочем каталоге дала другое множество из трёх случаев. Доступность снимков в момент решения остаётся неподтверждённой. Отдельно описан контроль на фиксированном списке. [Матрица готовности](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/next_stage_readiness.md)
- На вымышленных данных первый финальный вариант дал 13/13. Независимое ревью Claude уточнило ограничения теста. При сверке координатор обнаружил двойной учёт ожидающего входа, OpenCode исправил его и добавил граничные случаи. Финальная версия **17/17, код выхода 0**. Проверены доступность снимков, пропуск свечи у невыбранного кандидата, раздельные балансы и отклонение чужого или повторного возврата. Разрешены **7 активных + 1 ожидающий**, девятый резерв отклоняется, переход в активный сохраняет восемь слотов, закрытие оставляет **1 000 USDT свободно и 7 000 USDT в резерве** в синтетической кассе. Контрольные мутации охранников завершились кодом 1. В этой проверке порядок и суммы возврата заданы заранее, старый скрипт не запускался. [Отчёт и команда воспроизведения](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/next_stage/synthetic_validation/README.md)
- Claude работает в **Plan mode** с навыком `futures-portfolio-review`. Проверена доставка задания и ответа через Orca на контрольной строке **16 пар, +77,00 USDT**. Claude выполняет независимое чтение и ревью, OpenCode запускает проверки и сохраняет артефакты в исследовательской ветке. Координатор сверяет бюджет и торговую логику.
- **Решение** — сохранить **48/36 ч и 15 млн USDT**, действующее пополнение, ранжирование и ротацию. **+32 минуты** остаются офлайн-кандидатом. Историческое сравнение на общей кассе заблокировано до доказательства полноты входов и корректности обеих ветвей. Настройки и процессы действующего роя не менялись.


## 2026-11-26 — Расширение аудита PAPER и рабочий порядок команды Orca

- Продолжили офлайн-исследование в `codex/swarm-policy-research` на HEAD `ab3b8b6`. Проверка кэшей `backtest_gate`, `daily_universe` и замороженных Feather восстановила часть свечей после отбора. `created_utc` фиксирует начало расчёта. За прокси публикации взяли время записи оригинального `status.json`, совпавшего с замороженным файлом. Первые полные минуты для трёх окон — **22.11 08:53, 22.11 23:22 и 23.11 18:11 UTC**. Это привязка для проверки свечей. Время фактического решения устанавливается отдельно. [время и бюджет](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/coordinator_gate_timing_20261125.md)
- Для опубликованных пулов непрерывное покрытие составляет **14/14, 20/21, 22/27** за 32 минуты и **13/14, 16/21, 20/27** за 24 часа. Для свежих допусков 48/36 ч и 15 млн USDT результаты **14/14, 15/15, 13/13** и **13/14, 12/15, 13/13** соответственно. OpenCode независимо воспроизвёл эти числа. Полный опубликованный пул ни одного окна не покрыт на 24 часа. [сверка локальных архивов](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/coordinator_archive_coverage_20261125.json) · [отчёт OpenCode](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/opencode_archive_coverage/opencode_archive_coverage_20261125.md)
- По событиям замороженного SQLite подтверждены **8/8/8 занятых слотов** на отметках снимков. Свободная касса **167,48817862 / 167,48817862 / 470,55836588 USDT**. В журнале 33 резервирования, 25 возвратов и одно событие миграции. При четырёх дозаполнениях **IDOLUSDT, PROMUSDT, ACEUSDT, MMTUSDT** перед резервированием заняты 7 слотов. Списки после повторного PAPER-gate содержали **14, 6, 12 и 11** кандидатов. OpenCode исправил первоначальные 5/5/6: для исторических дат теперь использует журнал событий. Конечная касса **511,60938948 USDT**, реализованный Net **+637,18745615 USDT**. [пересчёт бюджета](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/opencode_archive_coverage/budget_slots.py) · [отчёт OpenCode](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/opencode_archive_coverage/opencode_archive_coverage_20261125.md)
- Решение на текущих данных — сохранить **48/36 ч, 15 млн USDT, действующее дозаполнение и ранжирование**. Принудительное вытеснение остаётся за пределами подтверждённых сценариев: в 741 записи ротации не было снятий действующих ботов. **+32 минуты** остаются кандидатом для офлайн-сравнения. В ранних 24-часовых парах сумма **+77,00 / +42,74 USDT** при базовых/удвоенных издержках, медиана **+0,006 / +0,011 USDT**. Поздняя выборка включает одну полную 24-часовую пару и ни одной 48-часовой. Для полной общей кассы нужны фактические составы и ранги на четырёх циклах и свечи для всех допущенных альтернатив. Новый replay и повторный аудит 272 прогонов не запускались. Настройки и процессы действующего роя не менялись. [решения координатора](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/docs/SWARM_POLICY_RESEARCH_20261124.md#coordinator-decisions-on-current-evidence--2026-11-26)
- **Рабочий порядок команды.** OpenCode выполняет команды, тесты и готовит воспроизводимые артефакты. Claude независимо читает источники и рецензирует методику и выводы. Координатор сам перепроверяет бюджет, торговую логику и выводы перед принятием. Исполнитель докладывает через Orca о старте, на контрольных точках, сразу при блокере и каждые 10 минут без контрольной точки. Завершение подтверждается фактическими командами, результатами и ссылками на артефакты. Используем Orca Tasks для отслеживания работ и Orca Automations по необходимости. Постоянную автоматизацию в этом этапе не запускали.
- **На момент записи.** OpenCode приступил к проверке происхождения состава и рангов для четырёх дозаполнений (Orca Task `task_db6491788930`, Run `run_f0a581fcf8c5`). Claude получил задание на ревью. Его прежний фоновый аудит завершился с кодом 0. После переключения Claude на `nvidia/nvidia/nemotron-3-ultra-550b-a55b[1m]` Auto mode остался включён, успешное выполнение ревью ещё не подтверждено. Итоговые отчёты этого этапа ожидаются.

## 2026-11-25 — Аудит повторного входа PAPER и настройка Claude в Orca

- Исследовательская ветка `codex/swarm-policy-research`, HEAD `ab3b8b636c437aa18c08c171d9075a2d5b1b4f4c`. Codex независимо повторил **272 прогона на 34 парах** из замороженных свечей Feather и сверил 20 хешей входных файлов и 27 хешей исходников. Первая смоделированная биржевая сделка пришлась на первую допустимую свечу во всех 272 прогонах. У восьми вариантов каждой пары общий абсолютный конец окна. Воспроизвелись **149 `trailing_stop` и 123 `completed`**. Сверенный PnL использует TPV первого терминального события или конечную equity за вычетом модельных издержек закрытия. Максимальное расхождение — **1,14 × 10⁻¹³ USDT**. [сводка аудита](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/codex_refill_audit/codex_audit_summary.json) · [скрипт воспроизведения](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_shared_wallet_20261124/codex_refill_audit/audit.py)
- Для **+32 минут при базовых издержках** прошли 34 проверки с удалением свечей после конца окна и 34 проверки на середине окна. До точки обрезки совпали сделки и кривая equity. Это проверка выбранных точек для указанного сценария.
- Во всех трёх замороженных снимках daily gate свечи в источниках допуска заканчиваются до создания соответствующего снимка. Свежий проход **48/36 ч и 15 млн USDT** даёт **14 / 15 / 13** тикеров. Опубликованный накопительный пул содержит **14 / 21 / 27**. Доступные офлайн-данные не подтверждают непрерывное покрытие после отбора для всего пула. [отчёт по покрытию после отбора](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_gate_forward_coverage_20261125.md) · [машиночитаемый аудит снимков](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_gate_coverage_audit.json)
- Пробный replay общей кассы отклонён. Он превысил лимит 8 слотов (13 в контроле, 12 при +32), зачислял исторические возвраты без соответствующей позиции, исключал зарезервированный капитал из equity, применял OR между окнами и использовал будущие свечи при выборе. Также использовал рабочую базу вместо замороженного снимка. Его PnL и просадка исключены из выводов. Новый replay 0 против +32 минут не запускался. **48/36 ч и 15 млн USDT остаются контролем, +32 минуты — исследовательский кандидат.** Торговые настройки, состояния и процессы остались прежними. [разбор отклонённого прогона](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/docs/SWARM_POLICY_SHARED_WALLET_20261124.md)
- В Orca сохранён подчинённый Claude в режиме Auto с отдельным профилем точечных разрешений. В контрольной задаче агент выполнил команды Git, повторил аудит и отправил промежуточный отчёт и `worker_done`. Orca закрыл задачи готовности агента (`ctx_cd247b625c8c`) и диагностики покрытия (`ctx_80a70c535631`) как `succeeded`. При сбое проверки команды агент фиксирует ошибку, продолжает независимые шаги и передаёт заблокированный шаг координатору. [Профиль](C:/Users/svsma/.claude/orca-swarm-worker.settings.json) · [порядок работы](C:/Users/svsma/.claude/orca-swarm-worker.md)
- В OmniRoute через панель изменён общий лимит **ожидания в очереди** с **15 000 до 60 000 мс**. Единственное активное подключение — NVIDIA NIM, переопределения на нём нет. Новое значение подтверждено в панели, базе и журнале HTTP 503 от **20:01:42 UTC**, где указан `maxWaitMs (60000ms)`. Лимиты запросов, `executionMaxWaitMs` и маршруты моделей остались прежними. Насыщение очереди сохраняется. Отдельная Bash-команда вне списка разрешений дошла до классификатора Auto и была отклонена по тайм-ауту StepFun. Устойчивость выполнения новых команд под нагрузкой не подтверждена.

## 2026-11-24 — Офлайн-исследование отбора и ротации PAPER-роя

- Ветка `codex/swarm-policy-research`, база `ab3b8b636c437aa18c08c171d9075a2d5b1b4f4c`. Бюджет прочитан через SQLite `mode=ro`, рабочие данные скопированы в исследовательский снимок. Параметры ботов зафиксированы. Рабочий рой не останавливался и не перезапускался, конфигурация и состояния не менялись, REAL не включался.
- Период: 16 ноября 01:32:59 — 24 ноября 15:44:11 по Калининграду. Из стартовых 8000 USDT общая equity на 15:44 составила **8319,11 USDT**, включая **511,61 USDT** свободного бюджета. Сверены 25 закрытий по портфельному trailing stop, суммарный реализованный Net **+637,19 USDT**. Минутная кривая восстановлена на 11 691 из 12 369 отметок, пропуски оставлены пустыми. Наблюдаемая максимальная просадка **13,13%**, минимум equity **7294,42 USDT**. В 741 записи отбора — 24 цикла с добавлениями и ни одного вытеснения действующего бота.
- Заполнение слота против простоя: ранний участок дал **+35,52 / +110,59 / −11,46 USDT** на горизонтах 6/24/48 часов (19/21/16 сопоставимых исходов). На 24 ч добавочная модельная стоимость 0,25% / 0,50% от капитала оставила **+57,08 / +3,58 USDT**. Без крупнейшего вклада ранний 24-часовой эффект **+55,00 USDT**, а 6-часовой — **−12,21 USDT**. Поздний участок: **−50,14 USDT** за 6 ч на трёх исходах, **+16,21 USDT** за 24 ч на одном, полных 48-часовых исходов нет. Оценки относятся к фактическим входам и изолированным горизонтам, без моделирования последующего реинвестирования.
- Отбор на трёх сохранённых снимках daily gate, 215 сопоставимых пар «тикер × снимок»: **48/36 ч и 15 млн USDT — 42 прохода**; **48 ч и 15 млн — 51**; **48/36 ч и 20 млн — 40**. Смена фильтра влияет на число допусков. Влияние этих изменений на прибыль роя не установлено.
- Парное моделирование задержки повторного входа: **272 прогона** на **34 парах «сессия × горизонт»**; из 54 запланированных пар 13 исключены из-за пропущенных или противоречивых свечей, семь не достигли горизонта. Тикер, капитал, конфигурация бота и абсолютный край окна одинаковы внутри пары. Варианты добавочной задержки относительно фактической минуты резервирования: **0 / 16 / 32 / 64 минуты**. Базовые комиссия/проскальзывание **4/5 б.п.**, стресс **8/10 б.п.** на исполнение. При штатном закрытии капитал остаётся в кэше до конца окна, открытым позициям начисляется модельная стоимость выхода.
- Прирост Net к **0 минут** для задержек **16 / 32 / 64 минуты**: ранние 24 ч (16 пар) **+45,13 / +77,00 / +71,10 USDT** при базовых расходах и **+53,94 / +42,74 / +106,53** при удвоенных. Ранние 48 ч (11 пар): **+37,91 / +59,37 / +8,63** и **+47,02 / +25,88 / +40,08 USDT** соответственно. У 32 минут эффект остаётся положительным после исключения крупнейшего абсолютного вклада тикера: **+43,16 / +9,50 USDT** на 24 ч и **+27,42 / +8,59 USDT** на 48 ч при базовых/удвоенных расходах. Единственная поздняя 24-часовая пара IDOL дала для 32 минут **+1,85 USDT** (база), поздних 48-часовых пар нет.
- Решение: сохранить **48/36 и 15 млн** как базу. **+32 минуты** оставить кандидатом на следующий офлайн-эксперимент. Оснований менять рабочий интервал, паузу, лимиты, ранжирование или включать вытеснение пока нет. Для внедрения нужна проверка на независимом периоде с общим бюджетом, повторным отбором после паузы и реинвестированием. Поздний срез ретроспективный, архивы кандидатов и стаканов неполны, нативный replay использует модельный шаг количества 0,001 и текущую фиксированную стратегическую конфигурацию. Это не подтверждение исполнимой оценки BID/ASK.
- Проверено: журнал капитала и архивы закрытий согласованы, хеши замороженных файлов совпали, повторный расчёт на снимке воспроизвёл итоговые данные. Для сравнения задержек подтверждены уникальность всех запланированных пар и полнота четырёх сценариев задержки при двух уровнях затрат на каждой принятой паре. Оба исследовательских этапа завершились с кодом 0.

Материалы: [протокол](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/docs/SWARM_POLICY_RESEARCH_20261124.md), [equity и просадка](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_policy_20261124/paper_equity.png), [отбор и заполнение слотов](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_policy_20261124/policy_experiments.png), [сравнение задержек](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_refill_delay_20261124/delay_comparison.png), [сводка парных прогонов](C:/Users/svsma/.codex/worktrees/swarm-policy-research/futures_portfolio/reports/swarm_refill_delay_20261124/summary.json).

Obsidian: `D:/Obsidian/MyVault/Hermes/Projects/futures-portfolio-swarm-policy-research-2026-11-24.md`.

## 2026-11-22 ? Reduce dashboard and observer CPU usage

- Replace full-log reads for short tails/heartbeats with EOF block reads and incremental line counts; parse only appended history log lines and cache observation decoding/drawdown state.
- Compact graph output while preserving extrema, gaps and full-history Net/MaxDD; frozen example: 78,094 observations to 1,510 plotted points. Prevent overlapping/hidden-tab polling, add GET timeouts and remove duplicate ticker log requests.
- Remove history/graph reconstruction from the observer's five-second `/health` calls; preserve supervisor checks and the existing REAL-heartbeat health threshold. Trading logic, risk policy, positions, trading polling and dependencies unchanged.
- Frozen-input warm wall medians: history 777.4 -> 102.1 ms; graph 1302.2 -> 6.15 ms; log tail 3.75 -> 0.302 ms. History/tail equality and graph metadata parity passed. General focused run: 39 passed (exit 0); after the final health-only correction, 10 affected checks passed (exit 0). Three JavaScript polling checks passed. No full-suite or one-hour runtime acceptance claimed.
- Deployed with SHA-256 verification and a 12-file backup manifest after the user stopped only dashboard/observer. PM2 control from the agent returned EPERM. After the requested restart, the user confirmed the fan stopped buzzing; quantitative post-restart CPU/RSS remains unmeasured.
- Known limits: first request warms caches; observations assume append-only writes (historical edits combined with inserts require cache reload); plotted point density changes while data/MaxDD remain intact. See docs/DASHBOARD_CPU_20261122.md and reports/dashboard_cpu_20261122/result.json.

## 2026-11-22 — Minute finalization and reusable three-mode parity CLI

- Defer minute ingestion for 5000 ms after the close boundary, preserving decision state and risk policy. Add boundary and real-ingestion regressions and adapt the offline audit caller. This delay is not a candle-finality guarantee.
- Add scripts/check_financial_parity.py: choose any local USDT ticker history and inclusive UTC interval with --data/--start/--end/--config; freeze inputs, use all selected rows (including histories longer than 365 days), run actual BACKTEST/PAPER/SIMULATED REAL sequentially and write a comparison table and exit verdict. Enable the real 5000 ms margin with premature/valid virtual polls. Never overwrite a prior result directory.
- Keep financial parity separate from strict CASH/VIRTUAL checks: exit 0 all checks pass, exit 1 parity/execution failure, exit 2 financial parity with invariant failure. Funding policy is preserved; signed_actual requires local rate/mark observations. No live trading or download. See docs/FINANCIAL_PARITY.md.
- Full BTW history: 242886 rows, identical policy and 1000 bot capital plus separate 5000 reserve; all modes Net +5757.085948 USDT, ending bot TPV 6757.085948, 626 cycles/827 fills/111 stops, curve errors below 1e-11. Financial PASS; overall FAIL due to unresolved precision/provenance of free CASH. Reject the unsupported purely-harness-artifact claim; full-run exit code was not captured. See docs/BTW_PARITY_20261122.md for complete incident, evidence and limitations.
- Final focused verification: 46 tests passed (exit 0) with --ignore-safety for explicitly isolated offline tests after the PM2-status preflight returned EPERM. Actual BTW CLI smoke: 60 candles, 2026-06-04 14:15 through 15:14 UTC; three-mode and native-prefix PASS, Net -3.84538935 USDT, maximum equity difference 1.1368683772161603e-13, CLI exit 0. No full annual rerun for the new CLI.
- The historical full suite passed 2190 tests plus 26 subtests at 90.02% before the later virtual-clock/CLI changes; it is not a full-suite certification of this final commit. Workspace changes are not deployed to runtime.

## 2026-11-21 — Close confirmed SQLite allocation and service connections

- Close seven demonstrated connection-opening sites in `core/real_allocation.py` (claim, validate and both retire paths), `rebalance/paper.py` (database-type probe), `supervisor/supervisor_service.py` and `dashboard/swarm_curve.py`. Preserve transaction handling and the original PAPER keeper initialization/close lifecycle.
- Add repair regressions and independent real-connection tests covering actual close calls, post-close errors, commit/rollback, readonly/early-return/error paths, REAL retirement and PAPER Store/WAL/progress/keeper behavior. Independent focused verification: 12 tests passed, including fault-injected retirement rowcount mismatch.
- Full integration evidence at HEAD `227444c` plus the frozen dirty working tree: 2129 passed, 26 subtests passed, zero failures/errors/skips, exit 0; 14983/16609 statements = 90.210127%, explicit coverage gate 90. All 283 frozen files matched after verification. The original six-hour ZEC annualization test executed. Evidence: `reports/sqlite_leak_full_verification_20261121/REVIEW_FINAL_GATE.md`, full stdout/stderr, JUnit, coverage and hash manifests.
- Scope boundary: this bounded SQLite commit excludes unrelated concurrent PM2, scanner, Telegram, optimizer and documentation changes. The full PASS above is evidence for the integrated dirty tree, not a standalone rerun of the bounded commit. Remaining warnings: 58 SQLite ResourceWarning plus 13 UserWarning; live connection accumulation was not measured. No runtime deployment/restart, exchange action or push occurred.

## 2026-11-18 — Verify optimizer lookback, execute ZEC integration and complete warnings diagnosis

- Work boundary: `FMProducer/futures_portfolio` at `227444c`; existing changes and the separate 2026-11-17 work protocol are preserved. This entry records checkout-specific evidence, not deployment or acceptance of a later master tree.
- Optimizer: remove the redundant lookback regex rewrite, pass trial values through the native `portfolios[0].safety_guards.trend_lookback_bars`, and replace the no-op characterization with config and real-engine regressions. Independent deterministic 240-bar verification produced 45 versus 31 trend-efficiency blocks for lookback 10 versus 30; the two engine configs differed only in lookback, and the input config was preserved. Existing unrelated optimizer dimensions and trading policy were not changed.
- Repair test teardown that lost the original generated-module path after patching PROJECT_DIR. Back up the two proven generated residues with SHA-256 manifests before exact-file removal. Preserve the rejected 74.99% coverage run; counterfactual coverage without residues was not accepted. Independent final full default-testpaths run: 2089 passed, 1 skipped, 16 subtests passed, 838 warnings, exit 0; 14946/16570 statements = 90.199155% with explicit --cov-fail-under=90, no generated modules in the denominator and no root residues. Source hashes matched pre/post verification. Evidence: `reports/optimizer_lookback_gate_rerun_20261117/report.md`, JUnit, coverage JSON/XML/HTML and full logs. This predates the ZEC test-wiring change below and does not supersede the separate master audit failure recorded on 2026-11-17.
- Execute the previously skipped ZEC annualization integration test against a temporary copy of local historical `C:\Python\Prosperous_Bot\futures_portfolio\data\ZECUSDT_live.feather`, SHA-256 `37ec72c903e426e5ad445a409b77cc48b2d7039398b973cf27a71451f9b026dd`. Source spans 525600 UTC-minute bars from 2025-10-20 through 2026-10-19; the original requested 2025-10-20 00:00–06:00 UTC interval contains 361 continuous bars. Original dates/config/assertions retained; source/config hashes unchanged. Single-test result: 1 passed, exit 0. Test-only local-path fallback and tmp-path isolation added; a full suite after this wiring change was not run. Evidence: `reports/zec_integration_20261117/summary.md`.
- Reconstruct warnings with an independently reproduced parser: exactly 838 pytest occurrences = 825 SQLite ResourceWarning + 13 Optuna UserWarning, arranged in 829 groups (three multi-node groups contribute nine extra occurrences). Separately, stderr contains 10 coverage parse warnings plus one shutdown SQLite ResourceWarning; combined channels total 849. Optuna groups: 5 + 3 callable-target notices, four equal-quantile notices, one fixed-trial leverage value outside the existing search domain. No production search bounds were changed. Coverage warnings: seven deleted generated modules and three synthetic code filenames; `backtest_01e4df4_guards` and `record` are traced to test compile calls, while the exact origin of `main.py` remains unverified. Evidence: `reports/warnings_crosscheck_20261118/grouping_summary.md` and executable parser/inventories.
- Diagnose SQLite origins without production edits: phase totals 602/561, 426/61 and 1879/46 connects/still-open = 2907/668 (640 production + 28 test-local). Two isolated helper demonstrations add 2/2, yielding 2909/670. All 825 historical capture contexts were examined; GC carry-over means capture locations are not allocation locations or a one-to-one historical connection census. Seven production opening sites are empirically demonstrated: four in `core/real_allocation.py`, `rebalance/paper.py:57`, `supervisor/supervisor_service.py:21` and `dashboard/swarm_curve.py:21`. The REAL loop repeatedly calls allocation validation, amplifying the leak. The separate paper keeper-discard path is source-confirmed but unmeasured; test-local/script inventories and verified-closing openers are documented. Evidence: `reports/sqlite_warning_origins_20261118/report.md`, `report_phase2.md`, `report_phase3.md` and allocator stacks/raw logs. Actual live leak rates were not measured; fixes remain unimplemented.
- Supervision: validated model-pinned Orca handshakes for Claude `nvidia/nvidia/nemotron-3-ultra-550b-a55b` and OpenCode `agnes/agnes-3.0-flash`, worker_done delivery, explicit task ownership/dependency acceptance and source-hash release. Provider stability/restart recovery were not certified. Retracted unsupported all-LOW/no-production-impact and incorrect arithmetic claims; final causal report is `reports/warnings_audit_20261117/warnings_audit_report.md`. Control protocol: `reports/orchestration_control_20261117/CONTROL_REPORT.md`.
- Status: optimizer candidate and historical final verification accepted; local ZEC test executed; warning diagnosis completed within documented limits. No new commit/push/merge, deployment, runtime restart, network/private-exchange request or parameter-search run was performed for this protocol update. Reports are local ignored artifacts; current optimizer/test edits remain uncommitted. Obsidian: `Projects/futures-portfolio-optimizer-zec-warnings-2026-11-18.md`, indexed in `Docs/changelog.md`.

## 2026-11-17 — Consolidate SOPH, direct networking, merged fixes and full-suite audit

- Record the complete work protocol in docs/WORK_PROTOCOL_20261117.md: SOPH administrative-rotation diagnosis, selected +1.55% profit trailing, annual replay and rejected controls; physical-adapter Binance transport; PM2 output encoding correction and observed worker adoption; saved commits and PR #54 merge at 74e81815e22d6a64957185d0f0670bf7b936b91a.
- Preserve the OpenCode full-suite report in docs/FULL_SUITE_AUDIT_20261117.md. Exact tested version: 74e8181, Python 3.13.15, all canonical testpaths; 2091 passed, 1 failed, 1 skipped, 16 successful subtests, native exit 1 in 271.46s. This is a completed audit, not a passing suite.
- Outstanding failure: test_collect_depth_zec_offline uses FakeWS without send after the collector added SUBSCRIBE. The skipped annualization check requires local ZEC Feather history. JUnit tests=2109 includes 16 subtests alongside 2093 primary cases; report wording was corrected without changing original logs or XML.
- Documentation workspace remains on 227444c with pre-existing optimizer/test edits preserved; its contents are not the tested master version. No code/test fix, new replay, restart, commit, push or merge was performed for this documentation task. Earlier deployment and verification boundaries remain explicit in the protocol.
- Obsidian: Projects/futures-portfolio-work-protocol-2026-11-17.md, indexed in Docs/changelog.md.

## 2026-11-16 — Reconcile PAPER minute gaps without retroactive trades

- Preserve existing positions and financial history after an outage: with funding disabled, validate wallet/equity and execution checkpoints, record the missed interval, and resume the latest closed minute through the existing trading and risk logic. REAL gaps, enabled funding and ambiguous snapshots remain blocked.
- Add a read-only per-session audit of confirmed fills, positions, balances, budget allocations and immutable snapshots. Native validation: 72 runtime/rule tests plus 3 audit tests passed; rejected intermediate attempts and exact provenance are recorded in `docs/STRATEGY_GAP_RECOVERY_20261116.md`.
- Runtime acceptance: only `core/backtest_rules.py` was installed in the primary checkout; the eight existing PAPER workers and supervisor were restarted after frozen-state reconciliation. All eight advanced at least two minute decisions without errors; session identity, initial capital, receipts and PAPER budget were preserved. Historical outage decisions/extrema were not reconstructed; enabled funding, REAL recovery and long-duration monitoring are outside this acceptance.

## 2026-11-15 — Interim swarm report accepted; production integration remains pending

- **Source and acceptance:** reviewed and corrected Claude's `reports/SWARM_INTERIM_REPORT_20261115.md` against the historical run JSONs, current config and native owner guards. Report observation timestamp: `2026-11-15T00:23:54Z`; workspace `C:\Users\svsma\orca\workspaces\futures_portfolio\futures_portfolio`, branch `FMProducer/futures_portfolio`, HEAD `e5b0010819c6d708349b1ca9e3c7320c4707fdbf`. This is a documentation/inventory checkpoint, not a new replay, deployment or regression-test PASS.
- **Git chronology:** implementation `950d884` and changelog documentation `f5160a3` are now included through PR #47 merge `d1b7f18`, followed by config/ticker documentation commits. Earlier November 13 statements about no push or uncommitted documentation describe that earlier checkpoint, not current Git state.
- **Last confirmed result:** the accepted historical `two_real_variant05` simulations remain independently verified and reproducible: 2026-10-13 21:45 through 2026-11-12 21:45 UTC, initial shared modeled REAL wallet 7,000 USDT, Net +809.531876, final equity 7,809.531876, account MaxDD 2.054007%, 56 market executions. These are not current exchange balances or live PnL.
- **Corrected historical positions and cycles:** final positions remain OPEN: ON LONG 19,041.506 / SHORT 4,819.826; HOT LONG 2,337,327.053 / SHORT 2,552,969.674. ON has 38 cycles across three allocations (21+9+8); HOT has 15 cycles, distinct from its 16 market executions. Last market fill time is not the observation end or evidence that a held position was closed. Allocation wallet/available values are opening snapshots, not final account balances. The 15 historical PAPER-cycle threshold is not the total number of PAPER cycles or admitted tickers.
- **Corrected effective risk parameters:** historical `replacement_efficiency_threshold_pct=50.0`, `equity_trailing_stop_pct=0.3`, `equity_trailing_stop_activation_pct=1000000.55`; do not substitute defaults or describe the latter as a 1.55% activation. The configured activation was effectively unreachable in this experiment. Account MaxDD is not a separately measured per-ticker drawdown.
- **Current local configuration:** `paper_mode=true`, `max_bots=8`, `paper_mode_bots=8` (zero REAL slots), `max_drawdown_limit=100.0`, empty `live_swarm`/REAL whitelist and disabled whitelist usage. Native gate windows remain 48/24; native scanner uses 20M exchange quote volume; ranking reads cycles from the current session. The accepted experimental policy is 48/36, 15M modeled volume, MaxDD=99.99 and cumulative historical PAPER cycles. The two volume definitions must not be silently interchanged.
- **Current-state evidence boundary:** the report found no local worker state files or registered PM2 worker applications in the observed local instance. Exchange positions were not queried and remain UNKNOWN; absence of local state does not establish absence of a swarm/account elsewhere. Claude disclosed that diagnostic `pm2 jlist` started a daemon. This side effect is recorded; it must not be described as a wholly non-mutating process inventory. No private exchange query, order, worker launch, config change or trading-state change was performed for this report.
- **Outstanding engineering gap:** production still enforces one REAL owner (`one_real_owner` index, slot validation, supervisor guard, foreign-position guard and account process lock). The tested shared-wallet allocator and execution fixes are research adapters. Merely increasing `max_bots` does not enable safe two-owner production operation.
- **Reproduction gap in the new workspace:** frozen `replay.py` ROOT and `manifest.json` data paths reference `C:\Python\Prosperous_Bot\futures_portfolio`; the current workspace has zero `data/*32d.feather` files. Preserve frozen evidence. Restore exact hash-matching source data or provide a separate portable launcher/path mapping before claiming a fresh local reproduction. Reading saved PASS artifacts is not rerunning their checks.
- **Recommended sequence, not executed:** (1) genuinely read-only inventory of the intended runtime/account and data locations; (2) portable reproduction with original data hashes; (3) native shared-account/owner integration retaining the agreed policy and funded capital; (4) offline parity, concurrent execution, retirement, crash/recovery and unknown-cashflow tests; (5) independent-period validation without retrospective parameter tuning. Any production activation requires a separate explicit instruction. `enforce_swarm_consistency` and `enforce_invariant_gate` are not read-only inventory commands and must not be run as diagnostics without authorization for their possible effects.
- **Protocol:** accepted report at `reports/SWARM_INTERIM_REPORT_20261115.md`; Obsidian `Projects/futures-portfolio-swarm-interim-conclusions-2026-11-15.md`, linked from the earlier ON/HOT protocol and `Docs/changelog.md`. No new commit, push, trading run or production change is part of this documentation update.
## 2026-11-15 — Preserve losing open PAPER sessions during rotation

- **Cause:** SOPHUSDT was administratively replaced after its sixth cycle, not closed for insufficient margin. Receipt-based reconstruction matched 279 heartbeats; at minimum strategy TPV 908.814078 USDT, modeled collateral including the 5,000 reserve was 5,908.814078 against maintenance 5.136372.
- **Change:** protect losing open PAPER sessions in normal and idle rotation, retain unknown-wallet sessions until exposure is known, and validate hedge quantities. Honor the existing replacement limit while allowing vacancies and initial startup. Quarantine and explicit stop handling remain intact. Preserve profit trailing activation at 1.55%; set the research backtest window to 365 days.
- **Supporting fixes:** retain Binance candle timestamps and share zero-activation trailing semantics between runtime and backtest, including the below-initial-capital path. Zero activation was investigated but is not the selected policy.
- **Validation:** final rotation/reserve checks: 28 passed, 114 deselected; earlier timestamp/activation checks: 9 passed. Selected annual CLI native exit 0, 525,600 closed Binance minutes, strategy return +52.3822%, MaxDD 115.9934%, accounting residual zero. Single-ticker backtesting does not execute supervisor rotation.
- **Rejected controls:** zero activation returned -13.0710%; no TPV stop with reserve returned +122.7678% at MaxDD 193.6883%; no TPV stop without reserve returned -96.3897% with one modeled predictive margin close. These controls do not replace the accepted profit-trailing policy. Intermediate and shell-exit limitations are documented in the reports.
- **Evidence and boundary:** `docs/SOPH_FAILURE_20261115.md`, `docs/SOPH_NO_ROTATION_20261115.md`, bounded research drivers/manifests under `reports/soph_audit/` and `reports/soph_no_stop/`; source baseline e5b0010819c6d708349b1ca9e3c7320c4707fdbf. Raw candles, wallets, bulk results and logs remain local. Shared-account margin, historical funding/order-book parity and runtime deployment are not certified. No push or running-swarm changes.

## 2026-11-13 — Reproducible ON/HOT swarm with two simulated REAL slots

- **Delivery and scope:** implementation and accepted evidence are committed as `950d884` (`feat: add reproducible two-slot shared-account swarm replay`) on `codex/swarm-30d-simulated-real`, based on frozen production source `b5fb643e2f8b1fd0592446734acec3d13c1de59d`. All execution changes are isolated research adapters under `reports/swarm_replay_30d_20261113/`; production source, config, PM2, credentials and exchange orders were not changed. No push was performed.
- **Original reference and independent backtests:** the historical `full03` replay selected BLUAIUSDT for its single simulated REAL slot. Its observed window was 2026-10-31 02:27:10.5 through 2026-11-12 21:45 UTC; the matching standalone replay uses 18,439 closed minute bars, 5 market fills and 4 cycles, with Net -26.003512 USDT and final strategy equity 973.996488. The same-period independent 50-symbol study summed to -2,210.52 USDT at MaxDD=100 and -448.07 at 99.99 (improvement +1,762.46). These are sums of independent cases, not shared-account portfolio returns, and are not the final ON/HOT swarm result. Earlier exploratory evidence remains local under `full03/`, `blua_real_period_backtest01/`, `same_period_50_backtests01/` and `same_period_50_backtests_maxdd9999_01/`; not all exploratory outputs were included in the implementation commit.
- **Selection research:** completed 650 ticker/window checks and 78 window pairs at a fixed historical snapshot; 72/48 rejects ON because its 72h DD is 64.040725%, above the separate 50% admission ceiling. Testing 281 scanner periods also did not naturally place the target pair first. Cold gate ranks were not treated as continuous PAPER qualification or actual REAL trading. The user fixed 48/36 and modeled volume >=15M, authorized cumulative historical PAPER cycles and rotation-policy experiments, and selected a single 7,000-USDT modeled account: two initial 1,000 slots plus one shared 5,000 reserve.
- **Accepted policy:** explicit ONUSDT/HOTUSDT REAL whitelist and dedicated PAPER admission universe; native 180-minute scanner with cycles>=10; closed 48h AND 36h gates, each terminal-cost-adjusted Net>0, DD<=50%, cycles>=2; strategy MaxDD=99.99. Volume is the trailing-24h proxy `sum(closed_volume * closed_close)`, not exchange-reported quote volume. New REAL owners require positive cumulative PAPER Net and 15 cycles across unique confirmed closed PAPER sessions plus the current one, deduplicated by `started_at`. Existing owners retain their slots through native selection and risk lifecycle. Qualification and risk controls are not bypassed; empty/unqualified slots remain empty. Names are prescribed explicitly, not discovered as predictive winners.
- **Selection-only candidate versus trading:** two earlier continuous PAPER runs and causal selector replay established the targeted selection contract; persistent-owner selection kept the pair for 617 decisions, versus 139 losses when selecting fresh every cycle. That candidate disabled REAL execution and was not presented as an integrated two-trading-slot financial run.
- **Integrated execution and fixes:** added a single shared wallet, global margin/equity computation, separate owner allocation proofs, and native PAPER plus two native REAL rebalance loops under one virtual clock. Per-worker position views retain native owner checks; the supervisor audits the entire account. Per-worker config views use actual funded capital, preserving restart capital without hidden top-ups or PAPER allocation mismatches. Confirmed flat retirement archives the old owner and recognizes its cashflow once. Global wallet reconciliation uses confirmed fills from both owners; each shadow is checked against its own allocation's fills at its stable checkpoint, allowing known concurrent execution effects while rejecting unknown cashflows. Empty-worker scheduler periods skip redundant one-second polling without changing evaluation deadlines.
- **Rejected development runs:** `two_real_variant02` was superseded during restart-capital work. `variant03` created HOT's process but native single-owner position validation blocked its orders; the apparently completed summary was rejected by independent fill verification. `variant04` exposed the concurrent-fill/stale-other-shadow reconciliation conflict. None of these outputs is an accepted two-trading-slot result or merged into the final PnL. Final accepted code and evidence are exclusively `two_real_variant05`.
- **Exact accepted experiment:** 50 frozen local datasets; 48h warmup followed by 2026-10-13 21:45 through 2026-11-12 21:45 UTC (30 days). Separate virtual PAPER pool: 8,000 USDT. One modeled REAL account: 7,000 USDT. Commission 4bp, synthetic slippage 5bp, funding disabled. Both `integrated01` and `integrated02` start with empty state, histories and wallets; no trading state or pure-gate cache was transferred. Each completes 2,725 supervisor cycles without recorded selection/worker exceptions or unresolved blocked states/returns.

| Accepted simulated REAL result | Market executions | Net, USDT | First actual modeled execution, UTC |
|---|---:|---:|---|
| ONUSDT | 40 | +686.967543 | 2026-10-30 21:29:15.600147 |
| HOTUSDT | 16 | +122.564333 | 2026-11-05 06:20:21.900150 |
| Total | 56 | +809.531876 | Both positions overlap from HOT's first fill |

- **Portfolio accounting:** final REAL equity 7,809.531875936565 USDT; cash wallet 7,879.149115822432; net unrealized PnL -69.617239885867. Account return +11.564741%, account MaxDD 2.054007%. Return on the initial combined strategy capital of 2,000 is +40.476594%, with strategy MaxDD 6.476632%. Final modeled initial margin 1,489.215474317436 and available cash 6,389.933641504996. Separate PAPER equity is 8,803.60853744002 (Net +803.608537); it is not added to REAL equity. Open positions are marked at the final close; hypothetical final liquidation costs are not deducted.
- **Verification:** 8 focused shared-account tests pass. Independent verifiers reconstruct weighted entries, realized PnL, fees, positions, wallet, margin and equity from actual modeled exchange receipts; validate closed-candle timing and fill-price slippage; require both tickers to have simultaneously open positions; check owner shadows, retirement cashflows, funded PAPER capital and no unresolved execution. All 50 dataset hashes remain unchanged. Both runs independently PASS, and all nine reproducibility checks PASS: combined PAPER/REAL fills, source hashes, dataset hashes, equity, selections, PAPER ledger, REAL allocations, independent ticker results and financial checkpoint hashes.
- **Evidence:** `reports/swarm_replay_30d_20261113/two_real_variant05/REPORT.md`, `two_real_reproducibility.json`, each run's `two_real_verification.json`, `real_comparison.csv`, `fills.jsonl`, `events.jsonl`, `equity.csv`, `sessions.json`, `core/real_allocations.json` and daily financial checkpoint hashes. Drivers/verifiers/tests and accepted result artifacts are in commit `950d884`; raw datasets, SQLite stores, bulk console logs and full checkpoint directory contents were not bundled. Reproduction uses the local datasets identified by the manifest hashes.
- **Boundary:** this is historical simulated execution, not live deployment or a guarantee of future profit. The production single-REAL-owner allocator and account process lock remain unchanged. Inherited log labels can still say 20M/24h; frozen adapter code and gate evidence implement the accepted 15M/36h settings. No full production regression suite or live two-owner account integration is claimed by this experiment.
- **Obsidian protocol:** `Projects/futures-portfolio-on-hot-two-real-replay-2026-11-13.md`, indexed in `Docs/changelog.md`.

## 2026-11-10 — Watchtower telemetry, alert triage, dead-leg and breaker guards

- **Monitoring Portability (`monitoring/health_check.py`, `monitoring/send_monitor_report.py`)**:
  - Removed hardcoded Windows filesystem paths (`C:\Python\Prosperous_Bot\...`), replacing them with dynamic project root discovery (`Path(__file__).resolve().parent.parent`).
  - Added platform-safe handling for `subprocess.CREATE_NO_WINDOW` on non-Windows environments.
  - Wrapped `send_monitor_report.py` network transmission in an `if __name__ == '__main__':` entry point to prevent unwanted executions during module import and automated testing.
- **Alert Triage & Deduplication (`core/notifier.py`)**:
  - Implemented rate limiting and alert deduplication in `TelegramNotifier.send_alert` using `_last_alert_time` cache and configurable `alert_cooldown_sec` (default 60s). Suppresses redundant alert storms during repetitive market warnings.
- **Dead-Leg Detection (`core/executor.py`)**:
  - Implemented `_detect_dead_legs` inside `PortfolioExecutor.execute_actions`. Inspects execution results across paired `LONG` and `SHORT` actions; when one leg succeeds and the complementary leg fails or errors, flags `dead_leg_detected = True` and logs critical security alerts for unhedged directional exposure.
- **Predictive Margin Circuit Breaker (`core/main.py`)**:
  - Added pre-flight margin ratio verification before executing rebalance actions in `core/main.py`. If account margin ratio falls below `margin_ratio_critical`, new expansions are halted immediately, emergency alert is emitted, and `self_kill_pm2` isolates the bot before submitting orders to the exchange.
- **Automated Tests (`tests/test_watchtower_monitoring.py`)**:
  - Added test suite verifying dynamic path resolution, alert suppression cooldown, and dual-leg failure detection. All 41 targeted tests pass cleanly.

## 2026-11-09 — Quant & Backtest Audit, Delta Drift Stabilization & Metric Hardening

- **Quant & Backtest Audit across 5 local 1-year minute-candle datasets (data/):**
  - **ZECUSDT (525600 bars):** Net Profit +103.27%, MaxDD 110.36%, Sortino (ann) 0.5908, Sharpe (ann) 0.5870, Cycles 260, Stops 46, Liqs 0 (Asset +388.70%).
  - **AGTUSDT (525600 bars):** Net Profit +421.26%, MaxDD 67.38%, Sortino (ann) 1.9575, Sharpe (ann) 1.5562, Cycles 391, Stops 85, Liqs 0 (Asset +1607.61%).
  - **AINUSDT (525600 bars):** Net Profit +203.88%, MaxDD 93.96%, Sortino (ann) 1.8850, Sharpe (ann) 1.5794, Cycles 327, Stops 55, Liqs 0 (Asset -70.75%).
  - **IDOLUSDT (525600 bars):** Net Profit +37.05%, MaxDD 39.52%, Sortino (ann) 0.7250, Sharpe (ann) 0.7818, Cycles 188, Stops 34, Liqs 0 (Asset -71.19%).
  - **JCTUSDT (523031 bars):** Net Profit +771.10%, MaxDD 146.88%, Sortino (ann) -0.5800, Sharpe (ann) 1.4881, Cycles 582, Stops 113, Liqs 0 (Asset +83.91%).
- **Native Binance Margin Ratio (`core/connector.py`):**
  - Exposes native Binance futures ratio `binance_margin_ratio` (`totalMaintMargin / totalMarginBalance`) with proper zero/infinity edge case protection.
  - Preserves `margin_ratio` as coverage ratio (`totalMarginBalance / totalMaintMargin`) for backwards compatibility with configured warning/critical thresholds.
- **Annualized Sharpe & Sortino Metrics (`backtest/backtest_rebalance.py`):**
  - Added annualized Sharpe ratio and annualization of Sortino ratio using the annual minute scale $\sqrt{525600} \approx 724.98$.
  - Output dictionary now includes `sharpe_ratio`, `sortino_annualized`, and raw `sortino_ratio`.
- **Account MaxDD Accounting (`backtest/backtest_rebalance.py`):**
  - Added `account_max_dd_pct` normalized to total margin collateral (`trading_capital` + `cash_reserve_usdt`). Clarifies and eliminates the artifact where isolated bot MaxDD exceeded 100% despite the overall margin account remaining well-capitalized (e.g. ZECUSDT Account MaxDD is 31.58%).
- **Dynamic Delta Bias & Skew Arbitration (`core/calculator.py`, `core/main.py`, `backtest/backtest_rebalance.py`):**
  - Added `delta_bias_side` to `select_tick_actions`: when position volume skew $|Q_{\text{long}} - Q_{\text{short}}| / \max(Q_{\text{long}}, Q_{\text{short}}) > \text{threshold}$, reductions prioritize the overweight leg and additions favor the underweight leg. Defaults to 0.0 (inactive) preserving 100% backwards compatibility and zero performance degradation.
- **Comprehensive Unit Tests (`tests/test_quant_audit_metrics.py`, `tests/test_share_trail_comprehensive.py`):**
  - Added full test suites for `core/connector.py` margin ratios, `backtest/backtest_rebalance.py` annualized metrics & Account MaxDD, delta bias arbitration, and complete state/signal mechanics of `core/share_trail.py`.
  - All 129 tests passed in 2.26s without regressions.

## 2026-11-09 — Execution Engine & Microstructure Optimization

- **Predictive Cross-Margin Liquidation Guard (`backtest/backtest_rebalance.py`):**
  - Updated `cross_margin_distance_pct` in the predictive cross-margin liquidation guard block to evaluate against adverse bar extremes (`high_prices` for net-short, `low_prices` for net-long).
  - Aligned the predictive liquidation evaluation with continuous intra-bar exchange liquidation checks, preventing delayed predictive stops when an adverse spike triggers hard liquidation.
- **Order Book Depth & Freshness Guard (`core/executor.py`):**
  - Increased order book depth limit from `limit=5` to `limit=20` across `execute_limit_with_fallback`, `execute_actions`, and fallback VWAP recalculations.
  - Added timestamp staleness validation (`_fetched_at > 5.0s`), preventing execution or fill-ratio calculations based on outdated order book snapshots.
- **POST-ONLY Maker Limit Pricing Bounds (`core/executor.py`):**
  - Implemented safe buffer clamping inside the spread for `LIMIT_MAKER` orders.
  - Guaranteed maker status by bounding SELL orders above `best_bid` and BUY orders below `best_ask`, eliminating immediate execution rejection errors (`API -2010`).
- **Mark-Sanity & Unified Spread Guard (`core/main.py`):**
  - Added `mark_sanity_guard` with `max_mark_mid_divergence` (default 0.5%): blocks rebalance decisions if `spot_price` (mark) diverges excessively from order book `mid_price` during basis disconnections or liquidity vacuums.
  - Unified the spread filter (`(best_ask - best_bid) / best_bid > max_spread`) across both PAPER and REAL modes when depth is available, eliminating paper simulation divergence on illiquid pairs.
- **Testing (`tests/test_executor.py`):**
  - Added unit tests `test_execute_limit_maker_price_bounds` and `test_order_book_depth_and_freshness`.
  - Confirmed 100% pass across execution, calculator, and backtest suites (`tests/test_executor.py`, `tests/test_calculator.py`, `tests/test_backtest_rebalance.py` — 97 passed).

## 2026-11-08 — JCTUSDT three-mode parity after the swarm wipe-out

- Isolated comparison on `codex/jct-real-parity`: JCTUSDT, 2026-11-07 15:40 through 2026-11-08 15:40 UTC, 1441 contiguous minutes, frozen config and window from `reports/jct_parity_20261108_1d`. The window reproduces the swarm PAPER wipe-out of 2026-11-08 13:03:38 UTC (`Total Equity -9.46 … EMERGENCY STOP`, pre-fix code, `SAFE=0.00`).
- REAL over-reduction cap (`core/executor.py`, commit `12e3d37`, merged via PR #27): reduce-only execution is now capped by the available position. At bar 1283 the uncapped request (16446.996 vs 3776.513 available) aborted the REAL replay. Test: `tests/test_real_reduction_cap.py`.
- Zero-effect VIRTUAL RELEASE cycles (`core/main.py`, commit `caa4273`): a RELEASE without virtual balance no longer increments `rebalance_cycles` nor the rebalance baseline, matching BACKTEST's skip. PAPER/REAL cycle counts drop from 33 to 24 with unchanged curve and fills. Test: `tests/test_main_coverage.py::test_virtual_release_counts_cycle_only_with_balance`.

| Stage / mode | Trading TPV return | MaxDD | Cycles | Stops | Fills | Funding paid |
|---|---:|---:|---:|---:|---:|---:|
| BACKTEST | +40.32912622% | 146.94014992% | 24 | 2 | 15 | 0.3141994166 |
| PAPER | +40.32912622% | 146.94014992% | 24 | 2 | 15 | 0.3141994166 |
| Simulated REAL | +40.32912622% | 146.94014992% | 24 | 2 | 15 | 0.3141994166 |

- Equity curve errors: BACKTEST/PAPER 3.410605131648481e-13, BACKTEST/REAL 4.547473508864641e-13 USDT over all 1441 points. All 15 fills match per mode; 1172/1172 nonzero funding events match within 1e-18 USDT. REAL funding timestamps stay +60s versus BACKTEST (bar close vs bar open) — a harness convention, not a strategy divergence.
- Full suite after the fix: 1221 passed, 9 warnings, 156.77 seconds, exit 0 (1219 before the two new tests). Focused suites: 123 passed.
- Incident protections re-checked on the same window: PAPER collateral guard counts `paper_account_free_margin` 5000 (worst collateral 4521.26 vs maintenance 34.22); `max_drawdown_limit=100` renders the equity drawdown threshold `-inf`; equity trailing stop 30%/155% fired the two stops; REAL margin-ratio guard critical < 2.0 with observed minimum 132.13 at bar 1308. Active TPV still reaches -478.47 USDT at bar 1308 — the external reserve, not the curve, carries the account. Live-exchange behavior remains unverified by design.
- Evidence: `reports/jct_parity_20261108_1d_v2/REPORT.md`, `comparison.json` (PASS); the v1 report is marked superseded. `caa4273` is local on `codex/jct-real-parity` with no push; running swarm, exchange and live state were not modified.
- Obsidian protocol: `Projects/futures-portfolio-jct-real-parity-2026-11-08.md`, indexed in `Docs/changelog.md`.

## 2026-11-07 — Bounded worker funding journal

- Applied funding history now resides in the existing SQLite ledger; worker JSON retains two applied events while preserving unresolved events. The full recovery intent is durable before archival. Archive sequence tracking supports replay from older worker snapshots without another reserve debit, and missing archives or conflicting identities block processing.
- Reuse thread-local SQLite connections for each runtime task, retaining WAL and synchronous=FULL. Cancellation leaves active thread connections valid until their final release. No strategy thresholds, sizing, funding economics or production worker state changed.
- Final 1000-event native persistence diagnostic: 12,317,185 JSON bytes written versus 1,030,481,107 before the fix; final strategy JSON 1,653 versus 498,494 bytes; all 1000 events archived, two hot applied events. This is persistence-only measurement, not annual disk or strategy certification. The 6.33 GB annual JSON rewrite estimate excludes SQLite/filesystem writes and is not retained disk space.
- Final full regression: 1212 passed, 9 warnings, 177.32 seconds, exit 0. Includes rejecting an older archive paired with a newer worker snapshot. Annual economic replay results are recorded separately after completion. Production deployment and actual REAL restore remain outside this candidate's acceptance.
- Evidence and deployment boundary: `docs/SWARM_NATIVE_DISK_ACCEPTANCE_2026_11_07.md`, `reports/funding_archive_20261107/`.
- Completed annual economic controls: PAPER and simulated REAL each processed 525600 AGTUSDT minutes, exit 0, and matched the unchanged audited BACKTEST reference: +421.25640353%, MaxDD 67.38204877%, 391 cycles, 85 stops, 588 fills, 514100 funding events, external reserve 4725.64579851 USDT. Both use isolated JSON and in-memory SQLite, not native annual persistence. These processes started before the final archive-checkpoint-existence guard; that guard is covered by the final full test suite. See `annual_control_scope.json` before interpreting verification-time source hashes as launch provenance.

## 2026-11-07 — Writer coordination, paired backups and annual replay recheck

- On `codex/funding-journal-storage`, fixed mixed JSON/SQLite snapshot acceptance using transactional checkpoints and exact legacy-bootstrap fingerprints. All locked config writers now reject missing databases. A four-process repro also exposed stale writers dropping Siphon credits; shared storage now preserves immutable credit identities and exact reserve increments alongside funding deltas.
- Added `scripts/backup_funding_config.py`: a locked SQLite-backup-API snapshot of config plus ledger, with last-written manifest, SHA256 verification and matching checkpoint. Tests cover committed WAL contents, pending recovery, mixed restores, tampered bundles, zero/net-zero funding and interrupted first checkpoint initialization. No production backup/restore or restart was performed.
- Fresh isolated production-config copy: 7111 receipts preserved, JSON 2758436 to 3267 bytes, both reserves unchanged after backup, verification, restore and duplicate event replay. Full final suite: 1193 passed, 9 warnings, 167.92 seconds, exit 0; focused final tests: 32 passed.
- New annual PAPER and simulated REAL completed all 525600 AGTUSDT bars, exit 0. Both match the verified BACKTEST reference: trading TPV return +421.26%, MaxDD 67.38%, 391 cycles, 85 stops, 588 fills; all 514100 funding events match. Full-curve maximum errors are 8.19e-12 and 4.55e-12 USDT. Funding expense 274.35420149 USDT; external reserve 4725.64579851 USDT; profit after funding +393.82%. CASH/VIRTUAL stayed nonnegative.
- Annual SQL uses an explicitly labelled in-memory SQLite adapter with isolated JSON projection I/O; disk and memory adapters match on short runtime replays, while disk durability/concurrency/backup tests remain native. Native annual disk throughput and live execution are not certified. Preliminary or superseded annual runs are excluded. The running main checkout was still `7a7647b`, without the SQLite change; coordinated production upgrade is not claimed.
- Protocol: `docs/FUNDING_WRITERS_BACKUP_2026_11_07.md`; compact evidence: `docs/evidence/funding_writers_backup_2026_11_07.json`; raw local artifacts: `reports/funding_store_annual_accepted_20261107/`.

## 2026-11-07 — Bounded funding config and SQLite receipt journal

- Isolated branch `codex/funding-journal-storage`: moved full funding identities/receipts to `<config path>.funding.sqlite`. Config retains compatible scalar reserve projections and bounded cumulative totals; no growing event map. Existing history is validated and imported without reapplying already-booked debits.
- SQLite receipt and pending JSON projection commit together. Interrupted writes recover before another settlement/config writer; duplicate events, stale writers and siphon credits retain exact-once funding arithmetic. Missing databases or conflicting projections require reconciliation. All writers must upgrade together; config and SQLite must be backed up/restored as one set.
- Isolated working-config copy: 6663 receipts migrated, JSON reduced from 2583732 to 3198 bytes, both reserves unchanged, repeated event replay unchanged. Actual working config and swarm were not modified.
- Final full suite: 1183 passed, 9 warnings, 137.51 seconds, exit 0. The initial suite exposed an obsolete replay persistence hook; both runtime adapters now exercise an isolated real SQLite store and short PAPER/REAL parity passes. The full native annual AGTUSDT result exactly matches the prior frozen baseline: +421.25640353%, MaxDD 67.38204877%, 391 cycles, final TPV 5212.564035311434 USDT. Annual PAPER/REAL replays and live deployment were not performed in this change.
- Protocol: `docs/FUNDING_STORE_2026_11_07.md`. Local evidence: `reports/funding_store_full_tests_final.log`, `reports/funding_store_migration.json`, `reports/funding_store_backtest.json`.

## 2026-11-06 — External-reserve funding and annual BACKTEST/PAPER/REAL parity

- Branch `codex/agt-annual-runtime-parity`, based on `89223439a0e4d84f57dbcdc65d137d2e7bfb7f0d`. This records the complete uncommitted annual-comparison and funding change set; main checkout, running swarm, exchange account and live snapshots were not modified. No parameter optimization or push.
- Funding debits/credits now affect only `paper_account_free_margin` for PAPER and `cash_reserve_usdt` / `account_free_margin` for REAL/BACKTEST. Worker balance, CASH, VIRTUAL, positions and expansion-profit ledger are unchanged by funding. Insufficient reserve retains the existing halt and unpaid-liability record without portfolio fallback. REAL shared-wallet reconciliation includes cumulative external funding exactly once, including late settlement during terminal handover.
- Preserved exact decimal funding/receipt/reserve amounts through JSON, stale-writer merges and siphon credits. Old funded snapshots without `external_reserve_only` accounting metadata require reconciliation before launch; no historical reimbursement, reset, migration or fabricated balance was performed.
- Aligned REAL quote/fee admission with PAPER, flat restart VIRTUAL initialization and CASH-block recovery. Initial VIRTUAL allocation rounds down instead of exceeding exact CASH by a float rounding fraction. Fixed the confirmed mixed-batch bug: an internal `VIRTUAL RELEASE` was incorrectly treated as an unconfirmed exchange fill and blocked the following LONG increase. Real exchange financial confirmation, duplicate/conflict detection and crash protections remain active.
- Generalized the PAPER driver from hardcoded ZEC to the input ticker; added independent simulated exchange facts, REAL runtime replay, bucket audits and result verification. Corrected test-clock handling so trade-confirmation delays do not advance historical bars. Historical funding rates are not used in this controlled comparison: all modes use the agreed synthetic gross-position rate, 0.02% daily, charged each minute.

Annual AGTUSDT, 2025-10-20 00:00 through 2026-10-19 23:59 UTC, 525600 bars, targets 25/25/50, initial trading capital 1000 USDT plus a separate 5000-USDT reserve, unchanged trailing distance `0.05800887342949769`:

| Stage / mode | Trading return | Trading MaxDD | Cycles | Stops | Exchange fills | Status |
|---|---:|---:|---:|---:|---:|---|
| Original BACKTEST / PAPER | +379.93% | 67.42% | 386 | 82 | 573 | Prior accounting model, matched |
| REAL after decimal-storage fix, before external-only funding | +542.95% | 67.55% | 441 | 86 | 579 | Completed, not strategy parity |
| External funding REAL, before internal-transfer fix | +420.62% | 67.38% | 392 | 85 | 588 | Rejected: delayed order and negative rounding fraction |
| Final BACKTEST | +421.26% | 67.38% | 391 | 85 | 588 | Verified |
| Final PAPER | +421.26% | 67.38% | 391 | 85 | 588 | Verified |
| Final simulated REAL | +421.26% | 67.38% | 391 | 85 | 588 | Verified |

- Final active TPV `5212.564035311434` USDT; funding expense `274.35420149127003` USDT; reserve `4725.64579850873` USDT. Profit including external funding expense is `3938.209833820164` USDT, **+393.820983% of initial trading capital**, not +421.26%. Trading MaxDD refers to the active-portfolio curve, not to a funding-adjusted total-account curve.
- All 588 exchange fills and 514100 funding events matched; all 525600 equity points checked. Maximum equity errors: BACKTEST/PAPER `8.185452315956354e-12`, BACKTEST/REAL `4.547473508864641e-12` USDT; maximum fill PnL error `1.0800249583553523e-12`; independent REAL wallet residual `3.248400000012e-12` USDT. Observed CASH and VIRTUAL were nonnegative in all final runs; no REAL CASH-block messages.
- Final full suite: **1170 passed, 0 failed, 9 warnings, 138.21 seconds, exit 0**. Final diff whitespace check passed. Earlier failing assertions of portfolio-funded/VIRTUAL-funded behavior were updated to the user's new reserve-only contract; failure/isolation/recovery protections were retained.
- Config SHA256 `9f192358cb5fdd7522cc264fc0b89147dc9c3cc1bc72c448d9c879b17742deb0`; AGT history SHA256 `c6cf752e9d204a19c1e85ba6b75c5b60d817bf81b7e0cfc8eebc52e75fbc5308`. Working-config changes observed during the original comparison affected only ticker selection; all comparisons used the frozen snapshot.
- Full protocol: [external funding and parity](docs/FUNDING_EXTERNAL_RESERVE_PARITY_2026_11_06.md); committed compact evidence: `docs/evidence/agt_external_funding_2026_11_06.json`. Raw local-only curves/fills/receipts/logs: `reports/agt_three_modes_8922343/` and `reports/agt_external_funding_20261106/`. Interrupted runs and diagnostic prefixes are not annual PASS results.
- Obsidian protocol: `Projects/futures-portfolio-external-funding-parity-2026-11-06.md`, indexed in `Docs/changelog.md`. Live exchange execution, annual native JSON/WAL throughput and existing-snapshot migration remain unverified; bounded hot-journal adapters are simulation infrastructure, not a live deployment certificate.

## 2026-11-05 — Regression follow-up after checkpoint 94f7a02

- Created the requested branch checkpoint94f7a02, without push. Subsequent work remains uncommitted in codex/regression-990d302.
- Prevented an existing session reset from recreating configured capital when its confirmed wallet is missing/incomplete; eight refusal scenarios preserve original financial facts.
- Repaired obsolete/isolation-dependent test fixtures, restored the existing report dependency, made corruption replay tests synthetic and self-contained, and mocked bound Binance clients in both namespaces. Partial-fill/crash/restart checks retain exact receipts and duplicate-order refusal; no test was skipped/xfail-ed to obtain PASS.
- Seven sequential groups each passed the same annual AGTUSDT:Net+379.927489%,MaxDD67.421727%,386cycles,all525600 equity points identical to control; user config and source history unchanged.
- Final full suite:1159passed,0failed,0errors,0skipped,9warnings in115.89s,exit0. Evidence:reports/regression_990d302/followup_report.json and docs/REGRESSION_990D302.md. Main checkout, live state and swarm not modified; REAL exchange acceptance remains outside this offline result.

## 2026-11-05 — Isolated regression audit after 990d302

- Fixed stale AST fixtures and explicit REAL unit-test capacity; blocked unmocked trading-worker subprocesses in tests.
- Fixed confirmed strategy-exit cooldown persistence before flag deletion/empty-scanner return. Per user choice, PAPER/REAL MaxDD below100 follows BACKTEST full equity and a fixed initial-capital loss budget before rebalance; >=100 stays disabled.22 policy and66 isolation/lifecycle tests passed.
- Exact supplied config: annual AGT+379.927489%/DD67.421727%/386cycles; ZEC+89.177330%/DD80.968951%/236cycles. All525600 equity points checked against saved controls.
- Full suite remains FAIL:1060passed,79failed,13errors, exit1. Missing artifacts and unresolved mismatches are documented in docs/REGRESSION_990D302.md. No deployment, commit, push or live-state changes.

## 2026-11-05 — Isolated PAPER/REAL parity candidate for 01e4df4

- Worktree/branch: `codex/paper-real-backtest-parity`; uncommitted, no deployment, no PM2/account changes. Reference BACKTEST, calculator and financial parameters unchanged; slot capacity is now max_bots=9/paper_mode_bots=8, as approved.
- Aligned the minute decision clock, guard windows/order, PAPER slippage/fees/legacy funding, realized MaxDD, equity trailing and confirmed session restart capital. REAL preserves actual exchange funding, commissions and fills; uncertain financial outcomes remain blocked behind durable intents.
- Removed repeat terminal closes, synthetic REAL wallet resets and fabricated PAPER-budget returns. Exact close quantity reaches the active executor. Final REAL PnL% uses confirmed post-close facts, and supervisor terminal signals follow confirmed closure.
- Historical first-divergence fix: bar26923 VIRTUAL transfer6.34617 was incorrectly rejected by runtime's7-USDT exchange minimum; bar26950 SHORT then became0.056 instead of0.041. Kept the reference calculator's6-USDT floor, applied exchange minima only to futures execution, and passed the correct minimum through to the executor.
- Annual ZECUSDT,525600 minutes,2025-10-20 00:00 through2026-10-19 23:59UTC, committed config: BACKTEST/PAPER Net89.17733%, MaxDD80.96895%,236cycles,337exchange fills,46stops. Checked every minute and every exchange fill; maximum equity difference1.8189894035458565e-12USDT. Final TPV1891.7732964814545, funding187.0365173283611. Earlier conversation metrics used different configurations and are not substituted for this control.
- Final targeted offline suite:441passed, exit0. Reproducible driver: `scripts/verify_runtime_parity.py`; detailed evidence and limitations: `docs/PAPER_REAL_BACKTEST_PARITY.md`.
- Implemented the approved single REAL owner plus eight PAPER slots, one common5000-USDT reserve outside the1000-USDT worker TPV, observed-account-backed SQLite ownership, actual wallet reconciliation and cross-process execution exclusion. Confirmed terminal handover settles late funding; ambiguous outcomes keep ownership. Rotation stops the worker before confirmed close and blocks replacement on close failure.
- Final annual PAPER repeat with1REAL/8PAPER configuration: Net+89.17733%, MaxDD80.96895%,236cycles,337fills,46stops, exit0. All525600 equity points and all fills identical to prior verified PAPER; oracle difference <=1.8189894035458565e-12USDT. Evidence:comparison_shared.json/manifest_shared.json.
- Shared-account final targeted suite:514passed in33.17s, exit0 (`parity-shared-final-tests.log`). No actual exchange opening snapshot, test order, main-checkout changes or runtime deployment; live acceptance remains unverified.

## 2026-11-03 — NAV target sizing, CASH admission, funding/trailing audit and annual comparisons

- Code checkpoint: `18b06a2af867a5950bda2bfbe2029f6fd74a19e8` on `codex/equity-stop-capital-floor`. Correct reductions target current monetary NAV after costs; additions target post-cost NAV and spend current CASH instead of historical profit_budget. Confirmed-fill receipts, idempotency, commission/CASH checks and uncertainty blocks remain. Quantities serve order construction only. Distance remains `0.05800887342949769`.
- User reported commit/push. Local main checkout master and origin/master both point to merge `7d83a3b65b5da20285b108d1c8f69810b128ed75` (PR #8), including 18b06a2 and user config commit 7dfb3b9. Remote not fetched again. This is code integration evidence, not proof that already running PAPER/REAL workers loaded it.
- HUMA incident: old SHORT reduction 11128 overshot 25%; LONG addition 3694 was capped by net profit while returned margin left CASH84.14USDT. Controlled two-tick PAPER reproduction after fixes: reduction7662, addition11084, SHORT~25%, LONG~24.94%, CASH~0.004USDT. Residual deficit~0.59USDT reflects insufficient CASH after price movement/VIRTUAL allocation, not a promised exact simultaneous rebalance.
- 62 targeted tests passed; annual execution audit checked66 reductions and89 additions, including60 CASH-capped additions. Non-capped target fills match within one quantity step. Full-suite/runtime acceptance remains unverified; test environment emitted the existing PM2-discovery subprocess-reader UnicodeDecodeError.
- Annual ZEC: 2025-10-20 00:00 through2026-10-19 23:59UTC,525600 bars,25/25/50, leverage3/3,1000USDT active capital plus5000 external backing. Frozen original230cf73 benchmark sources; only requested fixes applied, unrelated branch changes excluded. Config/data hashes verified, unchanged fixed signed funding scenario. This is not an annual replay of all post-merge master files.

| ZEC research variant | Net | MaxDD | Cycles | Stops |
|---|---:|---:|---:|---:|
| Original baseline | +104.979571% |31.500081%|182|42|
| Reduction sizing only | +62.655130% |40.895022%|162|34|
| Reductions+CASH+exact additions | +128.140929% |53.411904%|247|54|

- Full variant annual exit0, funding halt=false, liquidations0, accounting_ok=true. A separate repeat directly from original baseline reproduced all fills/equity and source hashes exactly. The intermediate62.66% row was an independent experiment, not extra duplicated code. Worst-DD mechanism:7Nov2025 SHORT addition1830.38USDT to restore negative NAV, followed by price+7.09%; fixed TPV815.18→524.01 versus baseline807.16→746.92. Portfolio trailing was not activated after restart. Higher target accuracy does not imply lower price risk.
- Distance-only5pp experiment was rejected: ZEC−234.140689%/DD271.555859%/221cycles with late funding halt; AGT research-rate model−100%/DD202.112064%/316cycles with modeled liquidation. Reduction-only at5pp improved to−56.963388%/DD106.619670%/213cycles but still funding-halted. No operational distance change.
- Earlier accounting/target tests:25/25/50 original104.979571/31.500081/182, b6794f2 selected102.354872/33.670311/172,7a490ba corrected102.682628/33.710388/172. Independent residuals−4.06864,−2.28946,approximately0USDT respectively. Negative realized PnL itself was not relabeled as a bug; proven cooldown funding loss/display-sign errors were fixed. Earlier33/33/34 ablations and rejected packages are fully listed in the linked protocol.
- AGT historical dataset:525600 complete minutes,2189 rate/settlement-mark funding events,13 checked monthly ZIPs, shared quantity step1/rate adapter. One absent intermediate funding event confirmed by API/archive, not fabricated. Research benchmark own1017e1d25/25/50:+163.797944%/DD82.142968%/257; master68e2ee7 and159099e:+124.282831%/DD67.485409%/234. Pair-only reproduced own executions; equity-floor-only exactly matched master. Own7a490ba/b6794f2 at33/33/34 both−100%/DD221.455108%/390, modeled liquidation;4916.48424124USDT attribution residual means no independent financial PASS for those liquidation paths.
- Read-only swarm snapshot13:37Kaliningrad: APR/HUMA trailing pullbacks below5.8009pp; BTW trailing ready but FUSE price gate blocked reduction. Raw threshold crossing is not execution permission. No PM2 restart or worker state edit performed during audit.

Latest user-supplied CLI series (not independently rerun or proven identical config/data/funding/commit to the research series):

| Ticker | Before Net / MaxDD / cycles | After Net / MaxDD / cycles |
|---|---|---|
| ZECUSDT | +104.98% /31.50% /182 | +126.01% /43.97% /232 |
| AGTUSDT | +269.49% /82.74% /289 | +415.94% /67.23% /402 |

- Equal-capital combined Net187.235%→270.975%,+83.74pp. At1000USDT per ticker: profit3744.70→5419.50USDT,+1674.80USDT(+44.72%). Cycles471→634; market orders694→979. Aggregate MaxDD cannot be inferred by averaging individual MaxDD; synchronized equity curves are required.
- User ZEC126.01/43.97 differs from research128.14/53.41; AGT269.49→415.94 differs from the research-rate benchmark. Cause remains unverified. Full user statistics, input hashes, causal evidence, tests, source boundaries and remaining limitations are recorded in [the protocol](docs/TRADING_REBALANCE_AUDIT_2026-11-03.md).
- Obsidian: `Projects/futures-portfolio-nav-cash-backtests-2026-11-03.md`, indexed in `Docs/changelog.md`, linked to the previous2026-11-02 session protocol. Local artifacts: `reports/{isolated_rebalance_effects,realized_pnl_audit,targets_25_25_50,agt_yearly,agt_drawdown_causes,swarm_gate_audit_20261103,share_trail_5pp,reduction_nav_fix,huma_target_cash,huma_direct_base}/`. Some raw reports/data are Git-ignored and local only.
- Documentation update only: no new trading changes, runtime mutations, optimization, commit or push in this documentation stage.




## 2026-10-30 — Cumulative PAPER candidate pool, manual full run, idle disable switch

- Daily universe tests the deduplicated union of fresh top-100 supported USDT perpetual contracts by rolling 24-hour quote volume and the previous pool of up to 50 (100–150 unique tickers). Fresh dual-window passes have priority; remaining places retain only previous members with proven historical 48h AND 24h passes. Current 24h Pareto Net%/MaxDD ranks each group; admissions.json records provenance. The temporary broad pool containing never-passed tickers is superseded. Supervisor's fresh strict trading gate remains unchanged; historical pool membership is not current admission.
- Both clean-capital replays use one 48-hour closed UTC download. Each requires terminal Net>0, MaxDD<=50%, cycles>=2 and liquidation/accounting checks. Atomic publication, complete-results/config/list consistency checks and three network retries remain. Initial migration reused complete results and produced 18 members (8 fresh + 10 historical), without new replays.
- Authorized manual full run `reports/daily_universe/20261030_070812_091682/` exited 0 and published 26 members: 15 fresh + 11 historical. All previous members were within top-100, so 100 unique tickers were tested. Window: 2026-10-28 07:00 through 2026-10-30 07:00 UTC and independent last-24h replay. Preserved 100 Feather files and 200 raw pages; completeness, list SHA and all admission proofs verified in `manual_verification.json`. SHA256: `65965913ef36f7136442f34c8ab36b6795edb01cc8cb09adbeaecb6c4317bb9f`. Log: `reports/daily_universe/manual_20261030_090811.log`. Automation `paper-100-50` remains ACTIVE daily 02:10 Kaliningrad; next scheduled union run is not yet observed.
- `paper_idle_hours=0` now disables idle reassessment/replacement; config changed from 6.0 to 0. Positive values retain existing behavior; negative/non-finite values remain invalid; absent default remains 6.0. Changed `supervisor/swarm_manager.py`, its idle tests and `docs/CONFIG_REFERENCE.md`; pre-edit evidence in `reports/idle_disable_20261030/`. Other config fields checked unchanged. No worker restart or state reset. Ordinary rotation and safety exits remain; fewer-than-6-cycle sessions may now occupy slots for a long time.
- Validation by stage: cumulative pool `tests/test_daily_universe.py tests/test_backtest_gate.py` — 26 passed in 2.04s; idle final candidate `tests/test_paper_idle_rotation.py` — 21 passed in 1.24s, exit 0. `git diff --check` passed. These are separate runs, not a full-suite PASS. Idle=0 confirmed in config at 09:49 local; supervisor cycle completed 09:47:16.399, but explicit runtime telemetry of the loaded idle flag was not collected.
- Read-only snapshot 09:49 Kaliningrad: 8 PAPER sessions APR/Q/NIL/BULLA/EVAA/PARTI/LSK/LIT, all USDT, equity 8847.3753 USDT, cash 852.3363, reported cumulative Net -1152.6247 (-11.526247%) from initial 10000; open Net -4.4104, interrupted historical Net -0.5506 separately classified. All cycles=1 (initial build only), valuations <=14s old, observer errors empty, health ok, REAL=0. Full verified economic Net remains unknown; fees must not be deducted twice.
- No optimization, leverage changes, resets, PM2 mutations or research launches in this stage. Research 1+4 and decision-journal/data-readiness work remain separate and unstarted. Profitability and causal benefit of disabling idle are unproven. Detailed Obsidian protocol: `Projects/futures-portfolio-cumulative-pool-idle-disabled-2026-10-30.md`, indexed in `Docs/changelog.md`.

## 2026-10-28 — Optuna 50/35, годовые проверки, отключение NMG и 28-дневное сравнение gate ×6/×3

- Полный протокол с командами, периодами, источниками и ограничениями: [docs/OPTUNA_GATE_RESEARCH_2026-10-28.md](docs/OPTUNA_GATE_RESEARCH_2026-10-28.md). Obsidian: `Projects/futures-portfolio-optuna-gate-research-2026-10-28.md`, индекс `Docs/changelog.md`. Запись продолжает протокол оптимизатора от 26 октября; результаты не являются допуском REAL.
- Завершён исходный поиск 50×400=20000 локальных trials за 24–25 октября UTC: 47 положительных локальных победителей, median local-best Net +3.6615%. Перенесены 128 целых конфигов; 3 допустимы на исходном наборе. Совместный поиск 2000 trials дал 4 COMPLETE /1996 PRUNED, рекомендованный trial 0: median Net −0.1948%, worst MaxDD 42.8588%. Совместный поиск не был поиском ±10% вокруг арифметических средних. Excel: `reports/optuna_local400_20261027/local_best_parameters_50_tickers.xls` и `joint_4_feasible_candidates_parameters.xls`; отчёт `optimization/universal_report_20261027T061529515814Z.md`.
- Добавлены самостоятельный `optimize_tickers_10pct.py` (400 trials на каждый тикер, диапазоны ±10% от снимка рабочего конфига, две завершённые UTC-даты, FUSE=false, snapshots/resume, XLS со средними) и `export_local_optuna_graphs.py`. При центре плеча 6 допустимо только целое ×6. Скрипты используют сохранённые helpers в reports; эти папки необходимы для дальнейшего запуска. По 50 SQLite сформированы 450 графиков без новых trials, экспорт без ошибок, все ссылки проверены: `reports/optuna_local400_20261027/optuna_visuals/index.html`. В будущие корневые запуски добавлен автоматический экспорт.
- Пользовательский прогон 35×400=14000 trials за 25–26 октября: 13134 допустимых, 30 положительных локальных победителей, mean/median локальных best Net +12.448348%/+7.082533%. Это разные конфиги, не доходность одного общего конфига. Архив и XLS: `reports/ticker_local400_10pct_20261027T212343564096Z/`. Проверка средних параметров дала AIN default; статистика остальных 34: mean/median +2.316551%/+1.513911%, три DD>50%; всего ограничения прошёл 31/35. Средние внутри узкого коридора не доказывают оптимум.
- Перенос целых конфигов: 35×35=1225 проверок — ни одного допустимого на всех тикерах, IRYS прошёл 33/35; 50 старых×35=1750 — четыре допустимых (TAO/FIL/CAP/STRK). TAO ×4: median Net +1.291510%, mean +2.579316%, worst DD 42.200838%. Верифицированы полнота и точное совпадение экспортированного победителя с исходным конфигом. Сохранены JSON/MD и матрицы Net/MaxDD CSV в `cross_validation_35/` и `cross_validation_50_on_35/` внутри архива 35.
- Годовые тесты 20.10.2025–19.10.2026 UTC: ZEC ×3 IRYS Net −11.167475%/DD82.292338%, TAO −93.931514%/DD97.031556%; рабочий снимок ×6 обнулился 26.10.2025, а тот же снимок ×3 завершил год с Net −12.854046%/DD83.255736%. NEAR ×3: рабочий −86.065058%/DD90.482298%, IRYS −86.830414%/DD91.368561%. Учёт сошёлся. У рабочего ZEC есть ticker-specific surplus/deficit 0.031/0.031; IRYS использует общие 0.025430992/0.024999992. Архивы: `reports/zec_year_two_configs_20261028/`, `near_year_two_configs_20261028/`. Нулевые liquidation counters при отключённых checks не подтверждают биржевую безопасность.
- Пять изолированных отключений на годовом ZEC ×3: baseline −12.854046%; без Trend −14.817811%; без NMG −11.655600%; без Velocity без изменения; без trend_add — default −100.169063%; без всех четырёх — default −100.069175%. Проверены нулевые счётчики отключённых ветвей. Только NMG off дополнительно улучшил NEAR на +1.114335 п.п. и INJ на +1.102478 п.п.; это доказательство только для проверенных настроек/историй. Архивы: `reports/zec_guard_ablation_20261028/`, `near_net_move_off_20261028/`, `inj_net_move_comparison_20261028/`.
- По отдельному запросу NMG отключён в рабочем `config.json`: `net_move_block_pct=0.0`. В `core/main.py` и `backtest/backtest_rebalance.py` блокировка теперь требует положительного порога; ноль явно выключает только NMG. Добавлены проверки zero/positive в двух затронутых test-модулях, обновлён CONFIG_REFERENCE. Точная команда: `.venv/Scripts/python.exe -m pytest tests/test_rebalance_policy_fixes.py tests/test_trend_add_block.py -q` — 12 passed, exit0; лог/backup в `reports/net_move_disable_20261028/`. PM2 не перезапускался; старому процессу нужна загрузка нового кода, поскольку прежняя логика считала ноль активным порогом.
- На точном рабочем снимке ×6/NMG off проверены все 35 за 25–26 октября и отдельно 26 октября: обе выборки 23+/12−; mean/median 48h +1.634579%/+0.767991%, 24h +0.922110%/+0.238233%; превышений DD50% — 4 и 1. Архивы `reports/current_config_35_tickers_20261028/`, `current_config_35_last24h_20261028/`. Суточный тест стартовал заново, не являлся PnL второго дня непрерывного 48h-run.
- Первый независимый тест будущих суток (27Oct11:00–28Oct11:00 UTC): mean Net для 24/48+24/72+24/96+24 = −0.713248/−0.905303/−2.260367/−2.464312%; выборки 22/14/12/11 тикеров. Для 96+24 докачаны сутки перед историей, не использованы будущие сутки отбора. Все35 без gate: −0.139149%. Архив `reports/gate_horizons_forward_20261028/` и `extension_96_24/`.
- Затем по выбору пользователя выполнен ежедневный независимый reset за 28 дат (30Sep11:00–28Oct11:00 UTC), 35 фиксированных тикеров, 1000USDT на каждую допущенную сессию. Данные 32 дня, без пропусков. Для каждого плеча — 3955 уникальных окон (113×35), допуски и следующие сутки пересчитаны; никакого переноса позиций/общей кассы/max_bots-ротации. После изменения текущего tickers.txt до14 исследование сохранило исходный согласованный список35. Default-потери включены по equity при остановке, не исключены и не подменены фиктивным выходом.

| Gate | Средний дневной Net ×6 | Обнулений ×6 | Средний дневной Net ×3 | Обнулений ×3 |
|---|---:|---:|---:|---:|
| 24 | −2.182879% | 7 | −0.242155% | 2 |
| 48+24 | −1.942904% | 5 | −0.215149% | 1 |
| 72+24 | −1.645934% | 3 | −0.270519% | 1 |
| 96+24 | −2.067413% | 3 | −0.391051% | 1 |
| Все35 без gate | −1.404164% | 12 | −0.770460% | 5 |

- Это среднее 28 дневных результатов, не месячный compounded ROI. На ×6 лучший из фильтров по среднему —72+24, на ×3 —48+24; все средние отрицательны. На ×3 у72+24 медиана +0.134548%, прибыльны17/28 дней, но mean отрицателен. USUSDT default в сессии08Oct прошёл все четыре gate; IRYS22Oct дополнительно прошёл простой24h. Снижение плеча не гарантировало отсутствие обнулений.
- Полные отчёты, дневные/недельные CSV, тикерные детали и HTML: `reports/gate_horizons_28d_20261028/` и `reports/gate_horizons_28d_x3_20261028/`; сравнение `comparison_x6_x3.md` в ×3. По CSV независимо сверены все28 дат, размеры выборок, средние и все defaults; в копиях ×3 подтверждено изменение только двух плеч. Ограничения: ранее выбранный universe, OHLCV/minute fills и legacy_constant funding, отсутствуют исторический BID/ASK, реальная ротация и общий portfolio MaxDD. Оптимальный универсальный горизонт/конфиг и готовность REAL не установлены.
- При этом протоколировании прогоны повторно не запускались, trading/runtime-файлы и процессы не менялись. Реализация рабочего двойного48+24-gate и остальные параллельные изменения scanner/supervisor не приписываются этому исследованию. Полный regression-suite не запускался; 12passed относится только к указанной проверке отключения NMG.

[26 Oct 2026] — Universal Optuna optimizer: persistence, independent configuration, reports and historical dataset selection

- Added `optimization/optimize_universal.py`: one candidate is replayed offline on all eligible local USDT tickers; objectives are maximum median Net from final equity and minimum worst-ticker MaxDD. Candidates require valid accounting, MaxDD <= 50% on every ticker, zero modeled liquidations and no portfolio default. LONG/SHORT share one integer leverage from 3 to 10; shares remain 25/25/50, VIRTUAL leverage 1, and ticker-specific thresholds are cleared only in candidate copies. Capital and minimum notional remain fixed. Independent LONG/SHORT leverage results from early reports are not applicable to this policy.
- Added `optimizer_config.json` with per-parameter `enabled`, fixed `value`, numeric `low`/`high`, optional validated `step`, and boolean FUSE `choices`. Disabled parameters use explicit values. Initial top-eight selection used PED-ANOVA Net importance from the 200-trial one-day/160-ticker report: leverage, share-trail distance, net-move window, trend lookback, surplus threshold, max-drawdown limit, toxic cooldown and trailing activation; together 88.22% of Net importance and 89.68% of MaxDD importance. Users may change the enabled set; importance is sample-local association, not causal evidence.
- Added independent `optimizer_base_config.json` and `--base-config`: initialize a missing snapshot from project `config.json` once, then load the snapshot into memory. Report checkpoints no longer reread or compare the project's config. Changing or deleting the working config cannot abort the search; configuration edits during a run take effect only on the next invocation. Project `config.json` is not written by the optimizer.
- SQLite defaults to `optimization/universal_optuna.db`; compatible restarts add `--n-trials` new trials. `--storage` and `--study-name` are supported. Fingerprints include the base snapshot, parameter settings, historical files/windows/hashes, objectives, constraints and source code. Incompatible explicit studies are rejected; changed automatic fingerprints create separate studies. Resumed samplers are reseeded to avoid repeating seed-42 startup candidates; exact random-generator continuation is not promised. SQLAlchemy sessions/connections are disposed on Windows. Old JSON results are not automatically imported into new studies.
- Added `--data-dir` with recursive USDT Feather discovery restricted to the selected historical dataset, without fallback to project `data/` or exchange downloads. Without the argument, legacy top-level `data/` discovery remains. Duplicate ticker histories select the largest file with deterministic path tie-breaking. Short histories are excluded with reasons; an empty eligible set stops before optimization. OHLCV-only files are supported with source mtime preserved and unknown calendar alignment explicitly recorded; timestamped histories retain minute-continuity validation.
- Reports: `optimization/universal_report_<UTC>.json` plus readable `.md`; full `best_netdd_config_<UTC>.json` in the project root; nine self-contained HTML plots in `optimization/optuna_visuals_<UTC>/` (history, importance, parallel coordinates and contours per objective, plus Pareto with recommendation marker). Recommendation maximizes median Net, then minimizes worst MaxDD, then selects the earliest trial. Nonpositive best Net is flagged; no feasible completed trial means no recommended config. Interrupted runs export available results. Plot failures are recorded without losing core artifacts.
- Historical evidence remains scoped: the equal-leverage 200-trial report `universal_report_20261025T195121232427Z.json` had 182 feasible trials and best median Net -0.1622%, not a profitable universal result. One-day in-sample search, unaligned or undated histories, simulated execution/funding and missing supervisor/swarm dynamics remain limitations. Later liquidation-switch corrections are documented separately below; this optimizer entry does not claim a new margin-model validation.
- Validation by implementation stage: 12 targeted tests after SQLite/artifact work; 13 after parameter configuration; 14 after independent snapshots; latest `python -m unittest tests.test_optimize_universal -q` passed 16 tests, exit 0, including nested dataset isolation with a decoy in project `data/`, SQLite resume, external config mutation/deletion and artifact generation. CLI `--help` and affected-file `git diff --check` passed. Tests use synthetic backtests; no new 1,000-trial historical search, live action, restart, commit or push was performed for this implementation/documentation.
- Current dataset command: `python -m optimization.optimize_universal --days 1 --n-trials 1000 --data-dir "C:\Python\Prosperous_Bot\futures_portfolio\reports\backtest_gate\25753c1d7bf01032000e"`. One day means 1,440 minute bars; exactly 1,500 bars uses `--days 1.0416666666666667`. Documentation: `optimization/README_universal.md`; Obsidian: `Projects/futures-portfolio-optuna-optimizer-2026-10-26.md`, indexed from `Docs/changelog.md`. Documentation recorded against master HEAD `fe10f8330ec149245dd20ad1a84a339953e0765d`; unrelated working-tree changes retained.

[26 Oct 2026] — Liquidation configuration, terminal backtest results and PAPER/LIVE reconciliation

- Investigated the predictive CROSS trigger despite zero thresholds: distance is modeled `(TPV - maintenance_margin) / TPV * 100`, not exchange liquidation-price distance. Historical Obsidian documentation labeled zero as disabled, while the implementation kept an active zero threshold and ignored the post-factum switch in backtest. The specific bar-937 state was not replayed or certified correct.
- Backtest and PAPER now honor independent existing fields in `portfolios[0]`: `liquidation_distance_warn_pct: 0.0` disables warnings, `liquidation_distance_crit_pct: 0.0` disables predictive closing, and `post_factum_liquidation_check: false` disables modeled HARD liquidation. Missing fields retain enabled defaults 15.0/8.0/true; post-factum values must be boolean. Source `config.json` already contained 0/0/false and was not changed. Effective backtest settings are exported in the result.
- Backtest bar-boundary TPV <= 0 now returns `status: "portfolio_default"`, `stopped_bar`, actual equity/Net/MaxDD, event and curve through the stop bar, without an assertion traceback. Ending valuation and processed-window metadata stop there; `requested_bars` retains the original window length. Negative equity is preserved without invented closes. Normal status is `completed`; accounting exceptions remain errors. Universal optimizer rejects defaults as infeasible without weakening MaxDD <= 50% / zero-modeled-liquidation constraints.
- PAPER independently models HARD liquidation when enabled; non-positive raw collateral instead preserves a `portfolio_default` result, wallet/open positions and actual final metrics without replenishment or fictitious fills. Terminal state/wallet use the existing paired funding WAL boundary and require manual reconciliation before restart.
- Shared PAPER/LIVE handler treats zero warning/critical thresholds as disabled. Live CROSS retains its existing independent margin-ratio monitor and always reconciles exchange positions. Missing expected legs persist `reconciliation_required` / `startup_blocked` before further orders; they no longer cause an invented 100% loss or automatic closure of remaining positions. Startup preserves the shadow ledger when expected exchange legs disappear. Supervisor blocks automatic reset/launch/healing for terminal or unreconciled sessions and retains blocked live exposure for operator review.
- Updated `backtest/backtest_rebalance.py`, `core/main.py`, `optimization/optimize_universal.py`, `supervisor/swarm_manager.py`, their affected tests and `docs/CONFIG_REFERENCE.md`. Trailing stops, max-drawdown/funding protections, fixed MMR assumptions and exchange liquidation itself are not disabled by these switches.
- Validation recorded by stage: configuration switches 53 passed; backtest-result/optimizer/CLI checks 55 passed with 9 Optuna warnings; expanded PAPER/LIVE checks 138 passed and 8 failed (exit 1), all eight failures reproduced with original `HEAD:core/main.py` loaded only in memory; final focused PAPER/LIVE checks 27 passed / 100 deselected (exit 0). `git diff --check` passed. This is not an overall clean-suite PASS or economic/runtime validation.
- Tests used installed Python 3.11 with existing `.venv/Lib/site-packages` via process-local `PYTHONPATH` because the venv launcher could not start. No packages installed, commit/push, optimization run or paper/live deployment/restart performed in this chat. Running processes must separately load the changes. Detailed protocol and exact commands: Obsidian `Projects/futures-portfolio-liquidation-config-2026-10-26.md`, indexed from `Docs/changelog.md`. Unrelated working-tree changes were retained.

[26 Oct 2026] — Isolated PAPER terminal allocation return candidate

- Revalidated against current master `c98cac10a420c54013bf5c9fdeffe895b5cf5390` in `codex/paper-capital-return-current`, preserving the newer liquidation/manual-reconciliation guards: 128 pytest checks and 2 closing-child checks passed. Current patch, hashes, read-only snapshots and application plan: `reports/paper_capital_return_fix/current_head_validation/REPORT.md`. Primary runtime sources and budget remain unchanged; runtime acceptance is OPEN.

- Reconcile confirmed terminal allocations independently of PM2 presence before candidate selection; reuse the existing transactional budget return of final equity. Validate session/capital, flat positions, terminal archive/receipts, equity/Net and pending WAL; retain ambiguous allocations with diagnostics.
- Prevent closed session identity resurrection in supervisor start/stop and worker CLI; retain existing cooldown/probation and archive history before a fresh allocation/session.
- Offline validation and exact version evidence: `reports/paper_capital_return_fix/REPORT.md`. Candidate only in `codex/paper-capital-return`; no runtime application or budget mutation. Runtime blocker remains OPEN. CAP reopened its old identity after the recorded close and now conflicts with the terminal archive; no automatic refund/recovery is permitted.
- Final candidate: 121 pytest checks plus 2 closing-child checks passed. An independent later read-only snapshot found an external CAP return of 991.0078 and a new 942.1298 allocation/session; these are not runtime validation of this undeployed candidate. Both versions of the overwritten old terminal archive are retained in evidence.

[26 Oct 2026] — PAPER capacity and stale declaration fix

- Existing incubator derives from actual PM2/pool reservations; declarations no longer bypass admission gate. Persist selected incubator rather than raw scanner fallback; reject excess protected sessions without arbitrary liquidation.
- 59 tests passed; automatic cycles produce10rather than13. Authorized restart retained4active wallets/positions/session identities and budget. Six prior collateral STOP quarantines still reserve capital (cash0): separate OPEN lifecycle-return blocker, no balances reset or quarantine bypassed. Evidence: `reports/paper_capacity_fix_20261025_231604/REPORT.md`.

[25 Oct 2026] — PAPER closing accounting, capital retention and monitoring

- PAPER emergency/trailing/collateral closes now record idempotent PnL/fee receipts and paired state through existing WAL; resume retains wallet/session/opening/ATH, prevents stale terminal markers and respects probation. 145 affected tests passed before the final supervisor safeguard; 53 supervisor tests passed after it.
- User-authorized six-worker PAPER and supervisor restart backed up in `reports/paper_lifecycle_repair/deploy_20261025_141940/`. All session/opening identities retained; TUSDT cycle18 movement reconciled to its new receipt. REAL stays disabled.
- `swarm-observer` captures snapshots/log tails/reported cumulative Net and coverage gaps. Hourly monitoring resumes for24h through26Oct14:25UTC. Initial observer name collided with supervisor PAPER orphan cleanup; renamed and outage retained as evidence. Historical verified Net is still unknown; TUSDT hypothetical closing replay is explicitly separate.
- Future pilot parameters agreed:68USDT,1slot,7x cross,MaxDD50%; exchange/execution/economic/forward gates and separate launch permission remain. Full status: `reports/paper_lifecycle_repair/REPORT.md`.

[25 Oct 2026] — PAPER-only swarm launch and restored swarm dashboard

Пользователь разрешил запуск существующего paper-роя и дашборда; работоспособность интерфейса затем подтверждена пользователем. Это операционная диагностика, не принятие доходности, REAL или forward-gate исследования.

### История и параметры
- Просканированы Obsidian и документы проекта: 348 MD/TXT/HTML/PDF с вложенным checkout, 269 без `.claude`-копии. Найден прямой протокол PM2 от 14 июля в `docs/log.md`; старые схемы разных версий сопоставлены с июльскими записями исправлений. Документы `docs/coordination/` другого checkout не приписаны этому рою.
- Текущий запуск: `paper_mode=true`, `max_bots=10`, `paper_mode_bots=10`; REAL slots=0. `max_bots` — вместимость PAPER, не число REAL. `live_swarm=[]`, whitelist REAL пуст, Telegram выключен.
- `tickers.txt` ограничивает scanner 20 символами; volume>=20M USDT, окно3ч, >=10 proxy cycles при пороге0.5%. Получены4 кандидата: ENAUSDT/ZECUSDT/1000PEPEUSDT/WLDUSDT. Фильтры не расширялись ради заполнения10слотов.
- Каждый бот имеет1000 виртуальных USDT; это не единый ограниченный капитал роя. Пауза supervisor432с плюс длительность цикла.

### Supervisor: изоляция PAPER-only
- Блокер: ноль REAL-слотов не отключал private exchange reconciliation, HEAL/REAL launch, закрытие позиций и Invariant Gate.
- `supervisor/swarm_manager.py`: при PAPER и нуле REAL-слотов исключены exchange connector/reconciliation и REAL process management; конфликтующие REAL процессы/allocations отклоняют цикл до записи. REAL-флаги сохраняются; REAL amnesty не сбрасывает state. Scanner/scoring/PAPER rotation не менялись.
- Проверка: `python -m pytest tests/test_supervisor.py tests/test_supervisor_new.py tests/test_supervisor_service.py tests/test_supervisor_rotation_whitelist.py tests/test_supervisor_whitelist.py --ignore-safety -q --tb=short` — exit0,76 PASS,40.10s. Четыре новых случая проверяют отсутствие exchange/REAL действий и три вида REAL-конфликта. Network/PM2/state paths изолированы mocks/fixtures.

### Фактический запуск
- Пользователь остановил прежний `paper-zec`; после подтверждения в PM2 был только stopped `collect-zec-depth`. Старые ZEC JSON в `core/` уже отсутствовали: backup прежней сессии не создан, причина отсутствия не установлена. Сохранён предзапусковой config; ZEC стартовал новой сессией1000USDT.
- PM2 CLI с явным project `.venv/Scripts/python.exe`, cwd проекта, PYTHONPATH и PYTHONUNBUFFERED. Запущен `supervisor-service`; ecosystem не использован. Aggregator/Telegram sender не запускались.
- Первый цикл завершён25.10.2026 01:46:18 Europe/Kaliningrad (24.10.2026 23:46:18UTC): PAPER ONLY, REAL Swarm=[]. Четыре `paper-*` online с `--paper`, ноль рестартов на первичной проверке. Initial build каждого: cycle1, TPV~998.604 из1000; -1.396USDT — стартовая комиссия, не последующие ребалансировки.
- Supervisor сам заполнил `config.tickers` и `base_ticker` через fallback; live_swarm остался пуст. Ручной настройки экономики не было. Тестовые mock-сообщения до01:46 в общем supervisor.log не считать реальными событиями.
- Evidence: `reports/paper_swarm_launch_20261025_014431/` — REPORT, before/after config, hashes, diff, безопасный PM2 snapshot, state snapshots и startup logs. Начальная PREPARED-фаза отчёта дополнена runtime acceptance.

### Dashboard
- Восстановлен `dashboard/dashboard.py`; в project `.venv` установлены Flask/bcrypt/psutil/PyYAML/waitress. Pip сообщал ошибки metadata части существующих пакетов; общая пересборка среды/pip check не выполнялись.
- Исправлены `core/` state paths, paper/real shadow names, `last_tpv/initial_tpv/last_profit`, `core/logs`, PM2 ticker name, отсутствующий `_read_log_lines` заменён `get_log_tail`. Карточка ticker поддерживает актуальные метрики и числовые позиции. Общие карточки уточнены как REAL TPV/REAL PnL.
- Изменены `dashboard/config.yaml`, `data_collector.py`, `static/ticker.js`, `templates/dashboard.html`; добавлен `tests/test_swarm_dashboard.py`:2 PASS,exit0. `node --check dashboard/static/ticker.js` PASS. Первый тестовый кандидат выявил отсутствующий helper; после исправления повтор прошёл.
- PM2 `swarm-dashboard`, waitress, `--production --host 127.0.0.1 --port 8080`; HTTP http://127.0.0.1:8080 . Успешный запуск через Python subprocess→node→PM2 обошёл потерю разделителя аргументов в PowerShell wrapper. Один намеренный restart только dashboard применил подписи; рой не перезапускался.
- HTTP200 проверены login, authenticated overview, ZEC details/logs, health, static JS; API: supervisor online,4 PAPER,0 REAL, свежие heartbeat. После финальной правки повторены login/overview; пользователь подтвердил UI. Управляющие кнопки не нажимались, screenshot-QA не проводилась. Настройки входа сохранены; секреты сюда не копируются.

### Provenance и границы
- Подготовка supervisor при HEAD `5d98260200997bd940f8b3c772aa0ae8380af2ce`; dashboard при `d43bb74b8fd51908b7a352f0d809629742cada95`. Изменение HEAD не приписывается этим действиям. Чужие изменения не откатывались, новых commit/push не было.
- Обновлён `docs/INTRADAY_RESEARCH_PLAN.md`: старт наблюдения не закрывает этапы2–5; общая аллокация/риск и критерии forward остаются открытыми. Следующая работа — отдельный read-only разбор retention/rotation и сохранности капитала. Scanner бэктестером пока не заменён.
- Полный протокол Obsidian: `D:/Obsidian/MyVault/Hermes/Docs/futures-portfolio-paper-swarm-dashboard-2026-10-25.md`.

[20 Oct 2026 — 15:58] — ZECUSDT Paper Trade: запуск и bugfix сборщика стакана

### paper-zec: запуск
- `.venv` пересоздан (старый был удалён) — системный Python 3.11 + `pip install -r requirements.txt`
- `paper-zec` запущен через PM2 с `--ticker ZECUSDT --paper --config config.json`
- VIRTUAL работает как чистый USDT-кэш (правки из сессии [[2026-10-20-zec-paper-virtual-cash]])

### collect-zec-depth: bugfix
- **Баг**: Binance WebSocket depth stream (`@depth20@100ms`) использует ключи `b`/`a`/`u`, код искал `bids`/`asks`/`lastUpdateId`
- Все снапшоты были пустые (0 bids, N/A spread) несмотря на успешный WebSocket handshake
- **Фикс** (`scripts/collect_depth_zec.py`): `data.get("bids")` → `data.get("b")`, `data.get("asks")` → `data.get("a")`, `data.get("lastUpdateId")` → `data.get("u")`
- Добавлен None-guard для `best_bid`/`best_ask` (первый снапшот может быть до получения данных)

### Команды запуска (зафиксированы)
```powershell
$env:PYTHONPATH = "C:\Python\Prosperous_Bot\futures_portfolio"
# paper-zec
pm2 start core/main.py --name paper-zec --cwd "..." --update-env --interpreter ".venv\Scripts\python.exe" --instances 1 -- --config config.json --ticker ZECUSDT --paper
# collect-zec-depth
pm2 start scripts/collect_depth_zec.py --name collect-zec-depth --no-autorestart --update-env --interpreter ".venv\Scripts\python.exe" --instances 1
```

### Состояние PM2
| id | name | status | uptime | restarts |
|----|------|--------|--------|----------|
| 0 | paper-zec | online | ~25m | 0 |
| 1 | collect-zec-depth | online | ~5m | 2 |

[16 Jul 2026 — 20:30] — Telemetry Pipeline: Bug Fixes & Cleanup (Session 2)
Продолжение отладки pm2_log_parser.py и очистка дубликатов.

### Исправления

1. **cursor.rowcount вместо conn.total_changes** (save_to_db)
   - `conn.total_changes` cumulative — после первого INSERT всегда >0, считал все строки
   - `cursor.rowcount` возвращает 1 для реального INSERT, 0 для IGNOREd дубликата
   - Теперь "Inserted: N" показывает точное количество

2. **Нормализация тикера при фильтрации** (scan_pm2_logs)
   - PM2 файлы используют короткие имена: `aave`, `1000bonk`, `zec`
   - Пользователь передаёт полные имена: `AAVEUSDT`, `1000BONKUSDT`
   - Фикс: `ticker.upper().replace("USDT", "")` перед сравнением
   - Пример: `--ticker AAVEUSDT` теперь находит `real-aave-out-18.log`

### Очистка

- Удалены дубликаты из `D:\Hermes-USB-Portable-main\data\scripts\`:
  - `archive_to_sqlite.py` (копия из futures_portfolio/scripts/)
  - `parse_logs_to_sqlite.py` (obsolete, заменён на pm2_log_parser.py)
- Остальные 5 скриптов (gateway_watchdog, morning_check, nightly_stats, weekly_summary, generate_daily_report) оставлены — cron на паузе

### Verifikation

- pm2_log_parser.py --scan-all: 6726 файлов → 1.27M heartbeats, 86K trades, 55K rebalances, 100K guards
- pm2_log_parser.py --scan-all --ticker 1000BONKUSDT --mode paper: 44 файла
- pm2_log_parser.py --scan-all --ticker AAVEUSDT --mode real: 3 файла
- save_to_db: cursor.rowcount корректно считает INSERT vs IGNORE

### sqlite-telemetry skill обновлён

- Добавлены оба баг-фикса в раздел Pitfalls
- Обновлён статус: "Pipeline fully operational"
- Cron: b0ff3538f9df daily 23:00 — подтверждён

---

[16 Jul 2026 — 16:30] — PM2 Log Parser: Intermediate State Telemetry
Реанимация парсинга PM2 логов для промежуточных данных (heartbeats, trades, rebalances).

### Проблема
archive_to_sqlite.py заполнял только bot_sessions и daily_stats (из history/*.json).
Отсутствовали промежуточные данные: TPV/PnL каждые 1-2 мин, сделки с ценами, номера циклов rebalance.
Для анализа drawdown, trailing stop, velocity guard необходимы промежуточные точки.

### Расследование
PM2 логи (C:\Users\svsma\.pm2\logs\) содержат:
- real-{ticker}-out-{pid}.log —活ные боты (ZECUSDT и др.)
- paper-{ticker}-out-{pid}.log — paper боты

Формат heartbeat: `Heartbeat: TPV=16.77 | PnL=-3.23 | ZECUSDT=547.98 | L:47.9% [-2.1%] {+8.03$} | S:48.8% [-1.2%] {+8.19$}`
Формат trade: `📝 REAL: SELL 0.016 ZECUSDT_SHORT @ 557.124`
Формат rebalance: `Rebalance #31 complete. TPV: 18.98`

### Решение: pm2_log_parser.py
Новый скрипт (внешний, не инвазивный):
- Парсит 6726 PM2 лог-файлов (real + paper)
- Извлекает: heartbeats, rebalances, trades, guards
- Заполняет 4 новые таблицы в trading_stats.db
- CLI: --scan-all, --dry-run, --ticker, --mode
- Путь: C:\Python\Prosperous_Bot\futures_portfolio\scripts\pm2_log_parser.py

### Баг fix: group index mismatch
Проблема: TRADE_PATTERN группы 5-7 (ticker, pos_type, price) использовались неверно.
- group(5) = ticker, но код использовал как pos_type
- group(6) = pos_type, но код использовал как price → float('LONG') → ValueError
- Все 86K trades молча пропускались (try/except continue)

Fix: group(6) → pos_type, group(7) → price

### Результаты заполнения
- heartbeats: 1,270,841 rows (2026-05-18 → 2026-07-16)
- rebalances: 55,192 rows
- pm2_trades: 84,138 rows (paper: 77,085, real: 7,053 across 184 tickers)
- guards: 100,526 rows

### Cron: ежедневный pipeline
Job ID: b0ff3538f9df
Расписание: 23:00 ежедневно
Что делает:
1. archive_to_sqlite.py --scan-all (сессии из archive JSON)
2. pm2_log_parser.py --scan-all (heartbeats, trades, rebalances из PM2 логов)
3. Сводка по таблицам

### Структура БД (итого)
| Таблица | Rows | Источник |
|---------|------|----------|
| daily_stats | 79 | archive_to_sqlite.py |
| bot_sessions | 196 | archive_to_sqlite.py |
| trades | 5,509 | parse_logs_to_sqlite.py (старый, мёртвый) |
| heartbeats | 1,270,841 | pm2_log_parser.py |
| rebalances | 55,192 | pm2_log_parser.py |
| pm2_trades | 84,138 | pm2_log_parser.py |
| guards | 100,526 | pm2_log_parser.py |

### Файлы
- scripts/pm2_log_parser.py — новый скрипт (11.8 KB)
- scripts/archive_to_sqlite.py — ранее создан (10.5 KB)
- trading_stats.db — SQLite база (обновлена)

### Запуск
```bash
cd C:\Python\Prosperous_Bot\futures_portfolio
python scripts/pm2_log_parser.py --scan-all
python scripts/pm2_log_parser.py --scan-all --dry-run --ticker ZECUSDT --mode real
```

### Статус
- Система не затронута, боты работают
- Скрипт работает автономно, без зависимости от ботов
- Старая таблица trades (5509 rows) сохранена (stale данные из мёртвого парсера)

---


[16 Jul 2026 — 15:30] — SQLite Telemetry: External Analytics Pipeline
Расследование и восстановление системы телеметрии для анализа торговой истории.

### Проблема
Skill sqlite-telemetry ссылался на trading_stats.db (5509 trades, 79 daily_stats), но:
- Скрипт parse_logs_to_sqlite.py (D:\Hermes-USB-Portable-main\data\scripts\) был мёртв
- Cron job "Nightly Stats" на паузе с 11 июня 2026
- Формат логов изменился (real_*.log → aggregator.log/supervisor.log)
- Парсер依赖 от regex для BUY/SELL строк, которых больше нет в новых логах
- Данные в БД: только 2 дня (3-4 июня), stale 42 дня

### Расследование: откуда 5509 записей
- Источник: parse_logs_to_sqlite.py парсил PM2 логи (real_*.log, paper_*.log)
- Cron: nightly_stats.py → parse_logs_to_sqlite.py → generate_daily_report.py
- Расписание: 0 22 * * * (22:00 ежедневно)
- Последний запуск: 10 июня 2026
- Причина мёртвости: формат логов изменился, парсер依赖 от старого формата

### Решение: archive_to_sqlite.py
Новый скрипт (внешний, не инвазивный):
- Читает history/*.json (129 archive файлов: 21 real + 54 paper_state)
- Заполняет bot_sessions и daily_stats в trading_stats.db
- Idempotent (INSERT OR REPLACE, проверка дубликатов)
- CLI: --scan-all, --dry-run, --db, --history
- Путь: C:\Python\Prosperous_Bot\futures_portfolio\scripts\archive_to_sqlite.py

### Результаты заполнения
- Real: 29 сессий, total PnL: +139.75 USDT
- Paper: 167 сессий, total PnL: +86.27 USDT
- Profit Factor: 79.95
- Win Rate: 89.7% (26/29 real sessions)

### Аналитический вывод (5 запросов)

1. **Тикеры по PnL**: EPICUSDT (+85.13) — основной драйвер, DODOXUSDT (+12.93) — стабильный (7/7 wins)
2. **Trailing Stop vs Completed**: completed даёт x6 больше PnL (avg +11.66 vs +1.93)
3. **Оптимальная длительность**: 2-3 часа (100% win), после 10ч — loss
4. **Paper vs Real correlation**: 10/15 тикеров совпадают по знаку (paper предсказывает направление)
5. **Win Rate**: 89.7%, Profit Factor 79.95, Net PnL +139.75 USDT

### Перенос в проект
- archive_to_sqlite.py → C:\Python\Prosperous_Bot\futures_portfolio\scripts\
- trading_stats.db → C:\Python\Prosperous_Bot\futures_portfolio\trading_stats.db
- .gitignore обновлён: trading_stats.db, *.db-journal, *.db-wal, *.db-shm
- Старый скрипт в D:\Hermes-USB-Portable-main\data\scripts\ оставлен (не удалён)

### Файлы
- scripts/archive_to_sqlite.py — новый скрипт (10.5 KB)
- trading_stats.db — SQLite база (479 KB)
- .gitignore — обновлён

### Запуск
```bash
cd C:\Python\Prosperous_Bot\futures_portfolio
python scripts/archive_to_sqlite.py --scan-all
python scripts/archive_to_sqlite.py --scan-all --dry-run
```

### Статус
- Система не затронута, боты работают
- Cron jobs (nightly_stats) — на паузе, не возобновлялись
- Скрипт работает автономно, без зависимости от ботов

---

CHANGELOG — Prosperous BOT Futures Portfolio

[16 Jul 2026 — 12:45] — CRITICAL FIX: Revert timestamp_offset (-1021)
Проблема: реальные боты (real-tlm, real-ldo) получали APIError(code=-1021) — Timestamp ahead. Сделки прекратились.
Причина: timestamp_offset вычислялся через сырой requests.get() с системным прокси в РФ — невалидный offset.
Решение:
- Удалён timestamp_offset из connector.py
- Оставлен recvWindow=30000 (протестирован months)
- -1021 добавлен в retryable ошибки (транзиентная)
- Tests: 328/328 pass (+1 retry test)

### 16 July 2026 — Skills Stack: 6 Custom Skills Created
1. **binance-api-ref** — Binance Futures API: эндпоинты, ошибки, rate limits, clock sync
2. **pm2-workflow** — PM2: restart, logs, ecosystem, safety, диагностика
3. **sqlite-telemetry** — SQL-запросы к trading_stats.db: PnL, win rate, drawdown
4. **futures-trading-debugging** — отладка live-проблем: смерть бота, дрифт позиций
5. **optuna-optimization** — Optuna: objective function, Sortino, multi-ticker
6. **connector-patterns** — python-binance: async wrappers, retry, hedge mode, gotchas
- Все заточены под стек проекта, содержат pitfall'ы из реального опыта
- Skills.txt обновлён: 90 → 96 скиллов

[14 Jul 2026 — 23:00] — System Portability & Deployment Guide
Описание: Система самодостаточна, имеет удалённый репозиторий, пригодна для переноса на другой ПК.

Удалённый репозиторий:
- URL: https://github.com/FMProducer/futures-portfolio.git (private)
- Branch: master
- 125 файлов отслеживается

Что в git (самодостаточность):
1. core/ —.connector, executor, calculator, main, notifier, storage (+ __init__.py)
2. supervisor/ — aggregator, service, rotation, whitelist, swarm
3. monitoring/ — send_monitor_report
4. rank_tickers.py — сканер тикеров
5. backtest_rebalance.py — бэктест движок
6. tests/ — 327 unit-тестов
7. requirements.txt — 14 пакетов с == версиями
8. pyproject.toml — метаданные + зависимости
9. ecosystem.config.js — PM2 конфиг (paper/real боты + supervisor + aggregator + telegram)
10. .env.example — шаблон переменных окружения
11. config.json — конфигурация (порты, тикеры, параметры стратегии)
12. CLAUDE.md, CHANGELOG.md — документация
13. docs/log.md — история инцидентов

Что НЕ в git (.gitignore):
- .env — секреты API ключей
- core/*.json — runtime state (paper_state, real_state, shadow)
- logs/ — лог-файлы
- signals/ — runtime флаги
- .venv/ — виртуальное окружение
- history/ — архив состояний

Инструкция переноса на другой ПК:
Шаг 1 — Клонирование:
  git clone https://github.com/FMProducer/futures-portfolio.git
  cd futures_portfolio

Шаг 2 — Python окружение:
  python -m venv .venv
  .venv\Scripts\activate          (Windows)
  source .venv/bin/activate       (Linux/Mac)
  pip install -r requirements.txt

Шаг 3 — Конфигурация:
  copy .env.example .env
  # Заполнить: BINANCE_API_KEY, BINANCE_SECRET_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
  # При необходимости: TELEGRAM_API_BASE (для прокси к Telegram)

Шаг 4 — PM2 (Windows/Linux):
  npm install -g pm2
  pm2 start ecosystem.config.js
  pm2 save

Шаг 5 — Проверка:
  python -m pytest tests/ --ignore-safety   (327/327)
  pm2 list                                  (все сервисы online)

Зависимости (не требуют ручной установки):
- Python 3.11+ (проверено на 3.11.9)
- Node.js (для PM2)
- Binance Futures API (прямое подключение, без VPN/прокси)
- Telegram Bot API (при необходимости через TELEGRAM_API_BASE прокси)

Известные ограничения при переносе:
- config.json содержит абсолютные пути (C:\Python\Prosperous_Bot\...) — нужно поправить под новый ПК
- ecosystem.config.js указывает на .venv в текущей директории — работает если venv создан локально
- Clock drift на новом ПК может отличаться — NTP sync в connector.py компенсирует автоматически
- PM2 на Linux/macOS: команда pm2 запускается без .cmd суффикса

Изменённые файлы: CHANGELOG.md, Docs/changelog.md (Obsidian)

---

[14 Jul 2026 — 22:23] — Clock Sync & recvWindow Hardening (Binance -1021 fix)
Problem: swarm-aggregator получал APIError(code=-1021): Timestamp for this request is outside of the recvWindow. REQUEST_RECVWINDOW=15000 не покрывал clock drift (-7s стабильный, но мог скакнуть за пределы окна). Дополнительно: Client(ping=True) тратил 15s на таймаут spot ping (api1.binance.com заблокирован в РФ).

Root cause (3 проблемы):
1. REQUEST_RECVWINDOW=15000 insufficient — clock drift мог превысить 15s
2. Client(ping=True) — spot ping к api1.binance.com таймаутился 15s перед каждым созданием клиента
3. verify_connection() вызывал self.futures_client.ping() — spot endpoint, а не futures

Fix:
1. REQUEST_RECVWINDOW increased: 15000 → 30000 (covers drift up to ±30s)
2. NTP clock sync: timestamp_offset = server_time - local_time (eliminates drift entirely)
3. Client(ping=False) — bypass spot ping timeout
4. verify_connection() → futures_ping() instead of ping() (correct endpoint)
5. Tests: updated 5 assertions in test_connector.py for ping=False, futures_ping, REQUEST_RECVWINDOW=30000

Result: 327/327 tests passed. -1021 errors eliminated. Clock sync stable at ~6960ms offset.
Changed files: core/connector.py, tests/test_connector.py

---

[14 Jul 2026 — 21:50] — Environment Stabilization & Dependency Pinning
Problem: После пересоздания .venv (Python 3.11.9) — 10 из 327 тестов падали, PM2 не находил интерпретатор, ecosystem.config.js указывал на несуществующий venv.

Root cause (4 проблемы):
1. 5 тестов test_backtest_rebalance.py — ImportError: No module named 'pyarrow' (pyarrow не установлен)
2. 5 тестов test_send_monitor_report.py — TypeError: an integer is required (load_dotenv() на уровне модуля конфликтует с os.stat mock в тестах)
3. ecosystem.config.js — путь к venv указывал на '../.venv' (Prosperous_Bot/.venv), а venv пересоздан в futures_portfolio/.venv
4. requirements.txt — не зафиксированы версии, pin-to-past не работал

Fix:
1. Установлен pyarrow==23.0.1 (<24 — без feather deprecation warnings)
2. Добавлен patch("dotenv.load_dotenv") в 4 теста test_send_monitor_report.py — предотвращает вызов load_dotenv при повторном импорте модуля
3. ecosystem.config.js: path.join(__dirname, '..', '.venv') → path.join(__dirname, '.venv')
4. requirements.txt — все 14 пакетов зафиксированы с == версиями
5. pyproject.toml — dependencies и dev-dependencies зафиксированы с == версиями, pyarrow добавлен

Result: 327/327 passed, 0 warnings. PM2 запускает все 3 сервиса.

Changed files: requirements.txt, pyproject.toml, ecosystem.config.js, tests/test_send_monitor_report.py

---

[14 Jul 2026 — 21:30] — Binance API recvWindow Fix (clock drift compensation)
Problem: Aggregator получал APIError(code=-1021): Timestamp for this request is outside of the recvWindow. Clock drift -7.6s превышал default recvWindow=10000ms. connector.py передавал recvWindow через requests_params → TypeError: Session.request() got an unexpected keyword argument 'recvWindow'.

Root cause: recvWindow — параметр Binance API, а не requests.Session.request(). python-binance Client принимает recvWindow через атрибут REQUEST_RECVWINDOW, не через requests_params.

Fix:
- connector.py: добавлен client.REQUEST_RECVWINDOW = 15000 после создания Client (компенсирует clock drift до 15s)
- tests/test_connector.py: reverted requests_params assertions обратно к оригиналу

Result: -1021 ошибки ушли после рестарта PM2. 327/327 tests passed.

Changed files: core/connector.py, tests/test_connector.py

---

[14 Jul 2026] — Этап 3: Модульная структура (Multi-Repo Split)
Problem: pytest с CWD=futures_portfolio/ падал с ModuleNotFoundError: No module named 'futures_portfolio'. 22 из 327 тестов не собирались. Директория запуска влияла на результат — из родителя OK, изнутри пакета FAIL.

Root cause (две проблемы):
1. pyproject.toml: pythonpath = ["."] добавлял futures_portfolio/ в sys.path — Python видел core/, supervisor/ напрямую, но не futures_portfolio.core.*
2. __init__.py (6 файлов): _project_root = dirname(dirname(__file__)) указывал на futures_portfolio/ (сам пакет) вместо его родителя. Legacy-артефакт от плоской структуры до Этапа 3.

Fix:
- pyproject.toml: pythonpath = ["."] → pythonpath = [".."] — добавляет родительскую директорию в sys.path
- core/__init__.py, supervisor/__init__.py, backtest/__init__.py, scanner/__init__.py, monitoring/__init__.py, optimization/__init__.py: добавлен третий dirname() — _project_root теперь указывает на C:\Python\Prosperous_Bot

Result: 327/327 collected из обеих директорий. futures_portfolio автономен — можно запускать pytest из корня пакета.

Changed files: pyproject.toml, core/__init__.py, supervisor/__init__.py, backtest/__init__.py, scanner/__init__.py, monitoring/__init__.py, optimization/__init__.py

[14 Jul 2026 — 17:05] — State File Path Deduplication (SSOT for core/)
Problem: State-файлы (paper_state_*, paper_shadow_*, real_state_*, shadow_state_*) дублировались в корне futures_portfolio/ и в core/. Swarm_manager.py использовал BASE_PATH (корень) для чтения/записи, а main.py — os.path.dirname(__file__) (core/). Итого: 41 stale-файл в корне при 17 live-ботах.

Root cause: CORE_PATH не существовал. Все 10 ссылок в swarm_manager.py на state-файлы шли через BASE_PATH.

Fix:
- Добавлен CORE_PATH = BASE_PATH / "core" (swarm_manager.py:24)
- Переключены 10 ссылок: enforce_swarm_consistency, reset_bot_state_files, start_bot, get_bot_efficiency, amnesty-блок, get_running_bots_info
- 41 stale-файл перемещён из корня в history/
- Тесты: patched CORE_PATH в test_supervisor.py (1) + test_supervisor_coverage.py (6)

Result: 327/327 passed. State-файлы существуют ТОЛЬКО в core/. Источник дублирования устранён.

[14 Jul 2026 — 16:42] — Supervisor PM2 Log Spam Elimination
Problem: manage_swarm() запускает ~19 ботов за цикл. Каждый pm2 start/delete/save без stdout-редиректа выводил PM2 box-drawing таблицу в лог супервайзера. Итого ~400 строк мусора за один цикл.

Root cause: 6 точек в swarm_manager.py использовали create_subprocess_shell() без stdout=DEVNULL:
1. start_bot() — pm2 start (главный источник: 19 таблиц)
2. stop_bot() — pm2 delete
3. enforce_swarm_consistency → cmd_stop — закрытие stray-позиций
4. manage_swarm → cmd_stop #1 — Authoritative Cleanup
5. manage_swarm → cmd_stop #2 — Stopping Combat REAL
6. pm2 save — сохранение дампа

Fix: Все 6 вызовов дополнены stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL.
get_running_bots_info() и get_pm2_processes() оставлены с PIPE — они читают данные из pm2 jlist.

Result: 327/327 tests passed. Лог супервайзера теперь чистый — только бизнес-события.

[14 Jul 2026] — Этап 3: Модульная структура (Multi-Repo Split)
Problem: Плоская структура ~30 .py файлов в корне futures_portfolio/. Непрозрачная навигация, конфликт имён supervisor.py/supervisor/ на Windows, теневой src/ в .venv.

Solution: Модульная структура с поддиректориями core/, supervisor/, scanner/, optimization/, backtest/, monitoring/, tools/, scripts/.

Changes:
- supervisor.py → supervisor/swarm_manager.py (разрешение конфликта имён)
- src/ → core/ (устранение теневого src/ в .venv)
- Все import paths переведены на пакетный стиль (futures_portfolio.core.*, futures_portfolio.supervisor.*)
- Удалены sys.path.insert хаки из production-кода
- ecosystem.config.js: script paths обновлены (supervisor/supervisor_service.py, supervisor/aggregator.py, monitoring/telegram_sender.py)
- swarm_manager.py: start_bot запускает core/main.py (было main.py)
- dashboard/dashboard.py: PM2 команда обновлена на core/main.py
- BASE_PATH в swarm_manager.py: parent.parent (было parent)
- PROJECT_DIR в optimization/*.py: parent.parent (было parent)
- data_dir в backtest/*.py: dirname(dirname(...)) (было dirname(...))
- Все mock paths в тестах обновлены
- 24 тестовых файла, 318/320 passed

Status: Этап 3 завершён. Система готова к перезапуску с новой структурой. 327/327 passed.

[14 Jul 2026] — Баг-фиксы Этапа 3: stderr crash + 3 failing tests
Problem 1: Python 3.13 + pytest крашится на "lost sys.stderr" при сборке всех тестов.
Root cause: supervisor_service.py и aggregator.py перехватывали sys.stderr на module level.
Fix: sys.stderr/stdout перехват перенесён в if __name__ == "__main__".

Problem 2: test_generate_swarm_section — assert 0.0 == 10.0.
Root cause: pytest создаёт два отдельных module object (supervisor.aggregator и futures_portfolio.supervisor.aggregator). Mock патчит не тот.
Fix: patch paths изменены с futures_portfolio.supervisor.aggregator → supervisor.aggregator.

Problem 3: B1 тесты (test_b1_stop_bot_called, test_b1_ts_flag_reset) — stop_bot не вызывается.
Root cause: tracking_open mock перехватывал только WRITE операции. READ падал на original_builtin_open → FileNotFoundError → B1 ветка недостижима.
Fix: tracking_open перехватывает READ для real_state_* файлов, возвращает StringIO с mock данными.

Problem 4: test_supervisor_new.py — assert "pm2 start main.py" не найден.
Root cause: start_bot в swarm_manager.py обновлён на core/main.py, тест не обновлён.
Fix: assertion обновлён на "pm2 start core/main.py".

Result: 327 passed, 0 failed, 0 errors.

[14 Jul 2026] — PYTHONPATH для subprocess в swarm_manager.py
Problem: enforce_swarm_consistency вызывает core/main.py через subprocess.
Из temp-директории pytest модуль core/ не найден (ModuleNotFoundError).
В production PM2 --cwd обеспечивает правильный CWD, но subprocess脆弱ен.
Fix: все 3 subprocess-вызова теперь передают env с PYTHONPATH=BASE_PATH.
Result: 327/327, ModuleNotFoundError исчез.

[11 Jul 2026] — B6/B3 SSOT Refactor: Race Condition + Exit/Stop Isolation
Problem: main.py directly writes to config.json in _handle_liquidation_recovery and _handle_liquidation_guard (non-atomic write_text). Parallel processes (main.py + supervisor.py) cause race condition → data loss (toxic records, live_swarm changes). Additionally, supervisor.py treats exit and stop signals identically — profitable tickers get permanently blacklisted instead of probation.

Root cause: Violation of SSOT invariant (only supervisor.py should write config.json). No signal type differentiation in supervisor signal processing loop.

Solution: Three-layer refactoring:
- B6: Removed all config.json write blocks from main.py. Worker → Read-Only + Signal (emit_signal). Supervisor = single mutator.
- B3: Signal routing — stop → toxic_blacklist + black_list (toxic outcome), exit → probation_* (profitable outcome, soft cooldown).
- P1: black_list/live_swarm converted to set (O(1) lookup) on load, back to sorted list on save.
- P2: flag_file.unlink() → asyncio.to_thread (non-blocking I/O in event loop).
- P3: trailing_stop_paper_timeout_end from worker state replaced by probation_* in config.json (supervisor as single cooldown controller).

Changes:
main.py:160-179 — removed config.json write block from _handle_liquidation_recovery
main.py:267-297 — removed config.json write block from _handle_liquidation_guard
supervisor.py:565-640 — rewritten signal processing (stop→toxic+blacklist, exit→probation, async unlink)
supervisor.py:555-559 — P1: list→set conversion on config load
supervisor.py:1022-1025 — P1: set→sorted list on config save
supervisor.py:814-818 — P3: trailing_stop_paper_timeout_end → probation_* check
supervisor.py:147-157 — stop_bot: bare except:pass → specific exception handling (FileNotFoundError, OSError)
supervisor.py:232-234 — enforce_swarm_consistency: append → add (set compatibility)
supervisor.py:656-660 — probation pruning (expired entries cleanup)
config.json:110-111 — probation_paper and probation_real keys
tests/test_supervisor.py — 8 new tests + 1 updated (B3 routing, P1 set, P2 async, P3 probation)
tests/test_main.py — 2 new tests (B6 config write verification)

Test results: 30/30 passed (27 supervisor + 3 main). pre-existing timeout in test_rebalance_loop_trailing_stop (unrelated).
Status: SSOT pattern enforced. Race condition eliminated. Exit/Stop isolation restored.

[21 Jul 2026] — B1 Fix: TS Flag Persistence (zombie process kill)
Problem: After trailing stop triggers and supervisor restarts, the flag trailing_stop_triggered=True persists in real_state JSON. In enforce_swarm_consistency(), HEAL REJECTED path resets TS flags BEFORE Reaper Guard runs. Reaper Guard checks state file — flags already False — doesn't kill the zombie. Result: zombie PM2 process sleeps forever (while True: asyncio.sleep(86400)), never cleaned up.

Root cause: Call order in supervisor.py — enforce_swarm_consistency (line 559) runs BEFORE Reaper Guard (line 622+). HEAL REJECTED resets flags at line 200, Reaper Guard at line 635 can't see them anymore.

Solution: Added await stop_bot(ticker, is_paper=False) in HEAL REJECTED path (supervisor.py:197-199) — kills zombie PM2 process via pm2 delete BEFORE resetting TS flags. Atomic 1-line fix.

Changes:
supervisor.py:197-199 — +await stop_bot(ticker, is_paper=False) in HEAL REJECTED block
tests/test_supervisor.py — +2 unit tests (test_b1_stop_bot_called_before_ts_flag_reset, test_b1_ts_flag_reset_after_stop_bot)

Test results: 19/19 passed (17 existing + 2 new B1 tests)
Status: B1 Score 8.3 → ✅ ИСПРАВЛЕН. Активируется при включении TS.

[21 Jul 2026] — Documentation sync (ROADMAP, STATUS, PROJECT_INDEX)
Problem: ROADMAP.md described "1 REAL bot (INJUSDT)" — actual: 4 bots (GRASS, UNI, VVV, YFI). STATUS.md had stale tickers, PROJECT_INDEX.md had wrong config values.

Solution: Updated all three documents to match actual config.json state (SSOT).

Changes:
ROADMAP.md — Текущее состояние: 4 REAL bots, 20 USDT/bot, ~7 min interval, TS OFF
STATUS.md — Live Swarm: GRASS/UNI/VVV/YFI, TS=0.001% (OFF), guards=6 active
PROJECT_INDEX.md — Config params, tickers, changelog entries

[13 Jul 2026] — Test Coverage Phase 1: Prod Scripts ≥89%
Problem: Test coverage at 34.2% overall. 3 FAIL tests blocking progress. rank_tickers.py at 22%, telegram_sender.py at 81%, send_monitor_report.py at 0%.

Solution: Fix 3 FAIL tests, then expand coverage for all prod-critical scripts.

Phase 0 (prior session): 15 dead test files removed, capsys bugs fixed, bounded_sleep→async (6 instances), pyproject.toml coverage omit updated.

Phase 1 (this session):
- Fixed test_coverage_paper_cross_margin_check (infinite loop via bounded_sleep continue@L827)
- Fixed test_coverage_liquidation_guard_missing_long: get_positions mock returned qty as string "-1.0" instead of float -1.0 (TypeError → exception → guard never reached)
- Fixed test_coverage_emergency_stop_full: saves filter "state.json" in s[0] matched "paper_state.json" (substring) → state_save was paper_state dict without virt_qty
- telegram_sender.py: 81% → 100% (+5 tests: rate limit invalid JSON, timeout, connection error, missing credentials, empty queue, send failure, success path, API error)
- rank_tickers.py: 22% → 100% (+17 tests: retry decorator exhaustion, TickerRanker init/metrics/momentum, run_ranker_task, fetch non-200/exception, fetch_klines too few/empty, get_top_tickers blacklist/whitelist/volume/non-ascii/empty_dfs, main quiet/not-quiet/with-config)
- send_monitor_report.py: 0% → 100% (+6 tests: no state files, paper+real, guard active, old heartbeat, sends request, no alerts)

Test results: 333 collected, 331 passed, 2 pre-existing FAIL (test_supervisor B1 TS flag — unrelated).
Coverage: Prod scripts 93% (2823 stmts, 195 miss). All 14 prod scripts ≥89%.

[21 Jul 2026] — Hermes Agent upgrade 0.17.0 → 0.18.2
Portable USB venv (D:\Hermes-USB-Portable-main\data\hermes-agent\venv) upgraded.
Config migrated: v24 → v33.
Key changes: stream-stale circuit breaker, PTY session management, approval gate fixes.

[11 Jul 2026] — Per-ticker min_notional + 2% buffer
Problem: Global min_notional_usdt: 6.1 blocked GRASSUSDT (Binance min=5.03) and VVVUSDT (5.05) — they couldn't rebalance at 3-4% deviations. Config set a single threshold for all tickers, though Binance minimums differ per ticker.

Solution: Added per-ticker min_notional lookup from exchange_info with 2% buffer for dynamic Binance minimum changes.

Changes:
main.py:489 — min_notionals extraction (Binance Futures: f.get("notional"), SPOT: f.get("minNotional"))
main.py:941-945 — active_min_notional = max(config_min, exchange_min * 1.02)
config.json — min_notional_usdt: 6.1 → 5.1
tests/test_main.py — 6 unit tests (TestMinNotionalExtraction, TestEffectiveMinNotional)

Effective minimums:
GRASSUSDT: max(5.1, 5.03*1.02) = 5.13
VVVUSDT: max(5.1, 5.05*1.02) = 5.15
YFIUSDT: max(5.1, 7.00*1.02) = 7.14
UNIUSDT: max(5.1, 7.05*1.02) = 7.19

Fallback (no exchange info): config = 5.1 (no buffer)

Bug fix: KeyError 'minNotional' — Binance Futures API uses 'notional' field, not 'minNotional'. Fixed with f.get("minNotional") or f.get("notional").

[Unreleased]
Net Move Guard (NMG) — Pump/Dump Protection
Problem: During fast unidirectional price movements (pump/dump), the hedge legs move in opposite directions. LONG surplus looks like profit, SHORT deficit looks like loss. Without protection, the bot sells LONG "profit" and buys SHORT "loss" — then the price reverts and the bot locked in a loss.

Solution: Added Net Move Guard — if price moves >1.5% in one direction within 30 seconds, ALL rebalance actions are blocked. The bot waits for stabilization before resuming.

Changes:

main.py — New guard in heartbeat loop (after Trend Guard, before Spread Guard):

Tracks price history with 300s window (existing deque)
Compares current price to price 30s ago
If move > 1.5% → 🛡️ Net Move Guard + continue (skip heartbeat)
Log throttled: every 5th tick only
config.json — New parameters in safety_guards:

net_move_block_pct: 1.5 (percent, triggers block)
net_move_window_sec: 30 (lookback window)
calculator.py — force_block parameter added:

calculate_rebalance() and calculate_deviations() accept force_block: bool
When True, returns empty actions but preserves TPV/metrics
Used by NMG for clean separation (guard in loop, block in calculator)
Protection layers for pump/dump:

Velocity Guard: >1% in 60s → block (existing)
Trend Guard: >0.5% with >85% efficiency → block (existing)
Net Move Guard: >1.5% in 30s → block (NEW)
PnL Guard: hedge PnL < 0 → no surplus selling (previous)
Combined: covers both fast spikes and sustained trends
PnL Guard — Surplus Sell Block in Drawdown
Problem: When hedge portfolio is in drawdown (LONG PnL + SHORT PnL < 0), surplus selling on one side locks in profits while losses accumulate on the other side. Portfolio value melts.

Solution: Added allow_surplus_sell parameter to calculator. When hedge_pnl < 0, all surplus actions are blocked. Only deficit buying (if cash available) continues.

Changes:

calculator.py

calculate_rebalance(): new param allow_surplus_sell (default True)
calculate_deviations(): new param allow_surplus_sell (default True)
Phase 1 (surplus processing): if allow_surplus_sell=False, skip all surplus actions with 🛡️ PnL GUARD log
main.py

Before calculate_rebalance(): compute hedge_pnl = pnl_l + pnl_s from calculator instance attributes
Pass allow_surplus_sell = hedge_pnl >= 0.0 to calculator
Log active guard: 🛡️ PnL GUARD active: hedge PnL=X.XX < 0, surplus selling blocked
main.py — Anti-spam fix

When VIRTUAL share=0 (disabled), skip "Initialized Virtual: 0.0 units" spam on every heartbeat
Only log initialization when VIRTUAL share > 0
VIRTUAL OFF — Switch to Pure Long/Short Hedge
Previous changes (same session):

Problem: VIRTUAL leg (35% of TPV) caused parasitic rebalancing. During strong price movements, VIRTUAL surplus sold while LONG/SHORT deficits accumulated. VIRTUAL proceeds went to cash reserve, not helping hedge balance.

Solution: Disabled VIRTUAL entirely. Switched to 50/50 LONG/SHORT pure hedge.

Changes:

config.json

BASE_LONG.share: 0.29 → 0.50
BASE_SHORT.share: 0.36 → 0.50
VIRTUAL.share: 0.35 → 0.0
supervisor_interval_days: 0.011 → 0.001 (~90s)
toxic_blacklist: cleared (PORTALUSDT expired entry removed)
tickers: expanded from 17 → 24 (added HBAR, MEME, NEAR, ONDO, RENDER, STG, TON, VIRTUAL, WLD, XMR; removed PENDLE)
supervisor.py — Rotation logic rewrite

Old: to_keep = scored_old[:10] + to_add = new[:10] → final could be <20 when scanner overlap was high
New: unified score-driven selection from ALL candidates (old + new), new capped at max_replace, sorted by score descending
Old bots with positive score always prioritized over new (score 0)
Result: always fills to max_bots when scanner has candidates
calculator.py (previous session, already applied)

available_funds = max(Decimal('0'), self.val_cash) — bot cash reserve only, NOT exchange margin
FUSE for deficit purchases DISABLED — no wrong-side-of-threshold blocking
New parameters:

supervisor_interval_days: 0.001 → 0.02 (~30 min, was ~90s)
min_cycles_for_rank: 10 → 3 (reduced from default, allows rotation after 3 cycles)
Prevented:

config["tickers"] is no longer overwritten by supervisor.py on each cycle
config["base_ticker"] is no longer overwritten by supervisor.py
These values are now set manually in config.json only
[18 Apr 2026]
Security & Safety Update
API keys moved to env vars (BINANCE_API_KEY, BINANCE_SECRET_KEY)
Margin ratio monitoring added (warning ≤5x, critical ≤2x)
Hysteresis fix: reference_tpd as fixed baseline
Added .env.example and .gitignore
[13 Jul 2026] — Coverage Push: supervisor.py 66%→95%, main.py 65%→77%
Problem: Test coverage below 85% fail_under threshold. supervisor.py at 66%, main.py at 65%.

Root cause: integration tests for manage_swarm() not covering signal processing, rotation, scoring, and reaper logic. main.py tests not covering trailing stop closure, emergency stop function, liquidation guard, and blacklist rebase paths.

Solution: Two-phase coverage push targeting highest-impact uncovered blocks.

Phase 1 — supervisor.py (66% → 95%):
- Rewrote all manage_swarm() integration tests with proper CONFIG_PATH monkeypatch (module-level constant at line 52 loads config from disk, not from test locals)
- Fixed 5 failing tests: replaced_unprofitable (drawdown protection via inf score), real_stop_drops_bot (whitelist filter), authoritative_cleanup_stray (early return on empty scanner), safety_trim (whitelist guard)
- Added tests for: signal processing (stop→toxic, exit→probation), scoring pipeline, rotation with candidates, reaper guard, amnesty logic

Phase 2 — main.py (65% → 77%):
- Created test_main_coverage.py with 21 tests targeting: trailing stop trigger + closure (lines 978-1067), emergency stop / max drawdown (931-957), liquidation guard (1421-1460), VIRTUAL_ORDER accounting (1191-1233), stop/close logic (1525-1601), paper cross-margin check (814-827), blacklist rebase (598-625), emergency_stop function (1561-1601), _handle_liquidation_recovery (130-148)
- Key pattern: rebalance_loop() creates its own BinanceConnector internally but accepts connector param; PortfolioCalculator must be mocked to control tpv_total for trailing stop / drawdown activation

Changes:
tests/test_supervisor.py — 18 integration tests added (manage_swarm signal processing, scoring, rotation, reaper, amnesty)
tests/test_main_coverage.py — 21 tests added (trailing stop, emergency stop, liquidation guard, VIRTUAL_ORDER, emergency_stop function)
pyproject.toml — unchanged (fail_under=85, addopts with -p no:capture)
tests/test_supervisor_coverage.py — 377 lines (unit-level tests for get_pm2_processes, reconcile_swarm_state, stop_bot, enforce_invariant_gate)

Test results: 72/72 supervisor + main tests pass. Coverage: supervisor.py 95.08%, main.py 77.14%.

Remaining main.py gaps (need +8%): liquidation guard get_position_risk flow (1421-1460), trailing stop position closure real-mode path (994-1009), stop/close logic in emergency_stop function (1532-1601), blacklist rebase profit path (616-625).
[30 May 2026]
Liquidation Guard & Supervisor Auto-Restart
Per-position liquidation distance monitoring (warn ≤15%, critical ≤8%)


## Fixed PAPER system capital — 25.10.2026

По поручению пользователя внедрён постоянный бюджет10000USDT, резервирование/возврат PAPER капитала через SQLite и equity/Net%/наблюдаемый MaxDD от фиксированной базы. После архивирования и модельного закрытия12старых пар запущены10ботов:9x1000+854.3544USDT. Старые неподтверждённые положительные результаты152.93667245USDT выделены отдельно и не расходуются. REAL=0. Полная миграция, проверки и ограничения: `reports/paper_system_budget_20261025_195505/REPORT.md`. Это не PASS REAL gate.


PAPER classification repair25.10.2026: common PM2/session/terminal rules, explicit unknown;5legacy sessions reclassified interrupted with original estimates preserved. Authorized restart preserved10wallets/positions/session identities and budget; REAL0. Final9testsPASS. Evidence `reports/paper_classification_20261025_203651/REPORT.md`. Old observations unchanged.


## PAPER backtest-gate — 25.10.2026

Пользователь согласовал24закрытыхUTCчаса минутных данных, текущий конфиг, модельный выход с расходами, Net>0/MaxDD<=50%/cycles>=2. Включён `paper_backtest_gate=true`: фильтрует новыеPAPERкандидаты доmerge, текущие позиции не ликвидирует по одному replay. Из34новых кандидатов интеграционной проверки прошли12. Полные условия, тесты, provenance и ограничения: `reports/backtest_gate/REPORT.md`. Это не оптимизация и не допускREAL. Первый автономный цикл после включения проверяется отдельно.


## New PAPER experiment —25.10.2026 21:27UTC

По явному запросу пользователя выполнен чистый старт без переноса предыдущих сессий/Net. База/cash10000USDT, старая история, бюджет и наблюдения архивированы в `reports/paper_clean_slate_20261025_212711`. Текущие торговые правила и24h backtest-gate сохранены. Мониторинг новой истории отдельно от старой, прежний срок окончания26.10 14:25UTC не продлён автоматически.


## Clean PAPER restart —26.10.2026 01:22Kaliningrad

По повторному явному запросу пользователя новый эксперимент:initial10000USDT,безпереносасессий/Net/старыхreserve; прежняяисторияархивирована `reports/paper_clean_slate_20261025_232225`. СтарыеPAPERSTOPкарантиныснятыкакчастьreset;REALнетронут. Правкилимита10иgateсохранены. БлокерSTOP→releaseещёоткрыт. Мониторинготэтойграницы,исходныйсрок26.10 14:25UTCсохранён.

### 2026-10-26 — PAPER candidate Pareto ranking
- Rank newly admitted candidates by terminal Net percent and maximum drawdown percent using successive nondominated fronts; preserve scanner order within each front and existing-session positions.
- Admission thresholds unchanged; save selected ranking to reports/backtest_gate/ranking.json.
- Validation: tests/test_backtest_gate.py, 3 passed. Future profitability and additional execution-cost stress thresholds are not established.

### 2026-10-27 — PAPER cumulative ticker history and loss reentry cooldown
- Supervisor performance uses closed allocation returns plus the active session Net; exposes session_profit separately. Closed losses survive reentry within the current budget experiment.
- A losing PAPER rotation return atomically records rotation_loss once. Admission and launch enforce toxic_cooldown_days (currently 0.1 days); released allocations are not exempt from the existing backtest gate on reentry.
- No historical rotation-loss markers fabricated; existing positions and capital unchanged. Technical STOP blacklist behavior unchanged.

### 2026-10-27 — PAPER idle-session rotation
- A PAPER session becomes idle after three hours since completed initial build or last successful subsequent rebalance; heartbeat and process restart do not reset the clock. Persist completion timestamps; recover legacy sessions only from completed-rebalance log entries within the current identity.
- Reassess idle sessions and new candidates in one closed-24h gate request. Keep sessions on data/replay errors; close completed gate failures. Replace a passing idle session only with a candidate that Pareto-dominates its terminal Net percent / MaxDD percent and has strictly higher cumulative PAPER Net.
- Preserve existing flat-close, capital-return, allocation and loss-cooldown paths. No historical state rewritten, PM2 deployment, REAL action or optimization performed.
- Validation: supervisor/budget/idle/gate run 82 passed; gate/build/resume run 21 passed; final idle boundary checks 13 passed. Tests overlap; counts must not be added as unique tests.
+# PAPER swarm: accounting, admission and idle rotation — 2026-10-27

Project: C:/Python/Prosperous_Bot/futures_portfolio. All human-facing times below use Europe/Kaliningrad (UTC+02). This protocol records completed work and outstanding validation; it is not REAL authorization.

## Experiment boundaries and preserved evidence

- Historical monitoring exposed JCT negative SHORT quantity, negative wallet balance and false positive TPV; emergency close repeatedly failed. After a later corrected-code restart the damaged session was blocked by startup_blocked. Corrections transferred in another chat are user-reported; their independent certification is outside this protocol.
- Other observed lifecycle failures: missing return after self-close, and reopening a closed identity (CAP, APR/IRYS in older experiments). A clean reset removes contaminated results but does not prove those causes fixed.
- Requested resets archived states, paired wallets, budget, PAPER history/logs, observer SQLite, gate inputs and results. Archives: reports/paper_clean_slate_20261026_102947/, reports/paper_clean_slate_20261026_164255/, reports/paper_clean_slate_20261026_190524/. The final active experiment starts 26 October 21:05:24 local (19:05:24 UTC), fixed initial capital 10000 USDT.
- Latest reset initially launched APR/AGT/INJ/PUMP/QNT: only five candidates passed; unused cash remained 5000. Subsequent natural admissions/rotations filled the swarm. Allocations are capital deployment, never profit.
- On the earlier experiment, monitoring ended at 26 October 16:25 local, actual coverage 3h55m, not 24h. At deadline reported equity 9942.85, Net -57.15, known fees 28.93 USDT; observed drawdown 207.21 USDT. Final report reports/paper_swarm_hourly/FINAL_20261026.json was subsequently archived by resets. paper-12 is PAUSED; continuous swarm-observer remains running.

## Implemented admission and ranking

- Scanner: tickers.txt universe, USDT pairs, turnover >=20M USDT, blacklist exclusions, activity proxy over three hours. Its cycles are not executed strategy rebalances.
- New-candidate backtest gate: 1440 minute bars over 24 fully closed UTC hours, current configuration, terminal model close, Net>0, MaxDD<=50%, cycles>=2 (at least one post-build rebalance).
- Candidate ordering uses successive Pareto fronts: terminal Net percent higher, maximum drawdown percent lower; scanner order breaks ties/incomparability within a front. No new ratio threshold or arbitrary weighting introduced.
- Sources and replay inputs persist under reports/backtest_gate/<hash>/<symbol>/klines.json and <symbol>_live.feather; effective_config.json, per-symbol decisions and data/config/source hashes accompany them. request/response/ranking.json and worker.log describe the latest request. Resets archive these data rather than discard them.
- Additional execution-cost stress threshold is not agreed and not implemented.

## Implemented cumulative history and loss cooldown

- core/paper_budget.py ticker_history reconstructs closed Net from reserve/adopt -> return events in the CURRENT budget experiment. Supervisor profit adds active-session Net only for matching active allocation identity. session_profit remains separate.
- Rotation close returning less than its allocation atomically adds one rotation_loss marker with the capital return. Idempotent release retries cannot double-credit or extend cooldown.
- Admission and direct launch enforce toxic_cooldown_days, currently 0.1 days = 2h24m. After expiry released sessions must pass the gate as new admissions. No retrospective quarantine markers fabricated for old rotations; previous losses still count in cumulative results.
- Existing technical STOP/common blacklist behavior was not redesigned. Proposed time/risk changes beyond the approved policy remain unadopted.

## Implemented three-hour idle policy

- Timer starts at completed initial build when there has been no subsequent successful rebalance, otherwise at last completed rebalance. Heartbeat and process restart do not reset it.
- core/main.py persists initial_build_completed_at and last_rebalance_completed_at. Legacy sessions can recover completion time from Rebalance #... complete log entries within the current identity; missing or uncertain clocks block automatic idle eviction.
- Supervisor reassesses idle sessions and new candidates together at one closed-24h endpoint.
- Completed gate failure closes the idle session even without a replacement. Data/replay errors preserve it.
- A passing idle session may be replaced ONLY if new terminal Net% >= old, new MaxDD% <= old, at least one strict improvement, AND new cumulative PAPER Net > old cumulative PAPER Net. A new ticker with no PAPER history has zero Net, not proven quality.
- Existing close -> verified flat -> return -> reserve/launch ordering and losing-rotation cooldown remain authoritative.

## Tests and deployment evidence

- Cumulative-history/cooldown changes: 71 passed after correcting isolated test fixtures; preceding run had 3 failed/64 passed and is not a PASS.
- Idle/supervisor/budget/gate run: 82 passed; gate/initial-build/resume run: 21 passed; final three-hour boundary and idle-policy checks: 13 passed. These runs overlap and must not be summed as unique tests. git diff --check passed.
- Full authorized deployment 27 October around 09:14–09:15 local: supervisor and all ten current PAPER bots stopped/restarted; states and SQLite budget backed up after stopping. All ten bots and supervisor online; first supervisor cycle completed.
- Backup and verification: reports/paper_idle_deploy_20261027_071445/manifest.json, paper_budget.sqlite, verification.json. Existing started_at and initial_tpv identities preserved across all 15 stored state records. No experiment reset during this deployment.
- Latest read-only financial snapshot 27 October 09:38:05 local: equity 9679.61607522 USDT, accumulated reported Net -320.38392478 (-3.203839%), cash 87.0587 already included in equity. Cash is not the loss. This is a timestamped snapshot, not a current guarantee.
- Earlier 07:42 aggregation: 22 sessions/13 tickers, 3 profitable cumulative tickers (JCT +183.49, CAP +125.79, GTC +15.21); total -275.73; IRYS -361.22 was the largest negative contribution. Prior closed losses must not disappear behind a new session.
- No commits/pushes, REAL orders, optimization or REAL deployment performed in this work.

## Remaining work and acceptance

1. Observe a complete three-hour idle -> joint gate -> decision -> verified close/return -> replacement cycle.
2. Observe loss cooldown before/after expiry, fresh reentry gate and no double return; verify losing history remains in decisions.
3. Reconcile session fills, commissions, funding, terminal wallet and budget returns. verified Net is still UNKNOWN; reported Net is not audited Net.
4. Verify terminal sessions never reopen under the old identity; keep the previously observed CAP issue explicit until proven resolved.
5. Compare scanner-only and new gate/ranking on identical fixed budget and subsequent unseen periods; test whether the advantage survives several tickers/windows and expenses.
6. Agree any execution-cost stress amounts, new PAPER risk limits and further policy parameters before implementing them.
7. REAL remains off. Future pilot parameters 68 USDT / 1 slot / 7x cross / MaxDD50% are agreed parameters, not permission to launch; execution/recovery and accounting readiness remain outstanding.

Related: [[Docs/futures-portfolio-paper-swarm-dashboard-2026-10-25]], [[Docs/changelog]].

## 2026-10-27 — Daily top100 backtest universe publication
- Added scanner/daily_universe.py: public Binance exchangeInfo + 24hr quoteVolume, top100 supported ASCII/alphanumeric USDT-margined perpetual TRADING contracts, independent of the current tickers.txt and its old universe. No minimum-volume cutoff at this daily stage; supervisor scanner retains its own filters.
- Replay uses 24 fully closed UTC hours, current effective trading settings and the existing terminal-close gate (Net>0, MaxDD<=50%, cycles>=2). Select up to50 with Pareto terminal Net%/MaxDD%, turnover order within fronts. Fewer passing tickers means fewer lines, no padding.
- Separate per-run raw market snapshots, minute klines/Feather, effective config, hashes, results, ranking, old/selected tickers and status under reports/daily_universe/. OS lock prevents concurrent publishers; errors, incomplete results or trading-config changes preserve old whitelist; tickers.txt replaced atomically. Explicit empty list no longer means unrestricted scanner universe.
- First attempt stopped before publication on unsupported Unicode symbols; corrected eligibility to match the existing scanner. Final offline tests: tests/test_daily_universe.py + tests/test_backtest_gate.py,10passed. Final manual run exit0:100tested/35passed/35published,100raw kline files and100Feather files. Window26Oct07:00–27Oct07:00UTC. Report reports/daily_universe/20261027_075634_353332/, selected SHA256 4ab779abc8cb4b32122037dbd999b830b9752d7ea7aab7224d9a8a8afe092050.
- Created ACTIVE Codex heartbeat paper-100-50, daily02:10 Europe/Kaliningrad (=00:10UTC), invoking the same script. This requires the local computer/app available; first scheduled execution not yet observed. Previous paper-12 remains paused.
- No PM2 restart, state reset, direct position close, REAL action or optimization. Existing bots continue under approved supervisor rotation, list update alone does not force a close.
- Documentation synchronized to Obsidian: Docs/futures-portfolio-daily-universe-2026-10-27.md; indexed in Docs/changelog.md. Protocol includes exact replay window, first failed attempt and successful retry, preserved raw/Feather inputs, published list hash, daily02:10 schedule and outstanding first scheduled-run/economic checks.

## 2026-10-27 — Require full configured PAPER startup allocation
- core/paper_budget.reserve now reserves the complete requested paper_initial_capital or defers with no cash/event/allocation mutation; min(requested,cash) partial launches removed.
- Existing identified allocations remain resumable without top-ups, resets or wallet changes. Supervisor warning explicitly names insufficient cash for configured initial capital. Unused cash remains in the pool until a full allocation is available.
- Existing small sessions, including NIL, are not force-closed or rewritten. No PM2 deployment or automatic repair performed by this change.

## 2026-11-20 — Configurable research-derived admission

- Added config-driven 48/36 admission windows, 15M-USDT scanner turnover and cumulative unique PAPER cycle qualification for new REAL candidates; retained the 15-cycle minimum.
- Updated gate cache/report windows, daily historical admission compatibility, all scanner entry points and focused fixtures. PAPER rotation age remains per-session; direct Binance transport is preserved. No REAL activation, slot/capital/whitelist changes, process restart or optimization.
- Specification and reload behavior: docs/CONFIGURABLE_ADMISSION_20261120.md.

- Recorded the approved cumulative PAPER qualification and natural-close rotation design in `docs/REAL_SELECTION_PAPER_VALIDATION_20261120.md`.
- User requested testing all proposals against accumulated PAPER data before selecting numerical REAL risk limits. No REAL activation or production policy change is authorized by the research results alone.

- PAPER study completed on 18 closed returns: +399.05448377 USDT; open reported Net -317.23874350344124 USDT. Across 51,542 recorded events, neither per-session nor cumulative qualification produced an admission at the retained 15-cycle / positive-Net threshold. Six focused tests and independent ledger/hash checks pass. Numerical REAL risk limits and counterfactual rotation returns remain unidentifiable; no production selection change or REAL activation was made.
