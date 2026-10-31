import { useEffect, useRef, useState } from "react";
import type Keycloak from "keycloak-js";
import { displayCount } from "./preview";

export type ModelStatus = {
  owner: "advance-screening"; mode: "SERVICE" | "PREVIEW";
  model: {status: "ADMITTED" | "REVIEW_ONLY" | "STAND_HEURISTIC" | "MISSING" | "BLOCKED" | "UNAVAILABLE"; blocker: string | null;
    info: {name?: string; quantization?: string | null; version: string; bundle_digest: string; admission_status: string;
      training_record_count: number | null; languages: string[]; quality_admitted?: boolean; routing_policy?: {
        version: string; accept_above?: number; reject_below?: number; accept_min?: number; reject_min?: number;
      } | null} | null};
  labels: {digest: string; operator_decisions_total: number; eligible_count: number | null;
    positive_count: number | null; negative_count: number | null; excluded_count: number | null; blocker: string | null};
  training: {trainer_available: boolean; active: boolean; validation_todo?: string | null;
    cycle?: {job_id: string; phase: string; updated_at: string; reason?: string | null} | null; latest: {
    job_id: string; state: string; reason: string | null; result: {
      training_record_count: number; validation_record_count: number; quality_admitted: false;
    } | null;
  } | null};
};

export function modelTitle(info: ModelStatus["model"]["info"] | undefined): string {
  if (!info) return "—";
  const name = (info.name || info.version).split("@")[0].split("/").pop() || "—";
  return info.quantization ? `${name} · ${info.quantization}` : name;
}

export function modelAvailability(model: ModelStatus["model"] | undefined, ru: boolean): string {
  if (!model) return ru ? "Состояние модели не получено" : "Model status unavailable";
  if (model.status === "BLOCKED") {
    if (["ASC_QWEN_HOST_STOPPED", "ASC_QWEN_HOST_STATUS_UNAVAILABLE"].includes(model.blocker ?? "")) return ru ? "Модель не запущена" : "Model is not running";
    if (model.blocker === "ASC_QWEN_HOST_STARTING") return ru ? "Модель запускается" : "Model starting";
    if (model.blocker?.startsWith("ASC_QWEN_HOST_MEMORY_") || model.blocker === "ASC_QWEN_BLOCKED_MEMORY") {
      return ru ? "Ожидает свободную память" : "Waiting for available memory";
    }
    return ru ? "Вычислитель не готов; причина в подробностях" : "Runtime not ready; see details";
  }
  if (model.status === "UNAVAILABLE") return ru ? "Нет свежего состояния обработчика" : "No fresh worker status";
  return "";
}

export function standRoutingDescription(info: ModelStatus["model"]["info"] | undefined, ru: boolean): string {
  const policy = info?.routing_policy;
  if (policy?.version === "STAND_POSITIVE_RELEVANCE_V1" && policy.accept_above === 85 && policy.reject_below === 60) {
    return ru ? "Соответствие политике: выше 85 — принять; 60–85 включительно — оператору; ниже 60 — отсев при достаточном материале. Балл модели не является измеренной точностью."
      : "Policy relevance: above 85 — accept; 60–85 inclusive — operator; below 60 — reject with sufficient material. The model score is not measured accuracy.";
  }
  if (policy?.version === "STAND_SELF_ASSESSMENT_V1" && policy.accept_min === 90 && policy.reject_min === 95) {
    return ru ? "Прежняя политика: «подходит» с уверенностью ≥90 — принять; «не подходит» с уверенностью ≥95 — отсев при достаточном материале. Это две разные оценки уверенности, не единая шкала соответствия и не измеренная точность."
      : "Legacy policy: matches with confidence ≥90 — accept; does not match with confidence ≥95 — reject with sufficient material. These are separate confidence scores, not one relevance scale or measured accuracy.";
  }
  return ru ? "Стендовая политика: параметры не получены. Независимый допуск качества не подтверждён."
    : "Stand policy: parameters unavailable. Independent quality admission is not confirmed.";
}

export function modelIndicator(model: ModelStatus["model"] | undefined, stale: boolean, ru: boolean) {
  if (stale) return {phase: "unknown", label: ru ? "Данные модели не обновлены" : "Model data is stale"};
  if (!model || model.status === "UNAVAILABLE") return {phase: "unknown", label: modelAvailability(model, ru)};
  if (model.status === "MISSING") return {phase: "off", label: ru ? "Модель не подключена" : "Model not configured"};
  if (model.status === "BLOCKED") return {phase: ["ASC_QWEN_HOST_STOPPED", "ASC_QWEN_HOST_STATUS_UNAVAILABLE"].includes(model.blocker ?? "") ? "off" : "starting", label: modelAvailability(model, ru)};
  return {phase: "on", label: ru ? "Модель готова" : "Model ready"};
}

