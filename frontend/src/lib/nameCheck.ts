/** Pemeriksaan keunikan nama lewat pencarian server `q`
 *  (putaran 304, pola F303-3 Authorize): daftar master drawer
 *  terplafon MASTER_LIST_MAX, jadi nama di luar baris termuat
 *  lama menahan simpan sebagai belum terverifikasi walau
 *  server bisa menjawabnya. `q` adalah saringan substring
 *  ter-scope yang sama dengan keunikannya, jadi kecocokan
 *  persis selalu ikut bila ada; hasil `q` yang ikut
 *  terpotong tetap belum terverifikasi. Istilah cari dan
 *  predikat kecocokan milik pemanggil karena kunci nama tiap
 *  master berbeda (preset per pemilik, zone ternormalisasi,
 *  tipe global, profil per ember bersih). */
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type { MasterList } from "./api";

export function useServerNameCheck<T>(opts: {
  queryKey: readonly unknown[];
  /** Istilah yang dikirim sebagai `q`; kosong menonaktifkan. */
  term: string;
  /** Nama kini memang perlu diverifikasi (baru atau berubah
   *  dan lolos gerbang bentuk nama pemanggil). */
  enabled: boolean;
  queryFn: (term: string) => Promise<MasterList<T>>;
  matches: (item: T) => boolean;
}) {
  const { queryKey, term, enabled, queryFn, matches } = opts;
  const [debounced, setDebounced] = useState("");
  useEffect(() => {
    const t = setTimeout(() => setDebounced(term), 300);
    return () => clearTimeout(t);
  }, [term]);
  const checkable = enabled && term !== "" && debounced === term;
  const check = useQuery({
    queryKey: [...queryKey, debounced],
    queryFn: () => queryFn(debounced),
    enabled: checkable,
    staleTime: 0,
    /* Nama senama yang dibuat operator lain selagi drawer
       terbuka harus segera tampak (pola pemeriksaan
       Customer ID putaran 300). */
    refetchInterval: 15_000,
  });
  const taken = checkable && check.isSuccess
    && (check.data?.items ?? []).some(matches);
  const verifiedFree = checkable && check.isSuccess
    && !check.data?.truncated && !taken;
  return {
    checkable,
    taken,
    verifiedFree,
    isError: check.isError,
    truncated: checkable && !!check.data?.truncated,
  };
}
