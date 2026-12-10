/** Tipe query tabel bersama untuk tab Splitter/Zone/Preset — bentuk struktural
 *  yang sama dengan prop `query` TableCard (crud.tsx), supaya hasil query
 *  yang data-nya di-override filter klien tetap bisa diteruskan apa adanya. */
export type TableQuery<T> = {
  isPending: boolean;
  isError: boolean;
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
  onRetry: () => void;
};
