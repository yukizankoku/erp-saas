import { cx } from "@erp/ui";
import { useEffect, useRef, useState } from "react";

interface Props {
  name: string;
  /** `photo_updated_at`; kosong = belum ada foto. Berganti = foto dimuat ulang. */
  version: string | null | undefined;
  load: () => Promise<Blob>;
  className?: string;
}

const initials = (name: string) => {
  const words = name.trim().split(/\s+/);
  return [words[0], words.length > 1 ? words.at(-1) : ""].map((w) => [...(w ?? "")][0] ?? "").join("").toUpperCase();
};

/**
 * Foto profil, atau inisial bila belum ada/gagal dimuat. Hiasan saja: nama selalu tampil di dekatnya.
 * Diambil dengan token API, lalu digambar di `<canvas>` agar tak ada URL `blob:` yang harus dilepas.
 */
export function UserPhoto({ name, version, load, className }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const loader = useRef(load);
  const [shown, setShown] = useState<string | null>(null);

  useEffect(() => {
    loader.current = load;
  });

  useEffect(() => {
    if (!version) return;
    let stale = false;
    void (async () => {
      try {
        const bitmap = await createImageBitmap(await loader.current());
        const target = canvas.current;
        if (!stale && target) {
          target.width = bitmap.width;
          target.height = bitmap.height;
          target.getContext("2d")?.drawImage(bitmap, 0, 0);
          setShown(version);
        }
        bitmap.close();
      } catch {
        /* inisial tetap tampil */
      }
    })();
    return () => {
      stale = true;
    };
  }, [version]);

  const ready = Boolean(version) && shown === version;
  return (
    <span aria-hidden="true" className={cx("grid shrink-0 select-none place-items-center overflow-hidden rounded-full bg-surface-2 font-semibold", className)}>
      <canvas ref={canvas} hidden={!ready} className="size-full object-cover" />
      {ready ? null : initials(name)}
    </span>
  );
}
