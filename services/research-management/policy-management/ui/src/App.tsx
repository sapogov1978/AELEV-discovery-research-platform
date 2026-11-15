import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react";
import type Keycloak from "keycloak-js";
import { PlatformPage } from "@aelev/operator-ui-kit/PlatformPage";

import {
  getPlatformLanguage,
  REFRESH_POLL_SECONDS,
  reportRefresh,
  subscribePlatformLanguage,
  type PlatformLanguage,
} from "./platformBridge";

type Definition = {
  title: string;
  description: string;
  source_language: string;
  positive_terms: string[];
  negative_terms: string[];
  target_actions?: string[];
};
type Policy = { policy_id: string; version: number; state: "DRAFT" | "ACTIVE" | "RETIRED" | "SUPERSEDED" | "WITHDRAWN"; policy_ref: string; definition: Definition; created_at: string; activated_at?: string };
type Localization = { version: number; policy_ref: string; target_language: string; state: string; translated_lines?: string[] | null; total_lines: number; completed_lines: number; localization_ref?: string; error_code?: string; updated_at: string; current_attempt: number; uses_english_fallback: boolean; fallback_language: string };
type TopicEditor = { title: string; description: string; positive: string; negative: string; targetActions: string };
type PolicyView = { title: string; description: string; positive: string[]; negative: string[]; targetActions: string[]; localized: boolean };
type LocalizedMessage = { ru: string; en: string };
type Modal = { kind: "localization"; item: Localization } | { kind: "policies" } | { kind: "localizations" } | { kind: "about" } | null;

const emptyEditor: TopicEditor = { title: "", description: "", positive: "", negative: "", targetActions: "" };