export function ModelDetailsContent({snapshot, stale, ru}: {
  snapshot: ModelStatus | undefined; stale: boolean; ru: boolean;
}) {
  const model = snapshot?.model;
  const info = model?.info;
  return <>
    <h2 id="model-details-title">{ru ? "Подробнее о модели" : "Model details"}</h2>
    {stale && <p role="status">{ru ? "Данные не обновлены; показан последний полученный снимок." : "Data is stale; showing the last received snapshot."}</p>}
    <p>{model?.status === "ADMITTED" ? (ru ? "Допущена" : "Admitted") : model?.status === "STAND_HEURISTIC" ? standRoutingDescription(info, ru) : model?.status === "REVIEW_ONLY" ? (ru ? "Оценка сайта — решение оператора" : "Site prediction — operator decision") : model?.status === "BLOCKED" || model?.status === "UNAVAILABLE" ? modelAvailability(model, ru) : (ru ? "Нет работающей допущенной модели" : "No available admitted model")}</p>
    <dl>
      <dt>{ru ? "Модель" : "Model"}</dt><dd>{modelTitle(info)}</dd>
      <dt>{ru ? "Квантизация" : "Quantization"}</dt><dd>{info?.quantization || (ru ? "Не указана" : "Not specified")}</dd>
      <dt>{ru ? "Полный идентификатор" : "Full identifier"}</dt><dd>{info?.version ?? "—"}</dd>
      <dt>{ru ? "Контрольная сумма выпуска" : "Release digest"}</dt><dd>{info?.bundle_digest ?? "—"}</dd>
      <dt>{ru ? "Языки" : "Languages"}</dt><dd>{info?.languages.length ? info.languages.join(", ") : (ru ? "Не указаны" : "Not specified")}</dd>
    </dl>
    {snapshot?.training.validation_todo === "TODO_MVP_ASC_LORA_REAL_VALIDATION" && <p>{ru ? "Реальная проверка дообучения отложена до достаточной собственной разметки и подтверждения оператора. Непроверенный адаптер не применяется." : "Real retraining validation awaits sufficient service-local labels and operator confirmation. Unverified adapters are not activated."}</p>}
    <details><summary>{ru ? "Технические данные" : "Technical data"}</summary><pre>{JSON.stringify(model, null, 2)}</pre></details>
  </>;
}

export function assertModelStatus(value: ModelStatus): ModelStatus {
  if (value.owner !== "advance-screening" || !["SERVICE", "PREVIEW"].includes(value.mode)
      || !/^sha256:[0-9a-f]{64}$/.test(value.labels?.digest)
      || typeof value.training?.active !== "boolean"
      || !["ADMITTED", "REVIEW_ONLY", "STAND_HEURISTIC", "MISSING", "BLOCKED", "UNAVAILABLE"].includes(value.model?.status)
      || (value.model.status === "ADMITTED" && (!value.model.info || !["APPROVED", "QUALITY_ADMITTED"].includes(value.model.info.admission_status)))
      || (value.model.info?.admission_status === "QUALITY_ADMITTED" && value.model.info.quality_admitted !== true)
      || (value.model.status === "REVIEW_ONLY" && (!value.model.info || value.model.info.admission_status !== "REVIEW_ONLY"))
      || (value.model.status === "STAND_HEURISTIC" && value.model.info?.admission_status !== "STAND_HEURISTIC")) {
    throw new Error("Invalid owned model status");
  }
  return value;
}

