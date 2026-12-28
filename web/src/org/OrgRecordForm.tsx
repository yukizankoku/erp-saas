import { useEffect, useId, useRef, useState } from "react";

import { useI18n } from "../i18n-context";
import type { RecordSource } from "../records/api";
import { FormView } from "../records/FormView";
import type { FormViewProps } from "../records/FormView";
import type { FieldMeta, ModelMeta } from "../records/meta";
import { allowAll } from "./useOrgList";

interface Props {
  model: ModelMeta;
  source: RecordSource;
  companyId: string;
  /** Kunci i18n lengkap. */
  text: { create: string; edit: string; saved: string; forbidden: string };
  /** Id record yang diubah; null = tambah. */
  editing: string | null;
  /** Kembali ke mode tambah (batal, atau selesai disimpan). */
  onClose: () => void;
  /** Data berubah di server: muat ulang daftar. */
  onChanged: () => void;
  extra?: FormViewProps["extra"];
}

/** Form buat/ubah generik di bawah daftar org. Tampil sesuai `actions`; backend tetap otoritatif. */
export function OrgRecordForm({ model, source, companyId, text, editing, onClose, onChanged, extra }: Props) {
  const { t } = useI18n();
  const titleId = useId();
  const [formNo, setFormNo] = useState(0);
  const [saved, setSaved] = useState(false);
  const [opened, setOpened] = useState(editing);
  if (opened !== editing) {
    setOpened(editing);
    if (editing) setSaved(false);
  }
  // Simpan yang selesai setelah pengguna pindah baris tak boleh menutup form baris lain.
  const formKey = editing ?? `new-${formNo}`;
  const openForm = useRef(formKey);
  useEffect(() => {
    openForm.current = formKey;
  }, [formKey]);
  const reset = () => {
    onClose();
    setFormNo((n) => n + 1);
  };

  return (
    <>
      {model.actions?.[editing ? "edit" : "create"] === true && (
        <section className={`mt-6 flex flex-col gap-3 ${editing && model.panels?.includes("audit") ? "max-w-5xl" : "max-w-xl"}`} aria-labelledby={titleId}>
          <h2 id={titleId} className="text-lg font-semibold">{t(editing ? text.edit : text.create)}</h2>
          <FormView
            key={formKey}
            model={model}
            can={allowAll}
            record={{ source, companyId, id: editing ?? undefined }}
            forbiddenMessage={t(text.forbidden)}
            onSubmit={() => setSaved(false)}
            onSaved={() => {
              onChanged();
              if (openForm.current !== formKey) return;
              setSaved(true);
              reset();
            }}
            onConflict={onChanged}
            onCancel={editing ? reset : undefined}
            extra={extra}
          />
        </section>
      )}
      {/* Di luar form: pengguna tanpa izin tambah tetap melihat hasil simpannya. */}
      {saved && <p role="status" className="mt-3 text-success">{t(text.saved)}</p>}
    </>
  );
}

/** Sesuaikan field metadata untuk form halaman: label, keterangan, saran isian. */
export const withFields = (model: ModelMeta, overrides: Record<string, Partial<FieldMeta>>): ModelMeta => ({
  ...model,
  fields: model.fields.map((f) => (overrides[f.key] ? { ...f, ...overrides[f.key] } : f)),
});

/** Nama zona IANA yang dikenal browser. */
export const timeZones = (): string[] => {
  try {
    return Intl.supportedValuesOf("timeZone");
  } catch {
    return [];
  }
};