export const uiCopy = {
  ru: {
    service: "Управление политикой",
    serviceDescription: "Единый владелец версий и построчных локализаций. Каноническая политика хранится на английском языке.",
    refresh: "Обновить",
    currentPolicy: "Текущая политика",
    englishOriginal: "Оригинал на английском языке.",
    createVersion: "Создать новую версию",
    noActiveTitle: "Действующая политика отсутствует",
    noActiveDescription: "Исходная политика ещё не перенесена или не активирована.",
    newVersion: "Новая версия",
    topicEditor: "Редактор темы",
    editorHint: "Заполняется на английском. Другие языки создаются как локализации.",
    topicTitle: "Название темы",
    topicDescription: "Краткое описание темы",
    positiveTerms: "Положительные слова и фразы",
    negativeTerms: "Отрицательные слова и фразы",
    targetActions: "Целевые действия",
    targetActionsHint: "Каждая строка — самостоятельное действие, для которого Connector Builder будет искать подходящий API по смыслу.",
    onePerLine: "По одному в строке",
    saveDraft: "Сохранить черновик",
    saveAndActivate: "Сохранить и активировать",
    revisions: "Редакции",
    history: "История и переключение",
    revisionAt: "Редакция от",
    activate: "Сделать текущей",
    localization: "Локализация",
    priorityTranslation: "Приоритетный перевод с английского",
    localizationLanguage: "Язык локализации",
    requestLocalization: "Запросить локализацию",
    linesReady: "строк готовы.",
    unsupported: "Перевод на этот язык пока недоступен. Используется английская политика; незавершённая локализация сохранена и будет проверяться повторно по расписанию.",
    translationFailed: "Перевод не завершён. Его можно запросить заново.",
    viewLocalization: "Посмотреть локализацию",
    retryTranslation: "Запросить перевод заново",
    policyDetails: "Технические сведения о редакциях",
    localizationDetails: "Технические сведения о локализациях",
    about: "О техническом контуре и API",
    close: "Закрыть",
    noDescription: "Без краткого описания",
    notSet: "Не заданы.",
    policyModal: "Политика",
    savedTranslation: "Показан сохранённый перевод на",
    pendingTranslation: "Перевод ещё не готов. Показан действующий английский вариант.",
    version: "Версия",
    state: "Состояние",
    snapshotRef: "Ссылка снимка",
    sourceLanguage: "Язык источника",
    translatedLines: "Переводимых строк",
    attempt: "Попытка",
    localizationRef: "Ссылка локализации",
    policyRef: "Ссылка политики",
    notCreated: "ещё не создана",
    aboutText: "Версии, digest и ссылки снимков не являются полями предметного редактора. PMS не ищет совпадения и не хранит пороги классификации. Способ выполнения перевода определяет переводчик.",
    swagger: "Swagger PMS",
  },
  en: {
    service: "Policy management",
    serviceDescription: "The single owner of policy versions and line-by-line localizations. The canonical policy is stored in English.",
    refresh: "Refresh",
    currentPolicy: "Current policy",
    englishOriginal: "Original in English.",
    createVersion: "Create a new version",
    noActiveTitle: "No active policy",
    noActiveDescription: "The source policy has not been migrated or activated yet.",
    newVersion: "New version",
    topicEditor: "Topic editor",
    editorHint: "Enter the policy in English. Other languages are created as localizations.",
    topicTitle: "Topic title",
    topicDescription: "Brief topic description",
    positiveTerms: "Positive words and phrases",
    negativeTerms: "Negative words and phrases",
    targetActions: "Target actions",
    targetActionsHint: "Each line is an independent action whose suitable API will be identified semantically by Connector Builder.",
    onePerLine: "One per line",
    saveDraft: "Save draft",
    saveAndActivate: "Save and activate",
    revisions: "Versions",
    history: "History and activation",
    revisionAt: "Version from",
    activate: "Make current",
    localization: "Localization",
    priorityTranslation: "Priority translation from English",
    localizationLanguage: "Localization language",
    requestLocalization: "Request localization",
    linesReady: "lines ready.",
    unsupported: "Translation into this language is not available yet. The English policy remains in use; the incomplete localization is retained and will be checked again on schedule.",
    translationFailed: "Translation did not finish. You can request it again.",
    viewLocalization: "View localization",
    retryTranslation: "Request translation again",
    policyDetails: "Technical version details",
    localizationDetails: "Technical localization details",
    about: "Technical design and API",
    close: "Close",
    noDescription: "No brief description",
    notSet: "Not set.",
    policyModal: "Policy",
    savedTranslation: "Showing the saved translation in",
    pendingTranslation: "The translation is not ready yet. The active English version is shown.",
    version: "Version",
    state: "State",
    snapshotRef: "Snapshot reference",
    sourceLanguage: "Source language",
    translatedLines: "Translatable lines",
    attempt: "Attempt",
    localizationRef: "Localization reference",
    policyRef: "Policy reference",
    notCreated: "not created yet",
    aboutText: "Versions, digests and snapshot references are not domain editor fields. PMS does not perform matching or store classification thresholds. The translation service chooses how to perform the translation.",
    swagger: "PMS Swagger",
  },
} as const;

function terms(value: string): string[] {
  return value.split(/\n/).map(item => item.trim()).filter(Boolean);
}

export function localizedPolicyView(policy: Policy, localization: Localization): PolicyView {
  const translated = localization.state === "READY" && Array.isArray(localization.translated_lines);
  const targetActions = policy.definition.target_actions ?? [];
  const lines = translated ? localization.translated_lines! : [policy.definition.title, policy.definition.description, ...policy.definition.positive_terms, ...policy.definition.negative_terms, ...targetActions];
  const expected = 2 + policy.definition.positive_terms.length + policy.definition.negative_terms.length + targetActions.length;
  if (lines.length !== expected) throw new Error("A ready localization contains an incomplete line set.");
  const positiveEnd = 2 + policy.definition.positive_terms.length;
  const negativeEnd = positiveEnd + policy.definition.negative_terms.length;
  return {
    title: lines[0],
    description: lines[1],
    positive: lines.slice(2, positiveEnd),
    negative: lines.slice(positiveEnd, negativeEnd),
    targetActions: lines.slice(negativeEnd),
    localized: translated,
  };
}