export function trainingReason(reason: string | null | undefined, ru: boolean): string {
  const reasons: Record<string, [string, string]> = {
    ASC_TRAINING_NO_LABELS: ["Нет пригодных тематических решений оператора", "No eligible thematic operator labels"],
    ASC_LORA_REAL_VALIDATION_PENDING: ["Ожидается реальная проверка дообучения; прежняя модель сохранена", "Real retraining validation pending; previous model retained"],
    ASC_TRAINING_ROLLED_BACK: ["Сохранена прежняя модель", "Previous model retained"],
    ASC_TRAINING_BRIDGE_RESULT_MISMATCH: ["Отчёт вычислителя не соответствует плану; очередь удерживается", "Executor report does not match the plan; queue remains held"],
    ASC_TRAINING_COMPONENT_PROOF_INVALID: ["Проверка кандидата неполна; выполняется откат", "Candidate verification is incomplete; rolling back"],
    ASC_TRAINING_COMPONENT_STATE_INVALID: ["Ответ вычислителя не распознан; выполняется откат", "Executor state is invalid; rolling back"],
    ASC_MLX_BLOCKED_MEMORY: ["Обучение ждёт свободную память", "Training awaits available memory"],
    ASC_TRAINING_QUALITY_NOT_IMPROVED: ["Улучшение не подтверждено; прежняя модель сохранена", "No verified improvement; previous model retained"],
    ASC_TRAINING_NEEDS_FRESH_INDEPENDENT_CLASSES: ["Не хватает свежих независимых примеров обоих классов", "Fresh independent examples of both classes are required"],
    ASC_QWEN_LORA_EXECUTOR_NOT_IMPLEMENTED: ["Обучение LoRA пока не подключено", "LoRA training is not connected yet"],
    ASC_TRAINING_FOREIGN_LABEL_OWNER: ["Владелец разметки неизвестен или это другой сервис", "Label owner is unknown or belongs to another service"],
    ASC_TRAINING_NEEDS_INDEPENDENT_CLASSES: ["Недостаточно независимых примеров обоих классов для разбиения", "Insufficient independent examples of both classes for splitting"],
    ASC_TRAINING_SPLIT_CLASS_COVERAGE: ["Нельзя разделить семейства без утечки между выборками", "Families cannot be split without leakage"],
    ASC_TRAINING_CONFLICTING_LABELS: ["У одинакового материала есть противоречащие метки", "Identical material has conflicting labels"],
    ASC_TRAINING_CANDIDATE_NOT_ADMITTED: ["Кандидат ожидает независимой проверки; рабочая модель не изменена", "Candidate awaits independent admission; the serving model is unchanged"],
    ASC_TRAINING_CORPUS_LIMIT: ["Корпус превышает лимит этого исполнителя", "The corpus exceeds this executor's limit"],
    ASC_TRAINING_FAMILY_COMPARISON_LIMIT: ["Превышен предел сравнения семейств документов", "Document-family comparison limit exceeded"],
    ASC_TRAINING_ARTIFACT_LIMIT: ["Кандидат превышает допустимый размер", "Candidate exceeds the size limit"],
    ASC_TRAINING_FEATURES_UNAVAILABLE: ["Для разбиения недоступны тематические признаки", "The split has unavailable thematic features"],
    ASC_TRAINING_FEATURES_OR_LIMIT_INVALID: ["Признаки или размер корпуса не подходят этому исполнителю", "Features or corpus size are unsupported by this executor"],
    ASC_TRAINING_RETRIES_EXHAUSTED: ["Технические попытки обучения исчерпаны", "Training technical retries exhausted"],
  };
  return reason ? reasons[reason]?.[ru ? 0 : 1] ?? reason : "";
}

