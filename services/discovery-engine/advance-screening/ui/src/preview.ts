export type Job = {
  job_id: string; frontier_id: string; url: string | null;
  stage: string; state: string; outcome: string | null;
  attempt: number; created_at: string; finished_at: string | null; error_code?: string | null;
  review_pending?: boolean;
};
export type Queue = {
  owner: string; items: Job[]; filtered_total: number;
  counts: {state: string; count: number}[];
  outcomes: {accepted: number; rejected: number; uncertain: number; other: number};
  handoffs?: {published_jobs: number};
  intake?: {received_jobs: number; withdrawn_unfinished_jobs: number};
  queue?: {depth: number; operator_required: number};
  activity: {processed_jobs: number; completed_last_hour: number;
    completed_last_24_hours: number; observed_at: string};
};
export type Overview = {
  owner: string; mode: "PREVIEW" | "SERVICE"; processing_enabled: boolean;
  processing_requested?: boolean; activation_blocker: string | null; jobs: Queue;
  processes: {processes: {role: string; desired_state: string; effective_state?: string; revision: number}[]};
};

const MODEL_NOT_RUNNING_BLOCKERS = new Set([
  "ASC_COMPUTE_STOPPED",
  "ASC_COMPUTE_UNREACHABLE",
]);

export function assertPreview(value: Overview): Overview {
  if (value.owner !== "advance-screening" || !["PREVIEW", "SERVICE"].includes(value.mode)
      || typeof value.processing_enabled !== "boolean"
      || (value.mode === "PREVIEW" && (value.processing_enabled
        || value.activation_blocker !== "ASC_PREVIEW_ACTIVATION_DISABLED"))) {
    throw new Error("Некорректное состояние Advance Screening");
  }
  return value;
}

export function processingLabel(value: Overview | undefined, ru: boolean): string {
  if (!value) return ru ? "Состояние не получено" : "State not yet available";
  const worker = value.processes.processes.find(item => item.role === "worker");
  if (worker?.effective_state === "DRAINING") return ru ? "Обработка выключается" : "Processing is stopping";
  if (value.processing_enabled) return ru ? "Обработка включена" : "Processing enabled";
  if (value.activation_blocker === "ASC_TRAINING_QUEUE_HELD") return ru ? "Обработка удерживается прежним циклом; требуется операторское восстановление" : "Processing is held by a legacy cycle; operator recovery is required";
  if (MODEL_NOT_RUNNING_BLOCKERS.has(value.activation_blocker ?? "")) return ru ? "Обработка недоступна: вычислитель не запущен" : "Processing unavailable: compute is not running";
  if (value.activation_blocker === "ASC_COMPUTE_NOT_READY") return ru ? "Обработка недоступна: вычислитель запускается" : "Processing unavailable: compute is starting";
  if (value.activation_blocker === "ASC_COMPUTE_NOT_CONFIGURED") return ru ? "Обработка недоступна: поставщик не подключён" : "Processing unavailable: provider is not configured";
  if (value.activation_blocker === "ASC_WORKER_UNAVAILABLE") return ru ? "Обработка недоступна: нет состояния обработчика" : "Processing unavailable: worker status is missing";
  if (value.activation_blocker?.startsWith("ASC_COMPUTE_")) return ru ? "Обработка недоступна: вычислитель не готов" : "Processing unavailable: compute is not ready";
  if (value.activation_blocker === "ASC_PREVIEW_ACTIVATION_DISABLED") return ru ? "Обработка недоступна в режиме предпросмотра" : "Processing unavailable in preview mode";
  if (value.activation_blocker) return ru ? "Обработка недоступна" : "Processing unavailable";
  if (worker?.desired_state === "PAUSED") return ru ? "Обработка выключена" : "Processing disabled";
  return ru ? "Обработка включается" : "Processing is starting";
}