function policyState(state: Policy["state"], language: PlatformLanguage): string {
  const states = language === "ru"
    ? { ACTIVE: "Текущая", DRAFT: "Черновик", RETIRED: "Архивная", SUPERSEDED: "Заменена", WITHDRAWN: "Отозвана" }
    : { ACTIVE: "Current", DRAFT: "Draft", RETIRED: "Archived", SUPERSEDED: "Superseded", WITHDRAWN: "Withdrawn" };
  return states[state];
}

function localizationState(state: string, language: PlatformLanguage): string {
  const states: Record<string, string> = language === "ru"
    ? { READY: "Готова", PENDING: "В очереди", RUNNING: "Переводится", FAILED: "Не завершена" }
    : { READY: "Ready", PENDING: "Queued", RUNNING: "Translating", FAILED: "Incomplete" };
  return states[state] ?? (language === "ru" ? "Состояние неизвестно" : "Unknown state");
}

export function editorFromPolicy(policy: Policy): TopicEditor {
  return {
    title: policy.definition.title,
    description: policy.definition.description,
    positive: policy.definition.positive_terms.join("\n"),
    negative: policy.definition.negative_terms.join("\n"),
    targetActions: (policy.definition.target_actions ?? []).join("\n"),
  };
}

function message(ru: string, en: string): LocalizedMessage {
  return { ru, en };
}

function readableError(error: unknown): LocalizedMessage {
  const value = String(error);
  if (value.includes("policy.operator role required")) return message("У пользователя нет роли оператора PMS. Права уже были повторно запрошены у сервера идентификации; если сообщение осталось, обратитесь к администратору доступа.", "The user does not have the PMS operator role. Access was requested from the identity server again; contact the access administrator if this message remains.");
  if (value.includes("policy.admin role required")) return message("Для создания и активации версии требуется роль администратора политики.", "Creating and activating a version requires the policy administrator role.");
  return message(value, value);
}

function languageName(language: string, uiLanguage: PlatformLanguage): string {
  try { return new Intl.DisplayNames([uiLanguage], { type: "language" }).of(language) ?? language; }
  catch { return language; }
}

function TermGroups({ positive, negative, language }: { positive: string[]; negative: string[]; language: PlatformLanguage }) {
  const t = uiCopy[language];
  return <div className="term-groups"><section><h3>{t.positiveTerms} <span>{positive.length}</span></h3>{positive.length ? <ul className="term-list">{positive.map((value, index) => <li key={`${index}:${value}`}>{value}</li>)}</ul> : <p className="hint">{t.notSet}</p>}</section><section><h3>{t.negativeTerms} <span>{negative.length}</span></h3>{negative.length ? <ul className="term-list negative">{negative.map((value, index) => <li key={`${index}:${value}`}>{value}</li>)}</ul> : <p className="hint">{t.notSet}</p>}</section></div>;
}

function TargetActions({ actions, language }: { actions: string[]; language: PlatformLanguage }) {
  const t = uiCopy[language];
  return <section className="target-actions"><h3>{t.targetActions} <span>{actions.length}</span></h3><p className="hint">{t.targetActionsHint}</p>{actions.length ? <ol className="action-list">{actions.map((value, index) => <li key={`${index}:${value}`}>{value}</li>)}</ol> : <p className="hint">{t.notSet}</p>}</section>;
}

