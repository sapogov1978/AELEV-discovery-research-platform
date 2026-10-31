import type { Scope } from "./preview";

type Choice = [Scope, string, string];
const categories: Choice[] = [
  ["queue", "Входящие", "Incoming"], ["accepted", "Положительные решения", "Accepted"],
  ["rejected", "Отсеяно", "Rejected"], ["operator", "Решения оператора", "Operator decisions"],
];
const histories: Partial<Record<Scope, Choice[]>> = {
  operator: [
    ["operator", "Ожидают решения оператора", "Awaiting operator decisions"],
    ["uncertain", "Прежние автоматические передачи", "Historical automatic pass-on decisions"],
  ],
  rejected: [
    ["rejected", "Отсеянные сайты", "Rejected sites"],
    ["failed", "Технические ошибки обработки", "Processing failures"],
    ["cancelled", "Отменённые задания", "Cancelled jobs"],
    ["other", "Прочие завершения", "Other completed outcomes"],
  ],
};

function categoryFor(scope: Scope): Scope {
  return categories.find(([id]) => id === scope || histories[id]?.some(([value]) => value === scope))?.[0] ?? scope;
}

export function JobCategories({scope, ru, onChange}: {scope: Scope; ru: boolean; onChange: (scope: Scope) => void}) {
  return <div className="tabs" aria-label={ru ? "Категории заданий" : "Job categories"}>
    {categories.map(([id, label, english]) => <button key={id} aria-pressed={categoryFor(scope) === id}
      onClick={() => onChange(id)}>{ru ? label : english}</button>)}
  </div>;
}

export function JobHistoryFilter({scope, ru, onChange}: {scope: Scope; ru: boolean; onChange: (scope: Scope) => void}) {
  const category = categoryFor(scope);
  const options = histories[category];
  if (!options) return null;
  return <>
    <label className="history-filter"><span>{category === "operator"
      ? (ru ? "Решения и история" : "Decisions and history")
      : (ru ? "Отсев и техническая история" : "Rejections and technical history")}</span>
      <select value={scope} onChange={event => {
        const next = event.target.value as Scope;
        if (options.some(([id]) => id === next)) onChange(next);
      }}>
        {options.map(([id, label, english]) => <option key={id} value={id}>{ru ? label : english}</option>)}
      </select>
    </label>
    {scope === "uncertain" && <p className="hint">{ru
      ? "Прежние автоматические решения передать далее, не очередь ожидания и не решения человека."
      : "Historical automatic pass-on decisions, not pending work or human decisions."}</p>}
    {["failed", "cancelled", "other"].includes(scope) && <p className="hint">{ru
      ? "Отдельная техническая выборка: ошибка обработки, отмена и прочее завершение не означают тематический отсев сайта."
      : "Separate technical selection: processing failures, cancellations and other completions are not thematic site rejections."}</p>}
  </>;
}
