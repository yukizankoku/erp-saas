import { Button, Dialog, DialogContent, Select, Table, Td, Th } from "@erp/ui";
import { formatNumber } from "@erp/i18n";
import { useRef, useState } from "react";

import { useErrorMessage } from "../auth/errors";
import { useI18n } from "../i18n-context";
import type { ExportFile, ImportOptions, ImportReport, ImportSource } from "./datasource";
import { download } from "./download";

export const MAX_IMPORT_BYTES = 4 * 1024 * 1024;
const ISSUES_SHOWN = 50;

interface Props {
  source: ImportSource;
  /** Nama daftar, mis. "Cabang". */
  title: string;
  onClose: () => void;
  onImported: () => void;
}

type Mode = ImportOptions["mode"];

/** Kolom berkas → field menurut laporan terakhir. */
const mapOf = (r: ImportReport) => new Map(r.columns.flatMap((c) => (c.index === null ? [] : [[c.index, c.key] as const])).sort((a, b) => a[0] - b[0]));
const sameMap = (a: Map<number, string>, b: Map<number, string>) => a.size === b.size && [...a].every(([i, k]) => b.get(i) === k);
/** Boleh dijalankan: hasil pemeriksaan tidak terhenti dan ada baris yang bisa disimpan. */
const importable = (r: ImportReport, mode: Mode) => r.stopped === null && r.created + r.updated > 0 && (mode === "skip_errors" || r.failed === 0);

