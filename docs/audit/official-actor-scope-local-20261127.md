# Scope7: техническая проверка точных целей и сохранения истории

Дата: 2026-11-27. Область: согласованная локальная приёмка; модельные положительные результаты учитываются только после индивидуального ответа пользователя.

Пользователь явно согласовал добавление трёх адресов и отзыв прежних USER admissions и публикации с сохранением истории. Конкретные адреса, назначение области и полный исходный протокол сохранены в [прикладной энциклопедии AELEV](https://github.com/sapogov1978/AELEV/blob/main/docs/reports/qa/official-actor-scope-local-20261127.md); этот документ фиксирует только технические гарантии нейтрального продукта.

Шесть прежних URL сохранены. Native owner PUT выполнен один раз с CAS revision6 и command UUID `02f0f7fb-823c-416f-8d0e-db45b1072ba0`; ответ подтвердил revision7/list7, девять entries, режим `INTERNET_AND_USER_LIST`, digest `sha256:222383bed54395f90dea41875f2c0b25a48b1a8ce6f575bc7375647c07e9b35a`.

Фактическая собственная Kafka-проекция Deep подтвердила все девять новых PENDING jobs с attempt0, active admissions и полной редакцией без pending revision. Прежняя USER-публикация отозвана; её APPROVED, published_at, исходный payload и вся прежняя USER compute history сохранены. Оба защищённых UNKNOWN неизменны. PUT и проверка не вызывали модели или RESUME. Квитанция `scope-actor-docs-20261127/scope.ack.json` имеет SHA-256 `1b76960e411643fdd050048757ca2d22fec55d693f1dc494751798f1274a3457`.

## Реальный проход без общего лимита

Новая случайная десятка `.org`267 прошла Base/Advance без положительного Deep-пакета. Следующая десятка268 дошла до Deep: `https://www.mncee.org/` получила два настоящих сохранённых MODEL REVIEW по8 документов. Это реальная обработка16 страниц, а не только синтетическая проверка снятого общего cap. Затем redirect вне точного target корректно остановил чтение; другой адрес не разрешался и новый предметный вердикт не создавался.

Обнаружен и исправлен отдельный дефект CLI-аудита: технический job RETRY оставлял single-step RUNNING. [SPEC](../../services/discovery-engine/deep-screening/SPEC.md) теперь различает продолжающийся PENDING/RUNNING и технический RETRY. Два новых PostgreSQL-контрпримера воспроизвели дефект; итоговые69 смежных проверок прошли без пропусков. Legacy repair при PAUSED завершается тем же UUID до любого dispatch и меняет только audit. Основания атомарности и блокировок — [PostgreSQL17 transactions](https://www.postgresql.org/docs/17/tutorial-transactions.html) и [row locking](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS); предметная граница — [ADR0018](../adr/20261126-0018-incremental-deep-research.md).

Установлен worker-only образ `sha256:1cb737be2bcdc68fb1827bf4423d8ae6f76009162e15708b660bad15f66bdff4`: относительно c233 изменён только `single_step.py`, пакеты/configuration/schema14 сохранены. API, consumer, outbox и migrator остаются c233. Провайдер652, instruction bef851 и admission03ac не менялись. Same-UUID repair сохранил job attempt3/failure_count1, два COMPLETED запроса, cursor, hold и все таблицы кроме audit. После него PAUSED/0leases/0steps и READY подтверждены.

## Проверка новых адресов

Новый native USER helper сначала проверяет фактические Scope7 ACK, image/CID worker из квитанции установки, PMS binding, историю и отсутствие активных шагов. Он запускает один новый `single_step --user-target --review-before-publish`; UNKNOWN/IN_PROGRESS/ошибка не разрешают автоматический повтор. Первый новый PENDING-пакет удерживается для показа пользователю здесь; approvals и счётчики helper не меняет. Он проверен на настоящих исторических native step/journal/packet ранее разрешённой цели и отрицательных случаях; историческая проверка не считается новым результатом.

Прогноз перед изменениями:10–15 минут на подготовку/применение Scope, отдельно15–25 минут на обнаруженную CLI-правку и её worker-only поставку. Срок модельного ответа и получения пользовательского подтверждения отдельно не обещается. До нового ответа пользователя исторически подтверждено10 из15; отзыв прежнего пакета по изменению Scope не стирает прежнее подтверждение качества.
