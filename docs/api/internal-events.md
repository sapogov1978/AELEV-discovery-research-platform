# Внутренние события

Межсервисные события используют CloudEvents 1.0, структурированный JSON, неизменяемые `id`, `source`, `type`, `time=recorded_at`, correlation/causation identifiers, trace context, schema version и provenance.

Topic, owner, publisher, consumer, partition key, retention and compatibility относятся к точной major-версии. Изменение required field, смысла поля, partition key или topic является новой major-версией. Старый consumer сохраняется до подтверждённого drain.

События доставляются at least once. Потребитель отклоняет тот же `source + id` с другими байтами и безопасно игнорирует точный повтор. `read_committed` обязателен для transactional publishers.

Сервисные экспортированные contract artifacts являются единственным исполняемым снимком этого audit repository; глобальный каталог исходного проекта не входит в продукт.
