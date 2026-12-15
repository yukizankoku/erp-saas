import {
  Badge, Button, Dialog, DialogContent, DialogTrigger, Input, Select, Table, Tabs, TabsContent, TabsList,
  TabsTrigger, Td, Th, Toast, ToastProvider, ToastViewport,
} from "@erp/ui";
import type { BadgeTone } from "@erp/ui";
import { useState } from "react";

import { useI18n } from "../i18n-context";

const ROWS: { no: string; partner: string; status: string; tone: BadgeTone; total: number }[] = [
  { no: "SO-0001", partner: "PT Maju Jaya", status: "status.draft", tone: "neutral", total: 12500000 },
  { no: "SO-0002", partner: "CV Sentosa", status: "status.pending", tone: "warning", total: 3400000 },
  { no: "SO-0003", partner: "UD Berkah", status: "status.approved", tone: "success", total: 780000 },
  { no: "SO-0004", partner: "PT Abadi", status: "status.cancelled", tone: "danger", total: 0 },
];

/** Katalog komponen @erp/ui (pengganti Storybook). Route: /_catalog */
export default function Catalog() {
  const { t, locale } = useI18n();
  const [toast, setToast] = useState(false);
  const idr = new Intl.NumberFormat(locale === "id" ? "id-ID" : "en-US", { style: "currency", currency: "IDR", maximumFractionDigits: 0 });
  return (
    <ToastProvider>
      <h1 className="text-xl font-semibold">{t("catalog.title")}</h1>
      <div className="mt-4 space-y-8">
        <section aria-labelledby="c-btn" className="space-y-2">
          <h2 id="c-btn" className="font-semibold">{t("catalog.buttons")}</h2>
          <div className="flex flex-wrap gap-2">
            <Button variant="primary">{t("common.save")}</Button>
            <Button>{t("common.cancel")}</Button>
            <Button variant="ghost">{t("common.close")}</Button>
            <Button variant="danger">{t("status.cancelled")}</Button>
            <Button disabled>{t("common.save")}</Button>
          </div>
        </section>
        <section aria-labelledby="c-fld" className="space-y-2">
          <h2 id="c-fld" className="font-semibold">{t("catalog.fields")}</h2>
          <div className="grid max-w-xl gap-2 sm:grid-cols-2">
            <div><label htmlFor="c-in" className="mb-1 block">{t("common.search")}</label><Input id="c-in" placeholder={t("common.search")} /></div>
            <div>
              <label htmlFor="c-sel" className="mb-1 block">{t("catalog.col.status")}</label>
              <Select id="c-sel" defaultValue="status.draft">
                {ROWS.map((r) => <option key={r.status} value={r.status}>{t(r.status)}</option>)}
              </Select>
            </div>
          </div>
        </section>
        <section aria-labelledby="c-bdg" className="space-y-2">
          <h2 id="c-bdg" className="font-semibold">{t("catalog.badges")}</h2>
          <div className="flex flex-wrap gap-2">
            {ROWS.map((r) => <Badge key={r.status} tone={r.tone}>{t(r.status)}</Badge>)}
            <Badge tone="info">{t("status.done")}</Badge>
          </div>
        </section>
        <section aria-labelledby="c-tbl" className="space-y-2">
          <h2 id="c-tbl" className="font-semibold">{t("catalog.table")}</h2>
          <Table>
            <thead>
              <tr><Th>{t("catalog.col.number")}</Th><Th>{t("catalog.col.partner")}</Th><Th>{t("catalog.col.status")}</Th><Th className="text-right">{t("catalog.col.total")}</Th></tr>
            </thead>
            <tbody>
              {ROWS.map((r) => (
                <tr key={r.no}>
                  <Td>{r.no}</Td><Td>{r.partner}</Td><Td><Badge tone={r.tone}>{t(r.status)}</Badge></Td>
                  <Td className="text-right tabular-nums">{idr.format(r.total)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        </section>
        <section aria-labelledby="c-tab" className="space-y-2">
          <h2 id="c-tab" className="font-semibold">{t("catalog.tabs")}</h2>
          <Tabs defaultValue="a">
            <TabsList aria-label={t("catalog.tabs")}>
              <TabsTrigger value="a">{t("catalog.col.number")}</TabsTrigger>
              <TabsTrigger value="b">{t("catalog.col.partner")}</TabsTrigger>
            </TabsList>
            <TabsContent value="a">{ROWS[0]!.no}</TabsContent>
            <TabsContent value="b">{ROWS[0]!.partner}</TabsContent>
          </Tabs>
        </section>
        <section aria-labelledby="c-dlg" className="space-y-2">
          <h2 id="c-dlg" className="font-semibold">{t("catalog.dialog")}</h2>
          <div className="flex gap-2">
            <Dialog>
              <DialogTrigger asChild><Button>{t("catalog.dialog.open")}</Button></DialogTrigger>
              <DialogContent title={t("catalog.dialog")} description={t("catalog.dialog.body")}>
                <div className="flex justify-end p-4"><Button variant="primary" onClick={() => setToast(true)}>{t("common.save")}</Button></div>
              </DialogContent>
            </Dialog>
            <Button onClick={() => setToast(true)}>{t("catalog.toast.show")}</Button>
          </div>
        </section>
      </div>
      <Toast open={toast} onOpenChange={setToast} title={t("catalog.toast.title")} description={t("catalog.toast.body")} tone="success" closeLabel={t("common.close")} />
      <ToastViewport label={t("shell.notifications")} />
    </ToastProvider>
  );
}
