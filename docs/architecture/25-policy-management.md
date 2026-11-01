# Policy Management

Policy Management является единственным каноническим владельцем неизменяемых версий Research Policy и их локализаций. Одновременно действует не более одной версии; прежние версии сохраняются как история.

Политика содержит название, описание, исходный язык, положительные признаки, отрицательные признаки и упорядоченный список самостоятельных целевых действий. Она не содержит алгоритм сопоставления, модель, threshold или consumer-specific configuration.

Локализация выполняется построчно через Kafka Translator и считается готовой только после проверки полного набора строк одной попытки. Частичный результат не смешивается с исходным снимком.

## Модель Policy

Новая версия содержит `title`, `description`, `source_language=en`, непустые `positive_terms`, непустые `negative_terms` и упорядоченные `target_actions`. Duplicate внутри одной polarity, пересечение polarities и exact duplicate action запрещены.

Policy не содержит model, embedding, threshold, matching algorithm, provider identity или consumer configuration. `policy_ref` равен SHA-256 канонического definition и является межсервисной identity; внутренняя числовая revision используется только operator API/UI.

## Жизненный цикл

Версия после создания неизменяема и имеет состояние `DRAFT`, `ACTIVE`, `RETIRED`, `SUPERSEDED` либо `WITHDRAWN`. Во всём владельце действует не более одной версии. Update создаёт новую version; delete сохраняет draft как `WITHDRAWN` и не удаляет bytes.

Activation сериализуется owner-local control row и в той же transaction создаёт outbox snapshot. Сохранённая legacy version остаётся byte-identical до явной operator replacement.

## Локализация

Consumer запрашивает только `target_language`; Policy Management сам выбирает текущий `policy_ref` и создаёт монотонную attempt. Каждая строка имеет stable source digest и attempt-local request identity.

READY создаётся только после проверки всех строк одной attempt по request id, source digest, source/target languages и result digest. Failure одной строки завершает attempt `FAILED`; английский canonical snapshot остаётся действующим. Retry создаёт новую attempt и не смешивает старые results.

## Доставка и совместимость

Publisher сохраняет exact CloudEvents bytes и digest до Kafka ACK. Consumer использует `read_committed`, идемпотентность `source + id` и фиксирует offset после owner-local transaction.

V3 snapshot без `target_actions` сохраняется для истории. Новый publisher использует V4; migration не добавляет action в прежние bytes. Consumer читает только принадлежащую ему часть полного snapshot.

## Нормативные ссылки

- [Контракт Policy Management](../api/policy-management.md)
- [Контракт перевода](../api/translation.md)
- [ADR-0120](../adr/20261013-0120-audit-preserving-policy-crud.md)
- [ADR-0121](../adr/20261013-0121-singleton-policy-without-key.md)
- [ADR-0124](../adr/20261013-0124-provider-owned-translation-execution.md)
- [ADR-0127](../adr/20261014-0127-policy-target-actions.md)
