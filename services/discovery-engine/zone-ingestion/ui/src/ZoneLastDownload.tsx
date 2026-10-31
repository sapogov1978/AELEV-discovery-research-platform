import { useId, useState } from "react";
import { EvidenceDialog } from "@aelev/operator-ui-kit/EvidenceDialog";
import type { ZoneItem } from "./ZoneIngestionPanel";

type Language = "ru" | "en";
type Revision = NonNullable<ZoneItem["current_revision"]>;

/** Acquisition time is independent of later processing and publication times. */
export function lastDownloadedRevision(zone: ZoneItem, runs: Revision[] = []): Revision | undefined {
  return [zone.latest_revision, zone.current_revision, ...runs]
    .filter((revision): revision is Revision => Boolean(revision && revision.zone_name === zone.zone_name
      && revision.provider_acquired_at && Number.isFinite(Date.parse(revision.provider_acquired_at))))
    .sort((left, right) => Date.parse(right.provider_acquired_at!) - Date.parse(left.provider_acquired_at!))[0];
}

export function ZoneLastDownload({ zone, runs, language }: { zone: ZoneItem; runs?: Revision[]; language: Language }) {
  const revision = lastDownloadedRevision(zone, runs);
  const [open, setOpen] = useState(false);
  const id = useId();
  const ru = language === "ru";
  const acquiredAt = revision?.provider_acquired_at;
  const formatted = acquiredAt ? new Date(acquiredAt).toLocaleString(ru ? "ru-RU" : "en-GB") : undefined;
  return <section className="explanation important">
    <h3>{ru ? "Последняя успешная загрузка файла" : "Last successful file download"}</h3>
    <p>{acquiredAt ? <button type="button" className="metric-link" aria-haspopup="dialog" aria-controls={id} onClick={() => setOpen(true)}>
      <time dateTime={acquiredAt}>{formatted}</time>
    </button> : (ru ? "Успешная загрузка файла ещё не зафиксирована." : "No successful file download has been recorded.")}</p>
    {revision && revision.revision_id !== zone.current_revision?.revision_id && <p>{zone.current_revision
      ? (ru ? "Новый файл ещё не опубликован. До завершения обработки используется предыдущий опубликованный файл."
        : "The new file is not published yet. The previous published file remains in use until processing completes.")
      : (ru ? "Файл загружен, но ещё не опубликован. Используемого опубликованного файла пока нет."
        : "The file has downloaded but is not published yet. No published file is in use yet.")}</p>}
    {open && <EvidenceDialog id={id} title={ru ? "Последняя загрузка — подробности" : "Last download — details"} language={language} onClose={() => setOpen(false)}>
      <p>{ru ? "Дата относится к завершению получения файла, не к его обработке или публикации." : "This is the completed acquisition time, not the processing or publication time."}</p>
      <pre>{JSON.stringify({ source: "GET /zones; GET /runs", zone_name: zone.zone_name,
        downloaded_revision: revision, current_revision: zone.current_revision ?? null,
        reason_code: zone.reason_code ?? null, next_acquisition_not_before: zone.next_acquisition_not_before ?? null }, null, 2)}</pre>
    </EvidenceDialog>}
  </section>;
}
