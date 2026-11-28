# API Advance Screening

API принадлежит только Advance Screening. Межсервисные предметные данные передаются через Kafka; HTTP используется для operator/readiness и owner-local compute boundary.

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/healthz` | Живость процесса |
| GET | `/readyz` | Готовность owner schema |
| GET | `/overview` | Сводка обработки |
| GET | `/jobs` | Очередь с bounded pagination/filter |
| GET | `/jobs/{job_id}` | Детали собственного задания |
| GET | `/jobs/{job_id}/evidence` | Собственное evidence |
| GET | `/compute-submissions` | Глобальный журнал: `PENDING` либо `ALL`, offset/limit |
| GET | `/jobs/{job_id}/compute-submissions` | История отправок задания, cursor `before_attempt` |
| GET | `/jobs/{job_id}/compute-submissions/{submission_id}` | Сохранённые конверты, версии и ключи команд |
| POST | `/jobs/{job_id}/compute-submissions/{submission_id}/reconciliation` | Явное разрешение повтора либо техническое завершение |
| POST | `/jobs/{job_id}/decision` | Идемпотентное решение оператора |
| GET | `/model/status` | Нейтральный opaque-provider status |
| GET | `/processes` | Process Control projection |
| GET | `/processes/commands` | История Process Control commands |
| POST | `/processes/{role}/commands` | `PAUSE`/`RESUME` с expected revision |
| GET | `/publication` | Текущий Kafka publication status |
| GET | `/delivery` | Owner outbox/delivery projection |
| GET | `/egress-access` | Owner-local Public Egress Gateway projection |
| GET | `/database-certificate` | Состояние сертификата БД |
| GET | `/telemetry-certificates` | Состояние сертификатов телеметрии |
| GET | `/internal/modelz` | Ограниченная техническая проекция compute |
| GET | `/metrics` | Owner-local Prometheus metrics |
| GET | `/docs` | Swagger UI |
| GET | `/openapi.json` | OpenAPI schema |

Operator routes требуют OIDC bearer identity с ролью `discovery.web.operator`. Технические `/healthz` и `/readyz` не содержат предметной готовности. `/internal/modelz` доступен только owner-local status publisher и возвращает `ONLINE`, `OFFLINE` или `UNKNOWN` без endpoint, model identity или credentials.

Параметры `/jobs` следуют общей [маске операторского поиска](../../../docs/api/discovery-cascade.md#операторский-поиск): `*` соответствует любой последовательности, `?` — одному символу. Фильтр применяется до пагинации и не расширяет owner boundary.

На закрытом интерфейсе mTLS провайдер предоставляет `GET /healthz` для проверки живости, `GET /readyz` для проверки готовности и `POST /v1/analyze` для анализа материалов сайта. Формат запроса и ответа определён в [SPEC.md](SPEC.md#непрозрачный-compute-provider).

Машиночитаемая опись фактических GET/POST routes для проверки документации:

```text
GET /healthz
GET /readyz
GET /internal/modelz
GET /overview
GET /jobs
GET /model/status
GET /jobs/{job_id}
GET /jobs/{job_id}/evidence
GET /compute-submissions
GET /jobs/{job_id}/compute-submissions
GET /jobs/{job_id}/compute-submissions/{submission_id}
POST /jobs/{job_id}/compute-submissions/{submission_id}/reconciliation
GET /publication
GET /delivery
POST /jobs/{job_id}/decision
GET /egress-access
GET /database-certificate
GET /telemetry-certificates
GET /metrics
GET /processes
GET /processes/commands
POST /processes/{role}/commands
GET /docs
GET /docs/init.js
GET /docs/assets/swagger-ui-bundle.js
GET /docs/assets/swagger-ui.css
```
