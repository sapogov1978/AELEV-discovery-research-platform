import { canToggleProcessing, processingGuidance, processingLabel, type Overview } from "./preview";

export function QueueProcessingControl({ overview, busy, ru, onToggle }: {
  overview: Overview | undefined; busy: boolean; ru: boolean; onToggle: () => void;
}) {
  const worker = overview?.processes.processes.find(item => item.role === "worker");
  const requested = worker?.desired_state === "RUNNING";
  const blocker = overview?.activation_blocker ?? null;
  const guidance = processingGuidance(overview, ru);
  const phase = !overview ? "unknown" : worker?.effective_state === "DRAINING" ? "stopping"
    : overview.processing_enabled ? "on" : blocker ? "unavailable" : requested ? "starting" : "off";
  const commandText = busy ? (ru ? "Применяем…" : "Applying…")
    : requested ? (ru ? "Выключить" : "Disable") : (ru ? "Включить" : "Enable");
  const commandLabel = busy ? commandText
    : requested ? (ru ? "Выключить обработку" : "Disable processing") : (ru ? "Включить обработку" : "Enable processing");
  return <div className="processing-control">
    <span className={"processing-state processing-" + phase} role="status">
      <span className="processing-state-indicator" aria-hidden="true" />{processingLabel(overview, ru)}
    </span>
    <button type="button" className="processing-toggle" title={guidance ?? commandLabel} aria-label={commandLabel}
      disabled={busy || !canToggleProcessing(overview)}
      onClick={onToggle}>{commandText}</button>
    {guidance && <small className="processing-help">{guidance}</small>}
  </div>;
}
