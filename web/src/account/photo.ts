/** Sisi foto yang dikirim; batas server 512 px dan 100 KB (`app/modules/auth/photos.py`). */
export const PHOTO_SIDE = 256;

/** Potong persegi di tengah lalu kecilkan jadi JPEG. Metadata (mis. lokasi) tidak ikut. Gagal bila bukan gambar. */
export async function toProfilePhoto(file: Blob): Promise<Blob> {
  const bitmap = await createImageBitmap(file);
  try {
    const side = Math.min(bitmap.width, bitmap.height);
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = PHOTO_SIDE;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("canvas unavailable");
    ctx.fillStyle = "#fff"; // JPEG tidak punya transparansi
    ctx.fillRect(0, 0, PHOTO_SIDE, PHOTO_SIDE);
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(bitmap, (bitmap.width - side) / 2, (bitmap.height - side) / 2, side, side, 0, 0, PHOTO_SIDE, PHOTO_SIDE);
    const jpeg = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
    if (!jpeg) throw new Error("encoding failed");
    return jpeg;
  } finally {
    bitmap.close();
  }
}
