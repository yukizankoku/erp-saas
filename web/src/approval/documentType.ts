type Translate = (key: string) => string;

/** Nama jenis dokumen untuk dibaca pengguna; kode teknis hanya bila jenis itu belum punya terjemahan. */
export function documentTypeName(t: Translate, code: string): string {
  const key = `model.${code}`;
  const name = t(key);
  return name === key ? code : name;
}
