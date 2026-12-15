/** Pita progres sinkron otomatis satu OLT (kontrak GET /api/olts/{id}/sync-status).
 *  Dipakai di baris tabel OLT Management dan di kepala Detail OLT — tidak ada halaman
 *  baru, tidak ada tombol untuk memulai: status dipoll sendiri dan daftar ONU/OLT
 *  di-refresh sendiri saat selesai.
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
import { useOltSync, useSyncAll, isSyncActive, syncStateIs, syncSummary } from "../lib/oltSync";
import { syncElapsedMs, syncFinishedAt } from "../lib/oltSyncStages";
import { formatJobError } from "../lib/jobError";
import { useAuth } from "../lib/auth";
import { Button } from "./ui/button";
import { monoNowrap, mutedTextXs, retryRestoringFocus } from "./crud";
import { Bar, PctValue, fmtAgo, fmtDateTime, nf } from "./data";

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
    return showIdle ? <p className={mutedTextXs}>Sync progress is not available yet.</p> : null;
  }
  // Galat selain 404/403 (mis. 500/network): tampilkan ringkas,
  // jangan diam seolah tidak ada sinkron.
  if (q.isError) {
    return (
      <p className="flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-down" role="alert">
        Failed to read sync progress.
        <Button size="sm" variant="secondary" aria-label="Try Again loading sync progress" onClick={(e) => void retryRestoringFocus(() => q.refetch(), e.currentTarget.closest("section, td, main"))} busy={q.isFetching}>Try Again</Button>
      </p>
    );
  }
  if (!q.data) return null;

  const s = q.data;
  const { done, total, pct, running, failed, onu, started } = syncSummary(s);
  const active = isSyncActive(s);
  if (!active && syncStateIs(s.state, "success") && !showIdle) return null;

  // Rantai aktif tanpa satu pun tahap yang mulai masih menunggu queue:
  // "Sinkron 0/6, 0%, 00:00" terbaca seperti sinkron berjalan yang macet
  // di nol, jadi labelnya menunggu queue dan angka persen serta waktu
  // disembunyikan sampai tahap pertama benar-benar mulai.
  const waiting = active && !started;
  const finishedAt = active ? null : syncFinishedAt(s);
  /* Run sukses yang selesai lebih dari 1 jam lalu adalah catatan sejarah,
   * bukan progres: bar, persen, dan durasinya disembunyikan supaya kepala
   * Detail OLT tidak menampilkan bar 100% onboarding berminggu-minggu,
   * yang bertabrakan dengan "sinkron metrik" berkala di kartu lain. */
  const staleSuccess = !active && syncStateIs(s.state, "success") && finishedAt !== null
    && now - Date.parse(finishedAt) > 3600_000;
  /* Kepala pita sebagai node: angka tahap mono, kata sans
     (putaran 163); salinan string untuk title dibuang bersama
     truncate-nya (putaran 214) supaya tidak ada dua sumber teks. */
  const headNode = waiting
    ? "Sync waiting in queue"
    : active
      ? <>Sync <span className="font-mono-num">{done}/{total}</span>{running ? `: ${running.label}` : ""}</>
      : syncStateIs(s.state, "failed")
        ? <>Sync failed <span className="font-mono-num">{done}/{total}</span></>
        : staleSuccess
          ? "Last full sync (onboarding)"
          : <>Last full sync completed <span className="font-mono-num">{total}/{total}</span></>;
  const tone = syncStateIs(s.state, "failed") ? "bg-down" : "bg-brand";
  const elapsed = formatElapsed(elapsedMs);
  const elapsedTitle = active ? "Elapsed time since the sync started" : "Duration of the last sync";

  /* Pita ringkas Precision Utility: satu baris polos tanpa kotak/border
     (bukan kartu di dalam baris tabel), teks muted. Garis progres tipis
     2px: Bar bersama di data.tsx tingginya h-1 (4px, di luar cakupan
     Tahap 2), jadi dipotong lewat pembungkus overflow-hidden — lebar
     persen dan tone bg-brand tetap dari Bar. */
  return (
    /* gap-y-2 setoken baris bungkus berklaster kontrol lain
       (putaran 186): baris kedua di sini adalah klaster bar
       progres/persen/waktu atau baris sebab gagal beralert,
       bukan baris meta teks, jadi celah antar meta 4px lama
       menempelkannya ke baris status di atasnya. */
    <div className={`flex w-full min-w-0 flex-wrap items-center gap-x-3 gap-y-2 ${mutedTextXs}`}>
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-2 sm:flex-nowrap">
        {/* Kepala status membungkus utuh di semua lebar (putaran 214):
            sm:truncate lama memotong ekor status sinkron di desktop
            tablet tanpa hover yang terjangkau keyboard. */}
        <span className="min-w-0 flex-1 break-words max-sm:basis-full">
          <span className={syncStateIs(s.state, "failed") ? "text-down" : ""}>
            {headNode}
            {/* Jumlah ONU hanya selama run aktif: sesudah selesai angka itu
                milik run lama dan menyesatkan di samping status kini. */}
            {active && onu !== null && <span className="ml-1">ONU <span className="font-mono-num">{nf.format(onu)}</span></span>}
            {/* Waktu selesai berpasangan absolut + relatif terlihat
                (putaran 95), satu unit nowrap tanpa pemisah titik:
                unit berpemisah membuka baris bungkus mobile dengan
                pemisah yatim, unit polos turun utuh ke baris
                berikutnya. */}
            {finishedAt !== null && (
              <span className={`ml-1 ${monoNowrap}`}>{fmtDateTime(finishedAt)} <span className="text-muted">({fmtAgo(finishedAt)})</span></span>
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
            {/* Persen PctValue bersama (putaran 165): slot lebar
                tetap min-w-[4ch] menjaga bar dan waktu tidak
                bergeser saat angka berubah. */}
            <span className="min-w-[4ch] shrink-0 text-right tabular-nums"><PctValue value={pct} /></span>
            {/* aria-label pada span generik tidak terekspos ke
                pembaca layar (kelas putaran 331): keterangan
                waktu berjalan aktif dinyatakan teks sr-only,
                cabang selesai sudah berlabel terlihat
                "duration" (putaran 334). */}
            <span
              className="min-w-[5ch] shrink-0 text-right tabular-nums text-muted"
              title={elapsedTitle}
            >
              {active ? <><span className="sr-only">Elapsed time since the sync started </span><span className="font-mono-num">{elapsed}</span></> : <>duration <span className="font-mono-num">{elapsed}</span></>}
            </span>
          </>
        )}
      </div>
      {/* Sebab gagal membungkus utuh: truncate satu baris menyembunyikan
          pesan device di mobile yang tidak punya hover. */}
      {failed.length > 0 && (
        <span className="min-w-0 basis-full break-words text-down" role="alert">
          {failed[0].label}: {formatJobError(failed[0].error)}
        </span>
      )}
      {/* sync-all butuh admin di backend; peran User hanya melihat progresnya. */}
      {/* Sibuk terlihat Queued…, jadi nama aksesibelnya diawali
          Queued… juga dengan aksi asalnya tetap ikut, pola
          tombol Sync Detail OLT putaran 354 (putaran 367). */}
      {syncStateIs(s.state, "failed") && isManager && (
        /* Try Again mutasi yang berhasil mengantrekan sinkron baru
           melepas keadaan gagal ini dari DOM bersama tombol
           terfokusnya, jadi fokus jatuh ke body tepat saat pita
           progres berjalan lagi; helper bersama memulihkannya ke
           kontrol aktif pertama yang terlihat di section, sel
           tabel, atau main terdekat (wadah yang sama dengan Try
           Again baca progres di atas), ditunda satu frame dan
           hanya bila fokus sungguh di body. mutateAsync yang
           gagal lagi ditangkap di sini supaya tidak jadi
           penolakan tak tertangani dan tombolnya tetap tampil
           untuk dipulihkan Button (putaran 523). */
        <Button size="sm" aria-label={retry.isPending ? `Queued… (Try Again syncing OLT #${oltId})` : `Try Again syncing OLT #${oltId}`} onClick={(e) => void retryRestoringFocus(() => retry.mutateAsync(oltId).catch(() => undefined), e.currentTarget.closest("section, td, main"))} busy={retry.isPending}>
          {retry.isPending ? "Queued…" : "Try Again"}
        </Button>
      )}
      {/* Galat antre ulang adalah hasil aksi yang baru terjadi:
          role alert seperti galat coba lagi lain, bukan teks
          polos yang hanya terbaca bila dijelajahi (334). */}
      {retry.isError && <span className="basis-full text-down" role="alert">{formatJobError(retry.error.message)}</span>}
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
  if (syncStateIs(q.data?.state, "success")) return null;
  return (
    <tr>
      <td className="px-3.5 pb-2 align-top" colSpan={colSpan}>
        <OltSyncProgress oltId={oltId} />
      </td>
    </tr>
  );
}