export function processingGuidance(value: Overview | undefined, ru: boolean): string | undefined {
  const blocker = value?.activation_blocker;
  if (MODEL_NOT_RUNNING_BLOCKERS.has(blocker ?? "")) return ru
    ? "Вычислитель не запущен. Запустите точный black-box выпуск через station, дождитесь READY и проверьте status. RESUME остаётся отдельной командой."
    : "Compute is not running. Start the exact black-box release through the station and verify READY. RESUME remains a separate command.";
  if (blocker === "ASC_COMPUTE_NOT_READY") return ru
    ? "Вычислитель запускается. Дождитесь свежего READY; station не включает очередь."
    : "Compute is starting. Wait for a fresh READY; the station does not enable the queue.";
  if (blocker === "ASC_COMPUTE_NOT_CONFIGURED") return ru
    ? "Подключите непрозрачного поставщика через compute station и проверьте точный digest."
    : "Connect the opaque provider through the compute station and verify its exact digest.";
  if (blocker === "ASC_WORKER_UNAVAILABLE") return ru
    ? "Сначала восстановите собственный worker Advance Screening и его свежий модельный статус; команда очереди не заменяет восстановление обработчика."
    : "Restore the Advance Screening worker and its fresh model status first; a queue command does not recover the worker.";
  if (blocker === "ASC_TRAINING_QUEUE_HELD") return ru
    ? "Очередь удерживает прежний цикл. Не удаляйте историю: выполните отдельное операторское восстановление и оставьте обработку PAUSED."
    : "A legacy cycle is holding the queue. Preserve history, perform explicit operator recovery, and keep processing PAUSED.";
  if (blocker === "ASC_PREVIEW_ACTIVATION_DISABLED") return ru
    ? "В режиме предпросмотра команды обработки запрещены."
    : "Processing commands are disabled in preview mode.";
  if (blocker) return ru
    ? `Обработка недоступна. Диагностический код: «${blocker}». Подробности находятся ниже, в блоке состояния вычислителя. Кнопка «Включить» управляет только очередью и не запускает provider.`
    : `Processing is unavailable. Diagnostic code: “${blocker}”. See compute status below. Enable controls only the queue and does not start the provider.`;
  return undefined;
}

export function canToggleProcessing(value: Overview | undefined): boolean {
  const worker = value?.processes.processes.find(item => item.role === "worker");
  if (!worker || value?.mode !== "SERVICE" || worker.effective_state === "DRAINING") return false;
  return worker.desired_state === "RUNNING" || value.activation_blocker === null;
}

export function displayCount(value: unknown, language = "ru"): string {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? value.toLocaleString(language === "ru" ? "ru-RU" : "en-US") : "—";
}

export function displayCompactNumber(value: number | undefined, language = "ru"): string {
  if (value === undefined || !Number.isFinite(value) || value < 0) return "—";
  const ru = language === "ru";
  const units = ru
    ? [{threshold: 1_000_000_000, label: "млрд"}, {threshold: 1_000_000, label: "млн"}, {threshold: 1_000, label: "тыс."}]
    : [{threshold: 1_000_000_000, label: "B"}, {threshold: 1_000_000, label: "M"}, {threshold: 1_000, label: "K"}];
  const unit = units.find(item => value >= item.threshold);
  const formatted = (unit ? value / unit.threshold : value).toLocaleString(ru ? "ru-RU" : "en-US", {maximumFractionDigits: 2});
  return unit ? `${formatted}${ru ? " " : ""}${unit.label}` : formatted;
}

export function displayHourlyRate(completedLast24Hours: unknown, language = "ru"): string {
  if (typeof completedLast24Hours !== "number" || !Number.isSafeInteger(completedLast24Hours) || completedLast24Hours < 0) return "—";
  return new Intl.NumberFormat(language === "ru" ? "ru-RU" : "en-US", {
    maximumFractionDigits: 2,
  }).format(completedLast24Hours / 24);
}

