import { useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";

/** Disclosure sederhana: tombol + panel; Esc / klik di luar menutup dan mengembalikan fokus. */
export function Popover({
  label,
  trigger,
  children,
  panelClassName = "w-64",
}: {
  label: string;
  trigger: ReactNode;
  children: ReactNode | ((close: () => void) => ReactNode);
  panelClassName?: string;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const id = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        btn.current?.focus();
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div ref={ref} className="relative">
      <button
        ref={btn}
        type="button"
        aria-label={label}
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((o) => !o)}
        className="grid h-ctl min-w-10 place-items-center rounded-md px-2 hover:bg-surface-2"
      >
        {trigger}
      </button>
      {open && (
        <div id={id} role="group" aria-label={label} className={`absolute right-0 top-full z-30 mt-2 ${panelClassName} max-w-[calc(100vw-2rem)] rounded-lg border border-border bg-surface p-3 shadow-md`}>
          {typeof children === "function" ? children(() => setOpen(false)) : children}
        </div>
      )}
    </div>
  );
}
