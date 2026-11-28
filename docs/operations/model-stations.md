# Непрозрачные вычислительные поставщики

DRP не поставляет модели, веса, движки, provider SDK, prompts, training runtime или установщики вычислительных станций. Advance Screening и Deep Screening подключают отдельно выпущенный black-box provider через владельческий контракт `opaque-provider-v1`; перевод принадлежит Platform Infrastructure и потребляется только через его публичный контракт.

## Что предоставляет оператор

- immutable provider image в форме `registry/name@sha256:<digest>`;
- owner-local release descriptor с точным SHA-256;
- endpoint и mTLS-материал клиента в локальном secret root;
- подтверждённые task, capability, identity и admission scope;
- bounded live-test и rollback artifact для целевой площадки.

Значения модели, движка, внешнего provider, токена и способа обучения не передаются в DRP-конфигурацию. Секреты не вводятся в чат, не входят в `.env` и не сохраняются в Git.

## Проверка и запуск

1. Сверьте owner, task, `INFERENCE`, release digest и image digest.
2. Проверьте URI SAN/SPIFFE identity и права secret root без чтения закрытого ключа.
3. Выполните `station.py doctor` и `prepare`; они проверяют только внешний контракт и не загружают модель из DRP.
4. Запустите provider отдельно от обычного `./drp up`.
5. Сверьте свежий `READY` в заголовке ответа `GET /readyz` и выполните ограниченную проверку анализа через `POST /v1/analyze`.
6. Проверьте собственный статус владельца и сохранённую очередь. `RESUME` требует отдельного явного решения и не следует из успешного health check.

Compose-файл станции содержит единственный exact image и не переопределяет его `environment`, `command` или `entrypoint`. DRP не обращается к Docker API поставщика и не пытается определить модель по образу.

## Замена и отказ

Перед заменой worker переводится в `PAUSE`, затем ожидаются нулевые active leases. Очередь, attempts, operator decisions, outbox и исторические evidence сохраняются. После замены требуется новый свежий статус с точным release digest и bounded test. Неизвестный или недоступный provider даёт `UNKNOWN`; явно остановленный или отсутствующий — `OFFLINE`. Ни одно из этих состояний не разрешает автоматический `RESUME`. При смене маршрута анализа обновите клиент владельца и закреплённый образ провайдера до обработки заданий.

Нормативный транспорт описан в [model-compute API](../api/model-compute.md), граница владения — в [ADR-0012](../adr/20261109-0012-opaque-compute-providers.md).
