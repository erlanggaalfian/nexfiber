/** Pita progres sinkron otomatis satu OLT (kontrak GET /api/olts/{id}/sync-status).
 *  Dipakai di baris tabel OLT Management dan di kepala Detail OLT — tidak ada halaman
 *  baru, tidak ada tombol untuk memulai: status dipoll sendiri dan daftar ONU/OLT
 *  dimuat ulang sendiri saat selesai.
 *
 *  `showIdle` false (tabel) = diam saat tidak ada sinkron berjalan, supaya baris tidak penuh.
 *
 *  Tanpa flicker (UX-03): baris utama selalu satu baris — label tahap yang berubah
 *  tinggal di span fleksibel yang terpotong (`truncate`), sedangkan bar, persen,
 *  dan waktu berjalan menempati slot lebar tetap (`shrink-0`), jadi perubahan
 *  teks/angka saat polling tidak menggeser elemen lain maupun layout di bawahnya.
 *  Baris error dan tombol Coba lagi hanya muncul saat state terminal `failed`
 *  (polling sudah berhenti), bukan saat sinkron masih berjalan.
 *  Pesan error tahap dipetakan ke ringkasan yang bisa ditindaklanjuti lewat
 *  `lib/jobError.ts` (dipakai bersama Toast); pesan mentah backend tetap
 *  tersedia lewat atribut `title`.
 */
import { useEffect, useState } from "react";
import { useOltSync, useSyncAll, isSyncActive, syncSummary } from "../lib/oltSync";
import { syncElapsedMs, syncFinishedAt } from "../lib/oltSyncStages";
import { formatJobError } from "../lib/jobError";
import { useAuth } from "../lib/auth";
import { Button } from "./ui/button";
import { Bar, fmtDateTime, fmtPct, nf } from "./data";

