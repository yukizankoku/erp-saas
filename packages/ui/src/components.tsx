import * as DialogPrimitive from "@radix-ui/react-dialog";
import * as TabsPrimitive from "@radix-ui/react-tabs";
import * as ToastPrimitive from "@radix-ui/react-toast";
import { useRef } from "react";
import type { ButtonHTMLAttributes, HTMLAttributes, InputHTMLAttributes, ReactNode, Ref, SelectHTMLAttributes, TdHTMLAttributes, ThHTMLAttributes } from "react";

import { cx } from "./cx";

/* ---------- Button ---------- */
export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
const buttonVariants: Record<ButtonVariant, string> = {
  primary: "bg-primary text-primary-fg hover:bg-primary-hover border-transparent",
  secondary: "bg-surface text-fg border-border hover:bg-surface-2",
  ghost: "bg-transparent text-fg border-transparent hover:bg-surface-2",
  danger: "bg-danger text-surface border-transparent hover:opacity-90",
};
export function Button({
  variant = "secondary",
  className,
  type = "button",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: ButtonVariant }) {
  return (
    <button
      type={type}
      className={cx(
        "inline-flex h-ctl items-center justify-center gap-2 rounded-md border px-3 font-medium disabled:cursor-not-allowed disabled:opacity-50",
        buttonVariants[variant],
        className,
      )}
      {...props}
    />
  );
}

/* ---------- Input & Select (native, ringan & aksesibel) ---------- */
const fieldCls =
  "h-ctl w-full rounded-md border border-border bg-surface px-3 text-fg placeholder:text-muted disabled:opacity-50 aria-[invalid=true]:border-danger";
export function Input({ className, ...props }: InputHTMLAttributes<HTMLInputElement> & { ref?: Ref<HTMLInputElement> }) {
  return <input className={cx(fieldCls, className)} {...props} />;
}
export function Select({ className, ...props }: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select className={cx(fieldCls, "pr-8", className)} {...props} />;
}

/* ---------- Badge status ---------- */
export type BadgeTone = "neutral" | "info" | "success" | "warning" | "danger";
const badgeTones: Record<BadgeTone, string> = {
  neutral: "bg-neutral-bg text-fg",
  info: "bg-info-bg text-info",
  success: "bg-success-bg text-success",
  warning: "bg-warning-bg text-warning",
  danger: "bg-danger-bg text-danger",
};
export function Badge({
  tone = "neutral",
  className,
  ...props
}: HTMLAttributes<HTMLSpanElement> & { tone?: BadgeTone }) {
  return (
    <span
      className={cx("inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium", badgeTones[tone], className)}
      {...props}
    />
  );
}

