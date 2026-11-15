import { useEffect, useRef, useState } from "react";

export type ModelStatus = {
  owner: "advance-screening";
  mode: "SERVICE" | "PREVIEW";
  model: {
    status: "ADMITTED" | "NOT_ADMITTED" | "MISSING" | "BLOCKED" | "UNAVAILABLE";
    blocker: string | null;
    info: {
      name: "opaque-provider";
      version: string;
      bundle_digest: string;
      admission_status: "NOT_ADMITTED" | "QUALITY_ADMITTED";
      quality_admitted: boolean;
      capabilities: ["INFERENCE"];
    } | null;
  };
  provider: {
    contract: "opaque-provider-v1";
    task: "SITE_RELEVANCE";
    capabilities: ["INFERENCE"];
    implementation_in_repository: false;
    training_managed_by_drp: false;
  };
};

export function modelTitle(): string {
  return "Непрозрачный поставщик";
}

export function modelAvailability(
  model: ModelStatus["model"] | undefined,
  ru: boolean,
): string {
  if (!model) return ru ? "Состояние вычислителя не получено" : "Compute status unavailable";
  if (model.status === "UNAVAILABLE") return ru ? "Нет свежего состояния обработчика" : "No fresh worker status";
  if (model.status === "MISSING") return ru ? "Поставщик не подключён" : "Provider not configured";
  if (model.status === "NOT_ADMITTED") return ru ? "Выпуск не допущен" : "Release not admitted";
  if (model.status === "BLOCKED") return ru ? "Вычислитель не готов; причина в подробностях" : "Compute not ready; see details";
  return ru ? "Выпуск готов" : "Release ready";
}

export function modelIndicator(
  model: ModelStatus["model"] | undefined,
  stale: boolean,
  ru: boolean,
) {
  if (stale) return {phase: "unknown", label: ru ? "Данные вычислителя не обновлены" : "Compute data is stale"};
  if (!model || model.status === "UNAVAILABLE") return {phase: "unknown", label: modelAvailability(model, ru)};
  if (model.status === "MISSING") return {phase: "off", label: modelAvailability(model, ru)};
  if (model.status === "BLOCKED" || model.status === "NOT_ADMITTED") {
    return {phase: "starting", label: modelAvailability(model, ru)};
  }
  return {phase: "on", label: modelAvailability(model, ru)};
}

export function ModelDetailsContent({snapshot, stale, ru}: {
  snapshot: ModelStatus | undefined;
  stale: boolean;
  ru: boolean;
}) {
  const model = snapshot?.model;
  const info = model?.info;
  return <>
    <h2 id="model-details-title">{ru ? "Подробнее о вычислителе" : "Compute details"}</h2>
    {stale && <p role="status">{ru ? "Данные не обновлены; показан последний снимок." : "Data is stale; showing the last snapshot."}</p>}
    <p>{modelAvailability(model, ru)}</p>
    <dl>
      <dt>{ru ? "Граница" : "Boundary"}</dt><dd>{modelTitle()}</dd>
      <dt>{ru ? "Задача" : "Task"}</dt><dd>{snapshot?.provider.task ?? "—"}</dd>
      <dt>{ru ? "Выпуск" : "Release"}</dt><dd>{info?.version ?? "—"}</dd>
      <dt>{ru ? "Контрольная сумма" : "Digest"}</dt><dd>{info?.bundle_digest ?? "—"}</dd>
      <dt>{ru ? "Возможности" : "Capabilities"}</dt><dd>{info?.capabilities.join(", ") ?? "—"}</dd>
      <dt>{ru ? "Причина" : "Blocker"}</dt><dd>{model?.blocker ?? "—"}</dd>
    </dl>
    <p>{ru
      ? "Модель, веса, движок, параметры и обучение принадлежат поставщику и не раскрываются DRP."
      : "The model, weights, engine, parameters, and training belong to the provider and are not exposed to DRP."}</p>
    <details><summary>{ru ? "Технические данные" : "Technical data"}</summary><pre>{JSON.stringify(model, null, 2)}</pre></details>
  </>;
}

export function assertModelStatus(value: ModelStatus): ModelStatus {
  if (
    value.owner !== "advance-screening"
    || !["SERVICE", "PREVIEW"].includes(value.mode)
    || !["ADMITTED", "NOT_ADMITTED", "MISSING", "BLOCKED", "UNAVAILABLE"].includes(value.model?.status)
    || value.provider?.contract !== "opaque-provider-v1"
    || value.provider?.task !== "SITE_RELEVANCE"
    || value.provider?.implementation_in_repository !== false
    || value.provider?.training_managed_by_drp !== false
    || value.provider?.capabilities?.join(",") !== "INFERENCE"
    || (value.model.status === "ADMITTED"
      && value.model.info?.admission_status !== "QUALITY_ADMITTED")
    || (value.model.info && value.model.info.capabilities?.join(",") !== "INFERENCE")
  ) {
    throw new Error("Invalid owned compute status");
  }
  return value;
}

export function ModelSummary({snapshot, stale, ru}: {
  snapshot: ModelStatus | undefined;
  stale: boolean;
  ru: boolean;
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const detailsOpener = useRef<HTMLButtonElement>(null);
  const model = snapshot?.model;
  const info = model?.info;
  const indicator = modelIndicator(model, stale, ru);
  useEffect(() => {
    if (!detailsOpen) return;
    const dialog = dialogRef.current;
    const opener = detailsOpener.current;
    dialog?.showModal();
    return () => { dialog?.close(); opener?.focus(); };
  }, [detailsOpen]);
  return <>
    <section className="summary model-summary" aria-label={ru ? "Состояние вычислителя" : "Compute status"}>
      <div><label>{ru ? "Вычислительный выпуск" : "Compute release"}</label>
        <strong className="metric-value model-value">{info?.version ?? (ru ? "Не подключён" : "Not configured")}</strong>
        <span className={"processing-state processing-" + indicator.phase} role="status">
          <span className="processing-state-indicator" aria-hidden="true" />{indicator.label}
        </span>
        <button ref={detailsOpener} type="button" className="quiet compact model-details-link" disabled={!snapshot}
          aria-haspopup="dialog" onClick={() => setDetailsOpen(true)}>{ru ? "Подробнее о вычислителе" : "Compute details"}</button>
      </div>
      <div><label>{ru ? "Граница реализации" : "Implementation boundary"}</label>
        <strong className="metric-value model-value">{modelTitle()}</strong>
        <small>{ru ? "DRP проверяет только задачу, digest, свежесть и INFERENCE." : "DRP validates only task, digest, freshness, and INFERENCE."}</small>
        <small>{ru ? "Внутренняя модель и обучение не находятся в этом репозитории." : "The internal model and training are not stored in this repository."}</small>
      </div>
    </section>
    {detailsOpen && <dialog ref={dialogRef} className="owner-detail model-details" aria-labelledby="model-details-title"
      onCancel={event => { event.preventDefault(); setDetailsOpen(false); }}>
      <ModelDetailsContent snapshot={snapshot} stale={stale} ru={ru} />
      <button type="button" className="quiet compact" onClick={() => setDetailsOpen(false)}>{ru ? "Закрыть" : "Close"}</button>
    </dialog>}
  </>;
}
