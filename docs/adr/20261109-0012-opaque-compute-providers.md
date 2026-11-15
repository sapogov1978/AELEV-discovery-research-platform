# DRP-ADR-0012: Непрозрачные поставщики вычислительных задач

- **Статус:** Принят по явному требованию владельца от 2026-11-09
- **Дата:** 2026-11-09
- **Основание:** A3, A10, A13, A15, DRP-ADR-0008, ADR-0141, ADR-0167, ADR-0169
- **Частично заменяет:** ADR-0143, ADR-0146, ADR-0153, ADR-0167, ADR-0169, ADR-0170, ADR-0178 и ADR-0179 в части размещения в DRP исходников модели, движка, provider adapter, prompts, model lock, downloader, training executor и provider-specific режима; владельческие очереди, task schema, evidence, operator decisions, admission и Process Control сохраняются

## Решение

DRP владеет намерением вычислительной задачи, входной и выходной task schema, очередью, ограждённой арендой, доказательствами, операторскими решениями, правилами маршрутизации и допуском точного результата. Способ получения вычислительного результата является непрозрачным поставщиком: модель, словарь, внешний API, человек или их комбинация не входят в ответственность или поставку DRP.

Владельческий допуск является отдельной закреплённой записью, а не изменением подписанного descriptor поставщика. Он связывает точный image и descriptor с проверенными evidence, областью качества, actor и сроком действия. Advance ограничивает выдачу работы точными policy refs, Deep — текущей исследовательской инструкцией. Технический provider `READY` без такого решения не разрешает аренду; подробный формат принадлежит [контракту вычислительного порта](../api/model-compute.md#владельческий-допуск).

Стабильный runtime каждого функционального владельца знает только owner, task, точный release digest, свежесть, закрытые task capabilities и provider-neutral request/result. Он не знает семейство модели, движок, веса, квантизацию, prompt, tokenizer, внешний provider, его endpoint, reasoning parameters, hardware либо способ обучения. Эти сведения не входят в основной UI, status publisher, Compose, model-selection artifact или operator API.

Исходники provider implementation, модельные артефакты и веса, provider lock, downloader, prompts, модельные installers, engine build и provider-specific tests не входят в Git и release DRP. Выбранный поставщик выпускается и допускается независимо как точный immutable image или иной артефакт. DRP может дать только provider-neutral station recipe с точным digest и без command, entrypoint либо provider-specific environment. Обычный product startup не запускает поставщика.

Advance Screening передаёт непрозрачному порту подготовленный task input и получает task output; сбор публичного материала, операторская очередь, evidence и admission остаются у Advance Screening. DRP не предоставляет API обучения, optimizer input или lifecycle адаптера: возможное обучение целиком находится внутри release-процесса поставщика. Deep Screening аналогично сохраняет `SENSOR_SURFACE` contract и независимую проверку результата, но не поставляет внешний gateway или иной provider adapter.

Заменяемость не разрешает автообнаружение, mutable tag, fallback или доверие по имени. Production требует точный digest, owner/task identity, mTLS/SPIFFE, свежий status и bounded smoke. Неоднозначный timeout после возможной отправки остаётся review/reconciliation и не разрешает blind retry. API, UI, inbox, outbox и operator evidence продолжают работать без поставщика; зависимый worker остаётся `PAUSED` либо fail-closed и не получает аренду.

Исторические записи и прежние model/provider fields не переписываются. Они остаются читаемыми как evidence уже выполненных попыток, но не являются активной конфигурацией или разрешением вернуть реализацию поставщика в DRP.

## Миграция и проверка

Сначала каждый владелец получает contract tests непрозрачного порта и отрицательные проверки отсутствия provider implementation в основном образе и Git-поставке. Затем удаляются root `models`, provider-specific compute modules, model locks, engine/training runtimes и их installers. Compose принимает только exact opaque provider image либо внешний endpoint; private request не содержит model/provider identifiers.

Миграция выполняется по одному сервису. Deep Screening первым удаляет локальный `REMOTE_PILOT` gateway и provider-specific station configuration, сохраняя существующий connector envelope. Advance Screening затем заменяет `QwenScreener` provider-neutral connector, переносит task routing из provider implementation в owner runtime и удаляет Qwen/MLX/CUDA/llama.cpp поставку. На каждом этапе прежние очереди, PostgreSQL, Kafka offsets, Process Control, секреты и локальные runtime data не удаляются и не получают `RESUME`.

Проверка требует отсутствия model/provider packages и provider-specific identifiers в активном source/Compose, неизменности публичных Kafka contracts, fail-closed status без поставщика, exact digest enforcement, сохранения очереди при недоступности и успешного contract test с фиктивным непрозрачным поставщиком.
