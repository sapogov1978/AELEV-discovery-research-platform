# Показатели и цели эксплуатации

Этот документ задаёт обязательную форму SLI/SLO, но не выдаёт непроверенный production-статус. Конкретная площадка до допуска фиксирует окно, численный порог и источник измерения для каждого показателя; пустое значение либо отсутствие независимого источника блокирует production admission.

| Класс | SLI | Обязательная цель площадки | Источник |
|---|---|---|---|
| Operator access | доля успешных OIDC-входов и загрузок Platform UI среди допустимых попыток | численный месячный процент и error budget | Keycloak, Platform UI и blackbox metrics |
| Owner API | доля допустимых запросов, завершённых без 5xx и timeout | процент и latency percentiles по owner API | owner metrics и traces |
| Kafka delivery | возраст старейшего допустимого сообщения, consumer lag и доля terminal delivery | предел возраста/lag отдельно для каждой owner topic | Kafka и owner inbox/outbox metrics |
| Discovery stage | время от принятого входа до terminal результата, доля retry/quarantine | percentile и предел backlog по каждой стадии | owner queue projection |
| Research Package | время от принятой области до опубликованной точной версии | percentile с отдельным `model-unavailable` | cross-owner evidence journal |
| Telemetry | возраст последней подтверждённой owner delivery | предел свежести; readiness не использует неподтверждённую отправку | durable telemetry receiver |
| Recovery | фактические RPO/RTO по owner store и типу аварии | численные RPO/RTO после restore drill | подписанный drill report |

`/healthz` измеряет живость процесса, `/readyz` — готовность принимать допустимую работу; ни один endpoint не заменяет SLO. Planned pause, отсутствие отдельно подключаемого compute provider и отклонённый недопустимый запрос учитываются отдельно и не превращаются автоматически в успешность или отказ.

Error budget не разрешает обход fail-closed security, потерю канонических данных, удаление истории, blind retry внешнего воздействия или `RESUME` без владельческого решения. Снижение доступности безопаснее неаудируемого увеличения риска.