/** "mm:ss" (di bawah satu jam) atau "h:mm:ss". */
function formatElapsed(ms: number) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const p = (n: number) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${p(m)}:${p(s)}` : `${p(m)}:${p(s)}`;
}

export function OltSyncProgress({ oltId, showIdle = false }: { oltId: number; showIdle?: boolean }) {
  const { isManager } = useAuth();
  const q = useOltSync(oltId);
  const retry = useSyncAll(oltId);

  /* Waktu berjalan: detak 1 detik hanya selama sinkron aktif. Run yang
     sudah selesai menampilkan DURASI run-nya (syncElapsedMs), bukan selisih
     ke sekarang, supaya catatan run lama tidak tampil ratusan jam. Hook
     wajib di atas early return, jadi dihitung dari q.data (boleh belum ada). */
  const ticking = q.data !== undefined && q.data !== null && isSyncActive(q.data);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!ticking) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [ticking]);
  const elapsedMs = q.data ? syncElapsedMs(q.data, now) : 0;

  if (q.unavailable) {
    return showIdle ? <p className="text-xs text-muted">Progres sinkron belum tersedia.</p> : null;
  }
  // Galat selain 404/403 (mis. 500/jaringan): tampilkan ringkas,
  // jangan diam seolah tidak ada sinkron.
  if (q.isError) {
    return (
      <p className="flex flex-wrap items-center gap-2 text-xs text-down" role="alert">
        Progres sinkron gagal dibaca.
        <Button size="sm" variant="secondary" aria-label="Coba lagi memuat progres sinkron" onClick={() => q.refetch()} busy={q.isFetching}>Coba lagi</Button>
      </p>
    );
  }
  if (!q.data) return null;

  const s = q.data;
  const { done, total, pct, running, failed, onu, started } = syncSummary(s);
  const active = isSyncActive(s);
  if (!active && s.state === "success" && !showIdle) return null;

  // Rantai aktif tanpa satu pun tahap yang mulai masih menunggu antrean:
  // "Sinkron 0/6, 0%, 00:00" terbaca seperti sinkron berjalan yang macet
  // di nol, jadi labelnya menunggu antrean dan angka persen serta waktu
  // disembunyikan sampai tahap pertama benar-benar mulai.
  const waiting = active && !started;
  const finishedAt = active ? null : syncFinishedAt(s);
  /* Run sukses yang selesai lebih dari 1 jam lalu adalah catatan sejarah,
   * bukan progres: bar, persen, dan durasinya disembunyikan supaya kepala
   * Detail OLT tidak menampilkan bar 100% onboarding berminggu-minggu,
   * yang bertabrakan dengan "sinkron metrik" berkala di kartu lain. */
  const staleSuccess = !active && s.state === "success" && finishedAt !== null
    && now - Date.parse(finishedAt) > 3600_000;
  const head = waiting
    ? "Sinkron menunggu antrean"
    : active
      ? `Sinkron ${done}/${total}${running ? `: ${running.label}` : ""}`
      : s.state === "failed"
        ? `Sinkron gagal ${done}/${total}`
        : staleSuccess
          ? "Sinkron penuh (onboarding) terakhir"
          : `Sinkron penuh terakhir selesai ${total}/${total}`;
  const tone = s.state === "failed" ? "bg-down" : "bg-brand";
  const elapsed = formatElapsed(elapsedMs);
  const elapsedTitle = active ? "Waktu berjalan sejak sinkron dimulai" : "Durasi sinkron terakhir";

  /* Pita ringkas Precision Utility: satu baris polos tanpa kotak/border
     (bukan kartu di dalam baris tabel), teks muted. Garis progres tipis
     2px: Bar bersama di data.tsx tingginya h-1 (4px, di luar cakupan
     Tahap 2), jadi dipotong lewat pembungkus overflow-hidden — lebar
     persen dan tone bg-brand tetap dari Bar. */
  return (
    <div className="flex w-full min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1 sm:flex-nowrap">
        <span className="min-w-0 flex-1 max-sm:basis-full sm:truncate" title={head}>
          <span className={s.state === "failed" ? "text-down" : ""}>
            {head}
            {/* Jumlah ONU hanya selama run aktif: sesudah selesai angka itu
                milik run lama dan menyesatkan di samping status kini. */}
            {active && onu !== null && <span className="ml-1 font-mono">ONU {nf.format(onu)}</span>}
            {finishedAt !== null && (
              <span className="ml-1 font-mono">· {fmtDateTime(finishedAt)}</span>
            )}
          </span>
        </span>
        {!staleSuccess && (
        <span className="block h-[2px] w-24 shrink-0 overflow-hidden rounded-full">
          <Bar pct={waiting ? 0 : pct} tone={tone} className="w-full" />
        </span>
        )}
        {!waiting && !staleSuccess && (
          <>
            <span className="w-[4ch] shrink-0 text-right font-mono tabular-nums">{fmtPct(pct)}</span>
            <span
              className="min-w-[5ch] shrink-0 text-right font-mono tabular-nums text-muted"
              title={elapsedTitle}
              aria-label={`${elapsedTitle} ${elapsed}`}
            >
              {active ? elapsed : `durasi ${elapsed}`}
            </span>
          </>
        )}
      </div>
      {/* Sebab gagal membungkus utuh: truncate satu baris menyembunyikan
          pesan perangkat di mobile yang tidak punya hover. */}
      {failed.length > 0 && (
        <span className="min-w-0 basis-full break-words text-down" role="alert">
          {failed[0].label}: {formatJobError(failed[0].error)}
        </span>
      )}
      {/* sync-all butuh admin di backend; peran User hanya melihat progresnya. */}
      {s.state === "failed" && isManager && (
        <Button size="sm" onClick={() => retry.mutate()} busy={retry.isPending}>
          {retry.isPending ? "Mengantre…" : "Coba lagi"}
        </Button>
      )}
      {retry.isError && <span className="basis-full text-down">{formatJobError(retry.error.message)}</span>}
    </div>
  );
}

/** Varian untuk baris tabel: tidak merender <tr> sama sekali kalau tidak ada progres,
 *  supaya tabel tidak kebagian baris kosong + garis pemisah percuma. */
export function OltSyncProgressRow({ oltId, colSpan }: { oltId: number; colSpan: number }) {
  const q = useOltSync(oltId);
  if (q.unavailable) return null;
  // Galat baca tetap dirender sebagai baris galat (OltSyncProgress),
  // bukan baris yang hilang diam-diam.
  if (!q.data && !q.isError) return null;
  if (q.data?.state === "success") return null;
  return (
    <tr>
      <td className="px-3.5 pb-2 align-top" colSpan={colSpan}>
        <OltSyncProgress oltId={oltId} />
      </td>
    </tr>
  );
}
