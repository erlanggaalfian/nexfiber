/** Tipe query tabel bersama untuk tab Splitter/Zone/Preset — bentuk struktural
 *  yang sama dengan prop `query` TableCard (crud.tsx), supaya hasil query
 *  yang data-nya di-override filter klien tetap bisa diteruskan apa adanya. */
export type TableQuery<T> = {
  isPending: boolean;
  isError: boolean;
  /* Baris filter sebelumnya selagi filter baru dimuat: footer
     tab ikut teredup seperti daftar lain (putaran 318). */
  isPlaceholderData?: boolean;
  error: Error | null;
  data?: T;
  refetch: () => void;
};

/** Keadaan daftar pilihan async (tipe ONU, zone, splitter) untuk
 *  permukaan yang hanya menerima array-nya: kosong, memuat, dan
 *  gagal tidak boleh terbaca sama, jadi keadaan query ikut
 *  diteruskan, bukan boolean siap saja (putaran 124). */
export type OptionsState = {
  isPending: boolean;
  error: string | null;
  isFetching: boolean;
  onRetry: () => Promise<unknown> | unknown;
  /** Pilihan terpotong plafon master backend (putaran 286):
      array yang diteruskan bukan seluruh pilihan. */
  truncated?: { shown: number; total: number } | null;
};