export function ModelSummary({snapshot, stale, keycloak, ru, onRefresh}: {
  snapshot: ModelStatus | undefined; stale: boolean; keycloak: Keycloak; ru: boolean; onRefresh: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [detailsOpen, setDetailsOpen] = useState(false);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const detailsOpener = useRef<HTMLButtonElement>(null);
  const inFlight = useRef(false);
  const model = snapshot?.model;
  const info = model?.info;
  const labels = snapshot?.labels;
  const indicator = modelIndicator(model, stale, ru);
  const latest = snapshot?.training.latest;
  const phase = snapshot?.training.active ? snapshot.training.cycle?.phase : undefined;
  const phases: Record<string, [string, string]> = {
    SUBMITTED: ["Ожидание вычислителя", "Waiting for compute"], STARTED: ["Подготовка проверки", "Preparing evaluation"],
    BASELINE: ["Проверка прежней модели", "Evaluating previous model"], TRAINING: ["Обучение адаптера", "Training adapter"],
    EXPORTED: ["Проверка нового адаптера", "Evaluating new adapter"], PREPARED: ["Проверка допуска", "Checking admission"],
    RETRY: ["Ожидание повторной попытки", "Waiting to retry"], RECHECK: ["Перепроверка операторской очереди", "Rechecking operator queue"],
    WAITING_MEMORY: ["Ожидание памяти для обучения", "Waiting for training memory"],
  };
  const language = ru ? "ru" : "en";
  const states: Record<string, [string, string]> = {
    PENDING: ["Ожидает запуска", "Queued"], RUNNING: ["Идёт обучение", "Training"],
    SUCCEEDED: ["Кандидат обучен", "Candidate trained"], BLOCKED: ["Обучение заблокировано", "Training blocked"],
    FAILED: ["Ошибка обучения", "Training failed"],
  };
  useEffect(() => {
    if (!detailsOpen) return;
    const dialog = dialogRef.current;
    const opener = detailsOpener.current;
    dialog?.showModal();
    return () => { dialog?.close(); opener?.focus(); };
  }, [detailsOpen]);
  async function forceTraining() {
    if (!snapshot || stale || snapshot.mode !== "SERVICE" || inFlight.current || snapshot.training.active) return;
    inFlight.current = true; setBusy(true); setError("");
    const body = JSON.stringify({expected_corpus_digest: snapshot.labels.digest});
    try {
      await keycloak.updateToken(30);
      const response = await fetch("/api/model/training", {method: "POST", credentials: "omit", cache: "no-store",
        signal: AbortSignal.timeout(10000), body,
        headers: {Authorization: "Bearer " + keycloak.token, "Content-Type": "application/json"}});
      if (response.status === 409) {
        setError(ru ? "Состояние обучения изменилось. Данные обновляются." : "Training state changed. Refreshing data.");
      } else if (!response.ok) {
        throw new Error("HTTP " + response.status);
      }
    } catch {
      setError(ru ? "Запуск не подтверждён. Можно повторить тот же запрос." : "Request not confirmed. You can retry it.");
    } finally {inFlight.current = false; setBusy(false); onRefresh();}
  }
  return <><section className="summary model-summary" aria-label={ru ? "Состояние модели" : "Model status"}>
    <div><label>{ru ? "Версия модели" : "Model version"}</label>
      <strong className="metric-value model-value">{info ? modelTitle(info) : model?.status === "MISSING" ? (ru ? "Не подключена" : "Not configured") : "—"}</strong>
      <span className={"processing-state processing-" + indicator.phase} role="status">
        <span className="processing-state-indicator" aria-hidden="true" />{indicator.label}
      </span>
      <button ref={detailsOpener} type="button" className="quiet compact model-details-link" disabled={!snapshot}
        aria-haspopup="dialog" onClick={() => setDetailsOpen(true)}>{ru ? "Подробнее о модели" : "Model details"}</button>
    </div>
    <div><label>{ru ? "Обучение модели" : "Model training"}</label>
      <strong className="metric-value model-value">{displayCount(labels?.eligible_count, language)} {ru ? "примеров для дообучения" : "examples for retraining"}</strong>
      <small>{ru ? "Использовано в рабочей модели: " : "Used by the serving model: "}{displayCount(info?.training_record_count, language)}
        {ru ? "; это не точность модели" : "; not model accuracy"}</small>
      <small>{ru ? "Решения оператора: " : "Operator labels: "}
        {"+" + displayCount(labels?.positive_count, language) + " / −" + displayCount(labels?.negative_count, language)}</small>
      <small>{ru ? "Непригодных: " : "Ineligible: "}{displayCount(labels?.excluded_count, language)}</small>
      {model?.status === "MISSING" && <small>{ru ? "Начальная разметка: откройте «Подробнее» во «Входящих» и примите собственное решение." : "Initial labels: open Details in Incoming and record your decision."}</small>}
      <small className="training-state">{phase && phases[phase] ? phases[phase][ru ? 0 : 1] : latest ? states[latest.state]?.[ru ? 0 : 1] ?? latest.state : snapshot ? (ru ? "Ещё не запускалось" : "Never requested") : "—"}</small>
      <small>{trainingReason(snapshot?.training.active ? snapshot.training.cycle?.reason ?? labels?.blocker : latest?.reason ?? labels?.blocker, ru)}</small>
      {latest?.result && <small>{"TRAIN " + displayCount(latest.result.training_record_count, language) + " · VALIDATION " + displayCount(latest.result.validation_record_count, language)}</small>}
      {snapshot && !snapshot.training.trainer_available && <small>{ru ? "Обучающий исполнитель недоступен; запрос сохранится в очереди" : "Trainer unavailable; requests remain queued"}</small>}
      <button className="quiet compact training-toggle" disabled={busy || stale || snapshot?.mode !== "SERVICE" || snapshot.training.active}
        onClick={() => void forceTraining()}>{busy ? (ru ? "Отправка…" : "Sending…") : (ru ? "Дообучить" : "Retrain")}</button>
      {stale && <small>{ru ? "Состояние модели не обновлено; запуск недоступен" : "Model status is stale; requests disabled"}</small>}
      {error && <small role="alert">{error}</small>}
    </div>
  </section>
    {detailsOpen && <dialog ref={dialogRef} className="owner-detail model-details" aria-labelledby="model-details-title"
      onCancel={event => { event.preventDefault(); setDetailsOpen(false); }}>
      <ModelDetailsContent snapshot={snapshot} stale={stale} ru={ru} />
      <button type="button" className="quiet compact" onClick={() => setDetailsOpen(false)}>{ru ? "Закрыть" : "Close"}</button>
    </dialog>}
  </>;
}
