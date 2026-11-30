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