export function queueEtaHours(queue: Queue | undefined): number | undefined {
  const depth = queue?.queue ? queue.queue.depth : countStates(queue, ["PENDING", "RETRY", "RUNNING"]);
  if (typeof depth === "number" && (!Number.isSafeInteger(depth) || depth < 0)) return undefined;
  if (depth === undefined) return undefined;
  if (depth === 0) return 0;
  const completed = queue?.activity.completed_last_24_hours;
  return typeof completed === "number" && Number.isSafeInteger(completed) && completed > 0
    ? depth * 24 / completed : undefined;
}

export function displayQueueEta(hours: number | undefined, language = "ru"): string {
  const ru = language === "ru";
  if (hours === undefined || !Number.isFinite(hours) || hours < 0) return ru ? "Нет данных" : "Not enough data";
  if (hours === 0) return ru ? "Очередь обработана" : "Queue processed";
  if (hours < 1 / 60) return ru ? "Менее минуты" : "Less than a minute";
  if (hours < 1) return `${Math.ceil(hours * 60)} ${ru ? "мин" : "min"}`;
  if (hours < 24) return `${Math.ceil(hours)} ${ru ? "ч" : "h"}`;
  return `${Math.ceil(hours / 24).toLocaleString(ru ? "ru-RU" : "en-US")} ${ru ? "дн" : "days"}`;
}

export type Scope = "queue" | "operator" | "accepted" | "rejected" | "uncertain" | "all" | "failed" | "cancelled" | "other";
export const PAGE_SIZE = 25;
export function jobsPath(scope: Scope, offset: number, search: string): string {
  const params = new URLSearchParams({limit: String(PAGE_SIZE), offset: String(offset)});
  params.set(scope === "queue" ? "active_only" : "selection", scope === "queue" ? "true" : scope);
  if (search.trim()) params.set("search", search.trim());
  return "/jobs?" + params.toString();
}

export function safePageUrl(value: string | null): URL | undefined {
  try {
    const url = new URL(value ?? "");
    return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url : undefined;
  } catch { return undefined; }
}

export function countStates(queue: Queue | undefined, states?: string[]): number | undefined {
  if (!queue || queue.counts.some(row => !Number.isSafeInteger(row.count) || row.count < 0)) return undefined;
  return queue.counts.reduce((sum, row) => sum + (!states || states.includes(row.state) ? row.count : 0), 0);
}

export function jobRoute(job: Job, ru: boolean): string {
  if (job.review_pending && !["COMPLETED", "CANCELLED"].includes(job.state)) return ru ? "Требует решения оператора" : "Operator decision required";
  if (job.state !== "COMPLETED") return ru ? "Решение не принято" : "No final decision";
  switch (job.outcome) {
    case "ACCEPT": return ru ? "Положительное решение" : "Accepted decision";
    case "REJECT": return ru ? "Отсеяно" : "Rejected";
    case "REVIEW": return ru ? "Решение передать далее" : "Decision to pass on";
    default: return ru ? "Исторический или неподдерживаемый исход" : "Historical or unsupported outcome";
  }
}

export function canReviewJob(job: Job): boolean {
  return job.review_pending === true
    && ["OPERATOR_REVIEW", "RUNNING", "RETRY", "FAILED"].includes(job.state)
    && Number.isSafeInteger(job.attempt) && job.attempt >= 1;
}

export function jobState(state: string, ru: boolean): string {
  const names: Record<string, [string, string]> = {
    PENDING: ["Ожидает обработки", "Pending"], RETRY: ["Ожидает повторной попытки", "Awaiting retry"],
    RUNNING: ["В обработке", "Running"], COMPLETED: ["Обработка завершена", "Completed"],
    FAILED: ["Техническая ошибка · это не отсев", "Technical failure · not a rejection"],
    CANCELLED: ["Задание отменено · не возвращено в очередь", "Cancelled · not requeued"],
    OPERATOR_REVIEW: ["Ожидает решения оператора", "Awaiting operator decision"],
  };
  return names[state]?.[ru ? 0 : 1] ?? (ru ? "Неизвестное состояние: " : "Unknown state: ") + state;
}
