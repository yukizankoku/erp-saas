import { describe, expect, it } from "vitest";

import { imageFit, imageSize } from "./imageSize";

const b64 = (text: string) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
const hex = (text: string) => Uint8Array.from(text.replaceAll(" ", "").match(/../g) ?? [], (h) => parseInt(h, 16));
const size = (bytes: Uint8Array, type: string) => imageSize(bytes.slice().buffer, `image/${type}`);
/** Kepala PNG: tanda tangan, panjang IHDR, "IHDR", lebar, tinggi. */
const png = (w: number, h: number) => {
  const bytes = b64("iVBORw0KGgoAAAANSUhEUgAAAUEAAAB7CAAAAADP822S");
  new DataView(bytes.buffer).setUint32(16, w);
  new DataView(bytes.buffer).setUint32(20, h);
  return bytes;
};
const word = (n: number) => n.toString(16).padStart(4, "0");
const sof = (w: number, h: number, marker = "c0") => `ff${marker} 0011 08 ${word(h)} ${word(w)} 03 012200 021101 031101`;
const JFIF = "ffd8 ffe0 0010 4a46494600010100000100010000";
const fit = (bytes: Uint8Array, type: string) => imageFit(new Blob([bytes.slice().buffer]), `image/${type}`);

describe("imageSize", () => {
  it("membaca ukuran dari kepala berkas buatan encoder sungguhan", () => {
    expect(size(png(321, 123), "png")).toEqual([321, 123]);
    expect(size(hex("47494638376141017b0081000000000000000000000000000 02c0000000041017b0040"), "gif")).toEqual([321, 123]);
    expect(size(b64("UklGRoIAAABXRUJQVlA4IHYAAAAwDACdASpBAXsAPm02mUmkIyKhIA=="), "webp")).toEqual([321, 123]);
    expect(size(b64("UklGRiYAAABXRUJQVlA4TBkAAAAvQIEeAAcQEf0PKEjbgKl/+92J6A=="), "webp")).toEqual([321, 123]);
    expect(size(b64("UklGRrAAAABXRUJQVlA4WAoAAAAQAAAAQAEAegAAQUxQSBQAAAABBw=="), "webp")).toEqual([321, 123]);
  });

  it("JPEG: melewati metadata, tabel, dan byte asing sampai SOF pertama", () => {
    // Gambar mini di dalam EXIF punya SOF sendiri; DHT (C4) bukan SOF.
    const exif = `ffe1 0015 ${sof(8, 8)}`;
    expect(size(hex(`${JFIF} ${exif} ffc4 0003 00 1234 ffff ${sof(321, 123, "c2")} ${sof(8, 8)}`), "jpeg")).toEqual([321, 123]);
    expect(size(hex(`${JFIF} ffda 0003 00 ${sof(8, 8)}`), "jpeg")).toBeNull();
  });

  it("GIF: frame pertama yang lebih besar dari layarnya ikut dihitung", () => {
    const gif = (left: string, w: string) => hex(`474946383961 0100 0100 00 00 00 21f904 00000000 00 2c ${left} 0000 ${w} 7b00 00`);
    expect(size(gif("0000", "4101"), "gif")).toEqual([321, 123]);
    expect(size(gif("0a00", "4101"), "gif")).toEqual([331, 123]);
  });

  it("null bila terpotong, nol, atau tipenya lain", () => {
    for (const type of ["png", "jpeg", "gif", "webp", "svg+xml"]) expect(size(hex("ffd8ff"), type)).toBeNull();
    expect(size(png(0, 5), "png")).toBeNull();
    expect(size(hex(`${JFIF} ${sof(5, 0)}`), "jpeg")).toBeNull();
  });
});

describe("imageFit", () => {
  it("foto ponsel 200 MP boleh, gambar yang membuat tab macet tidak", async () => {
    expect(await fit(hex(`${JFIF} ${sof(16320, 12240)}`), "jpeg")).toBe("ok");
    expect(await fit(hex(`${JFIF} ${sof(65500, 65500)}`), "jpeg")).toBe("too_large");
    expect(await fit(png(7000, 7000), "png")).toBe("ok");
    expect(await fit(png(30000, 30000), "png")).toBe("too_large");
    expect(await fit(hex("00"), "png")).toBe("error");
  });
});
