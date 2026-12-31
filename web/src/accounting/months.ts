/** Akhir bulan sebagai tanggal bisnis `YYYY-MM-DD`; `month` 1–12, boleh lewat (13 = Januari tahun berikutnya). */
export const monthEnd = (year: number, month: number): string => new Date(Date.UTC(year, month, 0)).toISOString().slice(0, 10);

const parts = (date: string): [number, number] => [Number(date.slice(0, 4)), Number(date.slice(5, 7))];

export const previousMonthEnd = (date: string): string => {
  const [year, month] = parts(date);
  return monthEnd(year, month - 1);
};

/** Tahun awal tahun fiskal yang memuat `date`. */
export const fiscalYearOf = (date: string, startMonth: number): number => {
  const [year, month] = parts(date);
  return month >= startMonth ? year : year - 1;
};

/** Dua belas akhir bulan dari tahun fiskal yang dimulai pada `year`. */
export const fiscalMonths = (year: number, startMonth: number): string[] =>
  Array.from({ length: 12 }, (_, i) => monthEnd(year, startMonth + i));
