import { Input } from "@erp/ui";
import { useId } from "react";
import type { InputHTMLAttributes } from "react";

export function Field({ label, hint, ...props }: { label: string; hint?: string } & InputHTMLAttributes<HTMLInputElement>) {
  const id = useId();
  return (
    <div className="mb-3">
      <label htmlFor={id} className="mb-1 block font-medium">{label}</label>
      <Input id={id} aria-describedby={hint ? `${id}-hint` : undefined} {...props} />
      {hint ? <p id={`${id}-hint`} className="mt-1 text-sm text-muted">{hint}</p> : null}
    </div>
  );
}

/** Pesan error yang diumumkan pembaca layar (region selalu ada di DOM). */
export function FormError({ message }: { message: string | null }) {
  return (
    <div role="alert" className={message ? "mb-3 rounded-md bg-danger-bg p-2 text-danger" : undefined}>
      {message}
    </div>
  );
}
