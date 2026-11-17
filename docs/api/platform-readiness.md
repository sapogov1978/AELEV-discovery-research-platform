# Объявленные барьеры runtime, версия 1

Optional `gates` в [owner workflow](platform-workflow.md) задаёт отдельный gate **каждого** runtime instance. Если поле присутствует, неполное/лишнее покрытие отклоняется до выполнения; operation tasks завершаются по собственному exit status. Без поля сохранён прежний порядок команд. Gate проходит после успешного start и свежей сверки container/image/config у целевого владельца, до любого следующего шага DAG. Все gates, private probe files и helper hash проверяются до effects и связываются plan fingerprint.

## Docker health

Объект содержит ровно `kind="docker-health"`, целые `timeout_seconds` (1–600) и `interval_seconds` (1–30, не больше timeout). `healthy` подтверждает только предусмотренную recipe пробу. `starting` допускает ограниченное ожидание; отсутствие healthcheck, `unhealthy` и неработающий процесс закрыто останавливают workflow. Наличие container `running` не заменяет readiness зависимостей — это разграничивает [Compose startup order](https://docs.docker.com/compose/how-tos/startup-order/).

## HTTP gate

К общим timeout/interval добавляются ровно `endpoint`, `path`, `request_timeout_seconds`, `tls`, `body`. Endpoint выбирается по имени **из endpoints данного inventory instance**, а не произвольным URL. Он уже связан placement validator с адресом/alias назначенного узла. Допустимы только технические `/readyz`, `/healthz`, `/api/health`, `/-/ready`, `/health/ready`, `/health`; предметные endpoints не вызываются. Никакого обнаружения сервисов или замены опубликованных адресов нет.

`body` содержит ровно `kind` и `expected`: `json` требует точное JSON значение, `json-fields` — точные scalar fields нативного технического ответа, `text` — точные UTF-8 bytes без trim. Expected JSON ограничен 32 top-level scalar fields/4096 encoded bytes. Для `/readyz` разрешён только `json` с `{"status":"ready"}`, для `/healthz` — только `{"status":"ok"}`, без дополнительных полей и partial matching, по [ADR-0134](../adr/20261015-0134-uniform-http-probes-and-owner-unique-aliases.md). Для JSON обязателен `application/json`; duplicate keys, NaN, другое тело и превышение 16 KiB отклоняются. HTTP 200 обязателен; 429/502/503/504 означают временную неготовность, остальные неуспешные codes блокируют gate.

HTTPS всегда проверяет CA и hostname стандартным [Python SSLContext](https://docs.python.org/3.13/library/ssl.html#ssl.create_default_context), с минимум TLS 1.2. `tls` содержит ровно `ca`, `client`, `peer_uri`. CA — `{path, sha256}`, client — `null` или `{certificate: {path, sha256}, key: {path, sha256}}`. Все controller files — regular, operator-owned, owner-only, без symlinks, до 1 MiB; raw hashes проверяются перед каждым probe, client pair загружается без интерактивного запроса пароля. Credentials в arguments/environment не передаются. Encrypted key требует штатной предварительной доставки используемого owner input; helper не реализует vault/KMS.

`peer_uri` — `null` для обычного hostname-authenticated operator endpoint либо точная ожидаемая SPIFFE URI. Во втором случае до HTTP проверяется **ровно одна URI SAN**, равная ожидаемой: [X509-SVID](https://spiffe.io/docs/latest/spiffe-specs/x509-svid/) запрещает несколько URI SAN. Это дополнительная проверка identity; credential issuance/profile admission сохраняются у владельца. Неправильная CA/hostname/URI и TLS error не маскируются retry. Plain HTTP допускается только с `tls=null`, inventory mode `local` и явным loopback `127.0.0.1`/`::1`/`localhost`; distributed plaintext закрыто запрещён.

Оператор использует [http.client](https://docs.python.org/3.13/library/http.client.html#http.client.HTTPSConnection): proxy environment и redirects не применяются, SSO redirect не считается готовностью. Сжатый ответ отклоняется. Ни remote body, ни keys/certificates не входят в public outcome. Ограниченный child результат содержит только fixed status/code и HTTP status; его request/result остаются в private controller evidence.

## Время, повтор и последствия

HTTP socket timeout — целое 1–10 секунд и не больше общего gate timeout. Отдельный `-I -S -B` child дополнительно ограничен wall-clock timeout: не больше остатка gate deadline и `request_timeout_seconds + 0.5` на завершение процесса. Это ограничивает также медленный поток ответа, для которого socket timeout сам по себе не является общим пределом. GET не выполняет owner mutation. `TimeoutExpired` read-only probe означает неготовность; start/task этим исключением не повторяются.

Между пробами controller ждёт только объявленный интервал и заново сверяет owner status через SDK с оставшимся deadline. Unknown SDK transport/receipt прерывает gate для reconciliation, а не становится поводом повторить воздействие. Gate deadline начинается после подтверждённого owner step/первой fresh status; прежний самостоятельный timeout самого owner command сохраняется. `status` выполняет одну текущую пробу и не ждёт готовности, не стартует роли и не выполняет tasks. `prepare` только валидирует declarations/inputs, не исполняя gates.

Положительный ответ — `DECLARED_GATE_PASSED` с kind/count observations и свежим owner result. Итог `declared_runtime_gates_verified=true` подтверждает прохождение всех объявленных gates в данном запуске. `owner_readiness_verified`, `owner_quality_admission_verified`, `ready_to_start`, полный E2E и physical proof остаются `false`: операторская declaration не подменяет владельческие quality/security/cascade критерии и не выдаёт `RESUME`.

До реализации объявлен прогноз 60–90 минут на code, отрицательные/настоящие TLS проверки и native DAG proof. Scope сопоставлен с ADR-0015/0134, точными source/image/config bindings, private-input preparation и durable replay: прежний успешный start не подменяет текущий gate, source generations/endpoints/Process Control не меняются.