/** Impor xlsx/csv (CORE-IMX-04): pilih berkas → cocokkan kolom → periksa → simpan. */
export default function ImportDialog({ source, title, onClose, onImported }: Props) {
  const { t, locale } = useI18n();
  const message = useErrorMessage();
  const [file, setFile] = useState<File | null>(null);
  const [mode, setMode] = useState<Mode>("all_or_nothing");
  const [report, setReport] = useState<ImportReport | null>(null);
  const [map, setMap] = useState<Map<number, string>>(new Map());
  const [busy, setBusy] = useState<"check" | "import" | "file" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const n = (value: number) => formatNumber(value, locale);

  const attempt = async (kind: "check" | "import" | "file", work: () => Promise<void>) => {
    setBusy(kind);
    setError(null);
    try {
      await work();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(null);
    }
  };
  const check = (target: File, options: ImportOptions) =>
    attempt("check", async () => {
      const result = await source.run(target, options, true);
      setReport(result);
      setMap(mapOf(result));
    });
  const save = (get: () => Promise<ExportFile>) => attempt("file", async () => download(await get()));

  const choose = (next: File | undefined) => {
    // Berkas yang diubah lalu dipilih lagi tetap memicu `change`.
    if (input.current) input.current.value = "";
    if (!next) return;
    setReport(null);
    setFile(null);
    if (next.size > MAX_IMPORT_BYTES) return setError(t("records.import.too_big"));
    setFile(next);
    void check(next, { mode });
  };
  const assign = (index: number, key: string) => {
    const next = new Map([...map].filter(([i, k]) => i !== index && k !== key));
    if (key) next.set(index, key);
    setMap(new Map([...next].sort((a, b) => a[0] - b[0])));
  };
  const run = () =>
    attempt("import", async () => {
      const result = await source.run(file!, { mode, map }, false);
      setReport(result);
      if (result.applied) onImported();
    });

  const done = report?.applied === true;
  const changed = report !== null && !sameMap(map, mapOf(report));
  const used = new Set(map.values());
  const unmapped = report?.columns.filter((c) => c.required && !used.has(c.key)).map((c) => c.label) ?? [];
  const label = (key: string | null) => report?.columns.find((c) => c.key === key)?.label ?? "—";

  return (
    <Dialog open onOpenChange={(o) => (o || busy === "import" ? undefined : onClose())}>
      <DialogContent title={t("records.import.title", { name: title })} description={t("records.import.intro")} className="flex max-h-[85vh] flex-col">
        <div className="min-h-0 space-y-4 overflow-y-auto p-4">
          {!done && (
            <div className="space-y-1">
              {/* Input asli disembunyikan: teksnya mengikuti bahasa browser dan kosong setelah di-reset. */}
              <input ref={input} type="file" accept=".xlsx,.csv" hidden aria-label={t("records.import.file")} onChange={(e) => choose(e.target.files?.[0])} />
              <div className="flex flex-wrap gap-2">
                <Button variant={file ? "secondary" : "primary"} disabled={busy !== null} aria-describedby="import-hint" onClick={() => input.current?.click()}>
                  {t(file ? "records.import.choose_other" : "records.import.choose")}
                </Button>
                <Button disabled={busy !== null} onClick={() => void save(() => source.template())}>{t("records.import.template")}</Button>
              </div>
              <p id="import-hint" className="break-words text-muted">{file ? t("records.import.chosen", { name: file.name }) : t("records.import.hint")}</p>
            </div>
          )}
          {busy === "check" && <p role="status">{t("records.import.checking")}</p>}
          {busy === "import" && <p role="status">{t("records.import.saving")}</p>}
          {error && <p role="alert" className="text-danger">{error}</p>}

          {report && (
            <section role="status" className="space-y-1">
              {done ? (
                <p className="font-semibold">{t("records.import.done", { created: n(report.created), updated: n(report.updated), failed: n(report.failed) })}</p>
              ) : report.missing.length > 0 ? (
                <p className="text-danger">{t("records.import.missing", { fields: report.missing.map(label).join(", ") })}</p>
              ) : (
                <p className="font-semibold">
                  {t("records.import.summary", { total: n(report.total), created: n(report.created), updated: n(report.updated), failed: n(report.failed) })}
                </p>
              )}
              {!done && !report.dry_run && !report.stopped && <p className="text-danger">{t("records.import.refused")}</p>}
              {!done && !report.stopped && report.missing.length === 0 && report.failed > 0 && mode === "all_or_nothing" && (
                <p className="text-danger">{t("records.import.blocked")}</p>
              )}
              {report.stopped && <p className="text-danger">{t(`records.import.stopped.${report.stopped}`)}</p>}
            </section>
          )}

          {report && !done && (
            <section className="space-y-2">
              <h3 className="font-semibold">{t("records.import.mapping")}</h3>
              <Table>
                <thead>
                  <tr>
                    <Th>{t("records.import.column")}</Th>
                    <Th>{t("records.import.field")}</Th>
                  </tr>
                </thead>
                <tbody>
                  {report.header.map((name, i) => (
                    <tr key={i}>
                      <Td className="w-1/2 max-w-0">
                        <div className="truncate">{name || t("records.import.unnamed", { number: i + 1 })}</div>
                        <div className="truncate text-muted">{report.sample.flatMap((row) => row[i] ?? []).slice(0, 3).join(" · ")}</div>
                      </Td>
                      <Td>
                        <Select className="w-full" aria-label={t("records.import.map", { column: name || String(i + 1) })} disabled={busy !== null} value={map.get(i) ?? ""}
                          onChange={(e) => assign(i, e.target.value)}>
                          <option value="">{t("records.import.ignore")}</option>
                          {report.columns.map((c) => <option key={c.key} value={c.key}>{c.required ? `${c.label} *` : c.label}</option>)}
                        </Select>
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
              <p className="text-muted">{t("records.import.required_note")}</p>
              {unmapped.length > 0 && <p className="text-muted">{t("records.import.unmapped", { fields: unmapped.join(", ") })}</p>}
              <fieldset className="space-y-1">
                <legend className="font-semibold">{t("records.import.mode")}</legend>
                {(["all_or_nothing", "skip_errors"] as const).map((m) => (
                  <label key={m} className="flex items-center gap-2">
                    <input type="radio" name="import-mode" checked={mode === m} disabled={busy !== null} onChange={() => setMode(m)} />
                    {t(`records.import.mode.${m}`)}
                  </label>
                ))}
              </fieldset>
            </section>
          )}

          {report && report.issues.length > 0 && !changed && (
            <section className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="font-semibold">{t("records.import.issues")}</h3>
                <Button variant="secondary" disabled={busy !== null} onClick={() => void save(() => source.errorFile(file!, { mode, map }))}>
                  {t("records.import.error_file")}
                </Button>
              </div>
              <Table>
                <thead>
                  <tr>
                    <Th>{t("records.import.row")}</Th>
                    <Th>{t("records.import.field")}</Th>
                    <Th>{t("records.import.problem")}</Th>
                  </tr>
                </thead>
                <tbody>
                  {report.issues.slice(0, ISSUES_SHOWN).map((x, i) => (
                    <tr key={i}>
                      <Td>{x.row}</Td>
                      <Td>{label(x.column)}</Td>
                      <Td>{x.msg}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
              {(report.issues_truncated || report.issues.length > ISSUES_SHOWN) && <p className="text-muted">{t("records.import.more")}</p>}
            </section>
          )}
        </div>

        <div className="flex flex-wrap justify-end gap-2 border-t border-border p-4">
          <Button variant="secondary" disabled={busy === "import"} onClick={onClose}>{t(done ? "common.close" : "common.cancel")}</Button>
          {report && !done && (changed || report.missing.length > 0 ? (
            <Button variant="primary" disabled={busy !== null || !changed || map.size === 0} onClick={() => void check(file!, { mode, map })}>
              {t("records.import.recheck")}
            </Button>
          ) : (
            <Button variant="primary" disabled={busy !== null || !importable(report, mode)} onClick={() => void run()}>
              {t("records.import.run", { count: n(report.created + report.updated) })}
            </Button>
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}