/* ---------- Dialog (Radix: fokus terjebak, Esc menutup, aria-modal) ---------- */
export const Dialog = DialogPrimitive.Root;
export const DialogTrigger = DialogPrimitive.Trigger;
export const DialogClose = DialogPrimitive.Close;
export function DialogContent({
  title,
  description,
  hideTitle,
  className,
  children,
  onOpenAutoFocus,
  onCloseAutoFocus,
  ...props
}: {
  title: string;
  description?: string;
  hideTitle?: boolean;
  className?: string;
  children?: ReactNode;
} & Omit<DialogPrimitive.DialogContentProps, "title">) {
  // Radix hanya mengembalikan fokus ke `DialogTrigger`; dialog yang dibuka lewat state tidak punya.
  const opener = useRef<Element | null>(null);
  return (
    <DialogPrimitive.Portal>
      {/* Bukan DialogPrimitive.Overlay: ia mengunci gulir dengan menyisipkan <style>, yang diblokir
          CSP (`style-src 'self'`, vercel.json). Kuncinya ada di tokens.css; Radix tetap menutup
          dialog saat area di luar isinya diklik. */}
      <div aria-hidden="true" data-dialog-overlay="" className="pointer-events-auto fixed inset-0 z-50 bg-black/50" />
      <DialogPrimitive.Content
        className={cx(
          "fixed left-1/2 top-[10vh] z-50 w-[calc(100vw-2rem)] max-w-lg -translate-x-1/2 rounded-lg border border-border bg-surface text-fg shadow-lg",
          className,
        )}
        {...props}
        onOpenAutoFocus={(e) => {
          opener.current = document.activeElement;
          onOpenAutoFocus?.(e);
        }}
        onCloseAutoFocus={(e) => {
          onCloseAutoFocus?.(e);
          const from = opener.current;
          const free = !document.activeElement || document.activeElement === document.body;
          if (!e.defaultPrevented && free && from instanceof HTMLElement && from !== document.body && from.isConnected) {
            e.preventDefault();
            from.focus();
          }
        }}
      >
        <DialogPrimitive.Title className={hideTitle ? "sr-only" : "px-4 pt-4 text-base font-semibold"}>
          {title}
        </DialogPrimitive.Title>
        {description ? (
          <DialogPrimitive.Description className={hideTitle ? "sr-only" : "px-4 text-muted"}>
            {description}
          </DialogPrimitive.Description>
        ) : (
          <DialogPrimitive.Description className="sr-only">{title}</DialogPrimitive.Description>
        )}
        {children}
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
}

/* ---------- Table ---------- */
export function Table({ className, ...props }: HTMLAttributes<HTMLTableElement>) {
  // `relative`: teks `sr-only` (absolute) di dalam tabel ikut area gulir, tidak melebarkan halaman.
  return (
    <div className="relative overflow-x-auto rounded-lg border border-border">
      <table className={cx("w-full border-collapse text-left", className)} {...props} />
    </div>
  );
}
export function Th({ className, ...props }: ThHTMLAttributes<HTMLTableCellElement>) {
  return (
    <th
      scope="col"
      className={cx("border-b border-border bg-surface-2 px-cell-x py-cell-y font-semibold whitespace-nowrap", className)}
      {...props}
    />
  );
}
export function Td({ className, ...props }: TdHTMLAttributes<HTMLTableCellElement>) {
  return <td className={cx("border-b border-border px-cell-x py-cell-y", className)} {...props} />;
}

/* ---------- Tabs ---------- */
export const Tabs = TabsPrimitive.Root;
export function TabsList({ className, ...props }: TabsPrimitive.TabsListProps) {
  return <TabsPrimitive.List className={cx("flex gap-1 overflow-x-auto border-b border-border", className)} {...props} />;
}
export function TabsTrigger({ className, ...props }: TabsPrimitive.TabsTriggerProps) {
  return (
    <TabsPrimitive.Trigger
      className={cx(
        "h-ctl whitespace-nowrap border-b-2 border-transparent px-3 text-muted hover:text-fg data-[state=active]:border-primary data-[state=active]:text-fg",
        className,
      )}
      {...props}
    />
  );
}
export function TabsContent({ className, ...props }: TabsPrimitive.TabsContentProps) {
  return <TabsPrimitive.Content className={cx("pt-4", className)} {...props} />;
}

/* ---------- Toast ---------- */
export const ToastProvider = ToastPrimitive.Provider;
export function ToastViewport({ label }: { label: string }) {
  return (
    <ToastPrimitive.Viewport
      label={label}
      className="fixed bottom-0 right-0 z-[60] m-0 flex w-full max-w-sm list-none flex-col gap-2 p-4 outline-none"
    />
  );
}
export function Toast({
  title,
  description,
  tone = "neutral",
  closeLabel,
  ...props
}: {
  title: string;
  description?: string;
  tone?: BadgeTone;
  closeLabel: string;
} & ToastPrimitive.ToastProps) {
  return (
    <ToastPrimitive.Root
      className={cx(
        "flex items-start gap-3 rounded-lg border border-border bg-surface p-3 text-fg shadow-md",
        tone === "danger" && "border-danger",
        tone === "success" && "border-success",
      )}
      {...props}
    >
      <div className="flex-1">
        <ToastPrimitive.Title className="font-semibold">{title}</ToastPrimitive.Title>
        {description && <ToastPrimitive.Description className="text-muted">{description}</ToastPrimitive.Description>}
      </div>
      <ToastPrimitive.Close className="rounded-md px-2 py-1 text-muted hover:bg-surface-2" aria-label={closeLabel}>
        <span aria-hidden="true">×</span>
      </ToastPrimitive.Close>
    </ToastPrimitive.Root>
  );
}