export function App({ keycloak }: { keycloak: Keycloak }) {
  const uiLanguage = useSyncExternalStore(subscribePlatformLanguage, getPlatformLanguage);
  const t = uiCopy[uiLanguage];
  const [policies, setPolicies] = useState<Policy[]>([]);
  const [localizations, setLocalizations] = useState<Localization[]>([]);
  const [editor, setEditor] = useState<TopicEditor>(emptyEditor);
  const [targetLanguage, setTargetLanguage] = useState("ru");
  const [busy, setBusy] = useState(false);
  const [statusMessage, setStatusMessage] = useState<LocalizedMessage>();
  const [modal, setModal] = useState<Modal>(null);

  useEffect(() => {
    document.title = uiLanguage === "ru" ? "DRP — управление политикой" : "DRP — Policy management";
  }, [uiLanguage]);

  const request = useCallback(async <T,>(path: string, init?: RequestInit): Promise<T> => {
    await keycloak.updateToken(30);
    const send = () => fetch("/api" + path, {
      ...init,
      headers: { Authorization: "Bearer " + keycloak.token, "Content-Type": "application/json", ...(init?.headers ?? {}) },
      signal: AbortSignal.timeout(15000),
    });
    let response = await send();
    if (response.status === 401 || response.status === 403) {
      await keycloak.updateToken(-1);
      response = await send();
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}: ${await response.text()}`);
    return response.json() as Promise<T>;
  }, [keycloak]);

  const refresh = useCallback(async () => {
    reportRefresh("LOADING");
    try {
      const [versions, localized] = await Promise.all([
        request<{ items: Policy[] }>("/policies"),
        request<{ items: Localization[] }>("/localizations"),
      ]);
      setPolicies(versions.items);
      setLocalizations(localized.items);
      reportRefresh("READY", new Date().toISOString());
    } catch (error) {
      reportRefresh("ERROR");
      throw error;
    }
  }, [request]);

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try { await refresh(); }
      catch (error) { if (!stopped) setStatusMessage(readableError(error)); }
      finally { if (!stopped) timer = setTimeout(() => void poll(), REFRESH_POLL_SECONDS * 1000); }
    };
    void poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [refresh]);

  const active = useMemo(() => policies.find(item => item.state === "ACTIVE"), [policies]);
  const activeTerms = useMemo(() => active ? { positive: active.definition.positive_terms, negative: active.definition.negative_terms } : { positive: [], negative: [] }, [active]);

  async function act(operation: () => Promise<unknown>, success: LocalizedMessage) {
    setBusy(true); setStatusMessage(undefined);
    try { await operation(); await refresh(); setStatusMessage(success); }
    catch (error) { reportRefresh("ERROR"); setStatusMessage(readableError(error)); }
    finally { setBusy(false); }
  }

  async function save(activateAfterSave: boolean) {
    if (!active) { setStatusMessage(message("Сначала должна быть восстановлена и активирована исходная политика.", "The source policy must be restored and activated first.")); return; }
    const definition: Definition = { title: editor.title.trim(), description: editor.description.trim(), source_language: "en", positive_terms: terms(editor.positive), negative_terms: terms(editor.negative), target_actions: terms(editor.targetActions) };
    setBusy(true); setStatusMessage(undefined);
    let created: Policy | undefined;
    let activated = false;
    try {
      created = await request<Policy>("/policies", { method: "POST", body: JSON.stringify({ definition }) });
      if (activateAfterSave) {
        await request(`/policies/${created.version}/activate`, { method: "POST" });
        activated = true;
      }
      await refresh();
      setStatusMessage(activateAfterSave
        ? message("Новая редакция сохранена и активирована.", "The new version was saved and activated.")
        : message("Черновик сохранён.", "Draft saved."));
    } catch (error) {
      reportRefresh("ERROR");
      if (created && activateAfterSave && !activated) {
        try { await refresh(); } catch { reportRefresh("ERROR"); }
        const reason = readableError(error);
        setStatusMessage(message(
          `Черновик редакции ${created.version} сохранён, но активация не выполнена. ${reason.ru}`,
          `Draft version ${created.version} was saved, but activation did not complete. ${reason.en}`,
        ));
      } else {
        setStatusMessage(readableError(error));
      }
    } finally {
      setBusy(false);
    }
  }

  async function localize() {
    await act(() => request("/localizations", { method: "POST", body: JSON.stringify({ target_language: targetLanguage }) }), message("Локализация поставлена в приоритетную очередь.", "Localization was placed in the priority queue."));
  }

  async function retry(item: Localization) {
    await act(() => request(`/localizations/${encodeURIComponent(item.target_language)}/retry`, { method: "POST" }), message(`Новый перевод на ${item.target_language} поставлен в приоритетную очередь.`, `A new ${item.target_language} translation was placed in the priority queue.`));
  }

  function showLocalization(item: Localization) {
    if (!policies.some(candidate => candidate.policy_ref === item.policy_ref)) {
      setStatusMessage(message("Снимок политики для выбранной локализации не найден.", "The policy snapshot for the selected localization was not found."));
      return;
    }
    setModal({ kind: "localization", item });
  }

  function modalContent() {
    if (!modal) return null;
    if (modal.kind === "localization") {
      const policy = policies.find(candidate => candidate.policy_ref === modal.item.policy_ref);
      if (!policy) return null;
      try {
        const view = localizedPolicyView(policy, modal.item);
        const localizedLanguage = languageName(modal.item.target_language, uiLanguage);
        return { title: `${t.policyModal} — ${localizedLanguage}`, body: <div className="localized-policy"><p className={view.localized ? "localized-state" : "notice"}>{view.localized ? `${t.savedTranslation} ${localizedLanguage}.` : t.pendingTranslation}</p><h3>{view.title}</h3><p>{view.description || t.noDescription}</p><TermGroups positive={view.positive} negative={view.negative} language={uiLanguage} /><TargetActions actions={view.targetActions} language={uiLanguage} /></div> };
      } catch (error) {
        return { title: t.policyModal, body: <p className="error">{readableError(error)[uiLanguage]}</p> };
      }
    }
    if (modal.kind === "policies") return { title: t.policyDetails, body: <div className="technical-list">{policies.map(policy => <section key={policy.policy_id}><h3>{t.version} {policy.version}</h3><dl><dt>{t.state}</dt><dd>{policy.state}</dd><dt>{t.snapshotRef}</dt><dd className="mono">{policy.policy_ref}</dd><dt>{t.sourceLanguage}</dt><dd>English (en)</dd><dt>{t.translatedLines}</dt><dd>{2 + policy.definition.positive_terms.length + policy.definition.negative_terms.length + (policy.definition.target_actions?.length ?? 0)}</dd></dl></section>)}</div> };
    if (modal.kind === "localizations") return { title: t.localizationDetails, body: <div className="technical-list">{localizations.map(item => <section key={`${item.policy_ref}-${item.target_language}`}><h3>{item.target_language}</h3><dl><dt>{t.state}</dt><dd>{item.state}</dd><dt>{t.attempt}</dt><dd>{item.current_attempt}</dd><dt>{t.localizationRef}</dt><dd className="mono">{item.localization_ref ?? t.notCreated}</dd><dt>{t.policyRef}</dt><dd className="mono">{item.policy_ref}</dd></dl></section>)}</div> };
    return { title: t.about, body: <><p>{t.aboutText}</p><p><a href={import.meta.env.VITE_SWAGGER_URL} target="_blank" rel="noreferrer">{t.swagger}</a></p></> };
  }

  const openModal = modalContent();
  const editorInvalid = busy || !active || !editor.title.trim() || !editor.description.trim() || terms(editor.positive).length === 0 || terms(editor.negative).length === 0 || terms(editor.targetActions).length === 0;
  return <PlatformPage
    className="policy-management-ui"
    introClassName="hero"
    title={t.service}
    description={t.serviceDescription}
    introActions={<button className="quiet" onClick={() => void refresh()} disabled={busy}>{t.refresh}</button>}
    afterContent={openModal ? <div className="modal-backdrop" role="presentation" onMouseDown={() => setModal(null)}><section className="modal" role="dialog" aria-modal="true" aria-label={openModal.title} onMouseDown={event => event.stopPropagation()}><div><h2>{openModal.title}</h2><button className="quiet" onClick={() => setModal(null)}>{t.close}</button></div>{openModal.body}</section></div> : undefined}
  >
    {statusMessage && <p className="message" role="status">{statusMessage[uiLanguage]}</p>}
    <section className="grid">
      <article className="panel active"><span className="kicker">{t.currentPolicy}</span>{active ? <><h2>{editorFromPolicy(active).title}</h2><p>{editorFromPolicy(active).description || t.noDescription}</p><p>{t.englishOriginal}</p><TermGroups positive={activeTerms.positive} negative={activeTerms.negative} language={uiLanguage} /><TargetActions actions={active.definition.target_actions ?? []} language={uiLanguage} /><button className="quiet" disabled={busy} onClick={() => setEditor(editorFromPolicy(active))}>{t.createVersion}</button></> : <><h2>{t.noActiveTitle}</h2><p>{t.noActiveDescription}</p></>}</article>
      <article className="panel"><span className="kicker">{t.newVersion}</span><h2>{t.topicEditor}</h2><p className="hint">{t.editorHint}</p><label>{t.topicTitle}<input value={editor.title} onChange={event => setEditor({ ...editor, title: event.target.value })} /></label><label>{t.topicDescription}<textarea value={editor.description} onChange={event => setEditor({ ...editor, description: event.target.value })} /></label><label>{t.positiveTerms}<textarea placeholder={t.onePerLine} value={editor.positive} onChange={event => setEditor({ ...editor, positive: event.target.value })} /></label><label>{t.negativeTerms}<textarea placeholder={t.onePerLine} value={editor.negative} onChange={event => setEditor({ ...editor, negative: event.target.value })} /></label><label>{t.targetActions}<span className="hint">{t.targetActionsHint}</span><textarea placeholder={t.onePerLine} value={editor.targetActions} onChange={event => setEditor({ ...editor, targetActions: event.target.value })} /></label><div className="editor-actions"><button className="quiet" disabled={editorInvalid} onClick={() => void save(false)}>{t.saveDraft}</button><button disabled={editorInvalid} onClick={() => void save(true)}>{t.saveAndActivate}</button></div></article>
    </section>
    <section className="panel"><span className="kicker">{t.revisions}</span><h2>{t.history}</h2><div className="cards">{policies.map(policy => <article className="card" key={policy.policy_id}><div><strong>{t.revisionAt} {new Date(policy.created_at).toLocaleDateString(uiLanguage === "ru" ? "ru-RU" : "en-GB")}</strong><span className={`state ${policy.state.toLowerCase()}`}>{policyState(policy.state, uiLanguage)}</span></div><h3>{editorFromPolicy(policy).title}</h3><p>{editorFromPolicy(policy).description || t.noDescription}</p>{(policy.state === "DRAFT" || policy.state === "RETIRED") && <button disabled={busy} onClick={() => void act(() => request(`/policies/${policy.version}/activate`, { method: "POST" }), message("Выбранная редакция активирована.", "The selected version is now active."))}>{t.activate}</button>}</article>)}</div></section>
    <section className="panel"><span className="kicker">{t.localization}</span><h2>{t.priorityTranslation}</h2><div className="inline localization-request"><label>{t.localizationLanguage}<input value={targetLanguage} onChange={event => setTargetLanguage(event.target.value.toLowerCase())} /></label><button disabled={busy || !active || targetLanguage === "en"} onClick={() => void localize()}>{t.requestLocalization}</button></div><div className="cards">{localizations.map(item => <article className="card localization-card" key={`${item.policy_ref}-${item.target_language}`}><div><strong>{item.target_language}</strong><span className={`state ${item.state.toLowerCase()}`}>{localizationState(item.state, uiLanguage)}</span></div><p>{uiLanguage === "ru" ? `${item.completed_lines} из ${item.total_lines} ${t.linesReady}` : `${item.completed_lines} of ${item.total_lines} ${t.linesReady}`}</p>{item.uses_english_fallback && <p className="notice">{t.unsupported}</p>}{item.error_code && !item.uses_english_fallback && <p className="error">{t.translationFailed}</p>}<div className="localization-actions"><button className="localization-view" disabled={busy} onClick={() => showLocalization(item)}>{t.viewLocalization}</button><button className="localization-retry" disabled={busy || item.target_language === "en"} onClick={() => void retry(item)}>{t.retryTranslation}</button></div></article>)}</div></section>
    <footer className="technical-links">
      <button className="technical-link" disabled={!policies.length} onClick={() => setModal({ kind: "policies" })}>{t.policyDetails}</button>
      <button className="technical-link" disabled={!localizations.length} onClick={() => setModal({ kind: "localizations" })}>{t.localizationDetails}</button>
      <button className="technical-link" onClick={() => setModal({ kind: "about" })}>{t.about}</button>
    </footer>
  </PlatformPage>;
}
