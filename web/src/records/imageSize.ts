/**
 * Batas piksel pratinjau. Peramban men-decode seluruh gambar ke memori, jadi berkas 100 KB berisi puluhan ribu piksel
 * per sisi bisa membuat tab macet. JPEG boleh lebih besar: foto ponsel mencapai 200 MP dan decoder JPEG bisa mengecilkan
 * selagi membaca.
 */
const MAX_PIXELS: Record<string, number> = {
  "image/jpeg": 200_000_000,
  "image/png": 50_000_000,
  "image/gif": 50_000_000,
  "image/webp": 50_000_000,
};

type Size = readonly [width: number, height: number];

const ascii = (d: DataView, at: number, length: number) =>
  String.fromCharCode(...Array.from({ length }, (_, i) => d.getUint8(at + i)));

const u24 = (d: DataView, at: number) => d.getUint16(at, true) | (d.getUint8(at + 2) << 16);

function png(d: DataView): Size | null {
  return ascii(d, 12, 4) === "IHDR" ? [d.getUint32(16), d.getUint32(20)] : null;
}

/** Seperti libjpeg: byte asing sebelum penanda dilewati; yang dipakai SOF pertama sebelum data scan. */
function jpeg(d: DataView): Size | null {
  let at = 2;
  for (;;) {
    while (d.getUint8(at) !== 0xff) at++;
    while (d.getUint8(at) === 0xff) at++;
    const marker = d.getUint8(at++);
    if (marker === 0xd9 || marker === 0xda) return null; // akhir gambar atau data scan tanpa SOF
    if (marker <= 0x01 || (marker >= 0xd0 && marker <= 0xd8)) continue; // tanpa isi
    // SOF0-SOF15, selain DHT (C4), JPG (C8), dan DAC (CC)
    if (marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker)) {
      return [d.getUint16(at + 5), d.getUint16(at + 3)];
    }
    at += d.getUint16(at);
  }
}

/** Frame pertama yang lebih besar dari layarnya memperbesar gambar, jadi keduanya dihitung. */
function gif(d: DataView): Size | null {
  const flags = d.getUint8(10);
  let at = 13 + (flags & 0x80 ? 3 << ((flags & 7) + 1) : 0);
  while (d.getUint8(at) === 0x21) {
    at += 2;
    while (d.getUint8(at) !== 0) at += d.getUint8(at) + 1;
    at++;
  }
  if (d.getUint8(at) !== 0x2c) return null;
  const side = (screen: number, offset: number) =>
    Math.max(d.getUint16(screen, true), d.getUint16(at + offset, true) + d.getUint16(at + offset + 4, true));
  return [side(6, 1), side(8, 3)];
}

function webp(d: DataView): Size | null {
  switch (ascii(d, 12, 4)) {
    case "VP8X":
      return [u24(d, 24) + 1, u24(d, 27) + 1];
    case "VP8L": {
      const bits = d.getUint32(21, true);
      return d.getUint8(20) === 0x2f ? [(bits & 0x3fff) + 1, ((bits >>> 14) & 0x3fff) + 1] : null;
    }
    case "VP8 ":
      return u24(d, 23) === 0x2a019d ? [d.getUint16(26, true) & 0x3fff, d.getUint16(28, true) & 0x3fff] : null;
    default:
      return null;
  }
}

const READERS: Record<string, (d: DataView) => Size | null> = {
  "image/png": png,
  "image/jpeg": jpeg,
  "image/gif": gif,
  "image/webp": webp,
};

/** Ukuran dari kepala berkas, tanpa men-decode gambarnya; null bila tidak terbaca. */
export function imageSize(bytes: ArrayBuffer, type: string): Size | null {
  try {
    const size = READERS[type]?.(new DataView(bytes)) ?? null;
    return size && size[0] > 0 && size[1] > 0 ? size : null;
  } catch {
    return null; // RangeError: berkasnya terpotong
  }
}

/** Yang ukurannya tidak terbaca juga tidak ditampilkan: isinya rusak atau dibuat untuk mengecoh. */
export async function imageFit(blob: Blob, type: string): Promise<"ok" | "too_large" | "error"> {
  const size = imageSize(await blob.arrayBuffer(), type);
  if (!size) return "error";
  return size[0] * size[1] <= (MAX_PIXELS[type] ?? 0) ? "ok" : "too_large";
}
