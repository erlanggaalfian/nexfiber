import { detailCardShell } from "../ui/Card";
import { ArrowClockwise, ListBullets } from "@phosphor-icons/react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { JobTrace, MetaSegments, kpiGrid4Rata, mutedTextXs, retryRestoringFocus, titleSm } from "../crud";
import { Bar, NoticeBanner, Panel, PctValue, UptimeValue, dashSr, fmt1, fmtAgo, fmtDateTime, healthLatestAt, loadTone, nf, oltLastErrorTone, pluralUnit, statusDot, statusLabel, normalizedCounts } from "../data";
import { EmptyState } from "../ui/EmptyState";
import { StatusBadge } from "../ui/StatusBadge";
import { kpiLabel } from "../ui/KpiCard";
import { Button } from "../ui/button";
import { ApiError, api, type OltDetail as Detail } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { isJobActive, useJob, jobIsDone } from "../../lib/jobs";
import { TabHead } from "./TabHead";
import { fmtUptime, pct } from "./oltFormat";

/** Satu kartu metrik: angka besar + bar, pola kartu KPI halaman ini.
 *  Bantalan, ukuran angka, dan baris bawah menempel dasar mengikuti
 *  KpiCard di kepala Detail OLT (p-5 sm:p-6, text-xl sm:text-kpi,
 *  konteks mt-auto) supaya dua baris kartu metrik di halaman yang sama
 *  terasa satu keluarga. Kartu tanpa bar membawa catatan kecil supaya
 *  tinggi isi sejajar kartu berbar di baris yang sama. */
function Metric({ label, value, text, fill, note }: { label: string; value: React.ReactNode; text: string; fill?: number | null; note?: React.ReactNode }) {
  const width = fill === null || fill === undefined ? 0 : Math.min(Math.max(fill, 0), 100);
  const tone = loadTone(width);
  return (
    <div className={`flex flex-col ${detailCardShell}`}>
      <p className={kpiLabel}>{label}</p>
      {/* Nilai panjang (uptime "211 hari 20 jam") memakai ukuran lebih
          kecil supaya tidak membungkus kata per kata di kartu mobile:
          text-xl lama membuat cap sinkron metrik membungkus tiga
          baris ("13 Dec / 2026, / 01:31") di kartu setengah lebar
          ponsel, jadi di bawah sm nilainya 17px dan membungkus
          paling banyak dua baris (putaran 413). Mulai sm kembali
          text-xl seperti sebelumnya.
          Strip tanpa bacaan diredupkan seperti strip ubin Rx:
          strip tinta penuh seukuran nilai terbaca seperti
          persen terukur (putaran 159). Bentuk tampil nilai kini
          node komponen bersama (PctValue kpi, UptimeValue, cap
          waktu mono) dari pemanggil; `text` bentuk stringnya
          hanya untuk keputusan redup dan ukuran ini. Pemisahan
          token string lama menyalin bahasa mono/sans yang sama
          untuk ketiga kalinya (putaran 165). */}
      <p className={`mt-3 font-semibold ${text === "—" ? "text-muted" : "text-ink"} ${text.length > 10 ? "text-[17px] leading-snug sm:text-xl" : "text-xl sm:text-kpi"}`}>
        {value}
      </p>
      <div className="mt-auto pt-3">
        {fill !== undefined && fill !== null ? (
          <Bar pct={width} tone={tone} className="w-full" />
        ) : fill === null ? (
          // Tanpa bacaan bar kosong terbaca sebagai 0 persen; keadaan
          // jujurnya catatan seperti kartu Temperature dan Uptime.
          <p className={mutedTextXs}>not read at the last sync</p>
        ) : note ? (
          <p className={mutedTextXs}>{note}</p>
        ) : null}
      </div>
    </div>
  );
}

/** Tab Monitoring Detail OLT: metrik kesehatan, distribusi status ONU,
 *  dan refresh metrik. Tabel port PON kini tabnya sendiri. */
export function OltMonitoringTab({ d, oltId, inactive = false }: { d: Detail; oltId: number; inactive?: boolean }) {
  const { isManager } = useAuth();
  const qc = useQueryClient();
  const [jobId, setJobId] = useState<number | null>(null);
  const [inactiveNote, setInactiveNote] = useState(false);
  const refresh = useMutation({
    mutationFn: () => api<{ job_id: number }>(`/api/olts/${oltId}/refresh-metrics`, { method: "POST" }),
    onSuccess: (r) => setJobId(r.job_id),
    /* 409 ber-active_job_id: tonton job refresh yang sedang
       berjalan, termasuk yang dimulai dari tab/sesi lain,
       alih-alih banner gagal mati (putaran 287). */
    onError: (e) => {
      if (e instanceof ApiError && e.activeJobId !== undefined) {
        setJobId(e.activeJobId);
        refresh.reset();
      }
    },
  });
  const job = useJob(jobId);
  useEffect(() => {
    if (jobId !== null && job.data && jobIsDone(job.data.status)) {
      qc.invalidateQueries({ queryKey: ["olts", oltId, "detail"] });
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const statusRows = Object.entries(normalizedCounts(d.onu_by_status)).sort((a, b) => b[1] - a[1]);
  // Pangsa per status dari jumlah baris status itu sendiri, supaya
  // persen selalu menjumlah ke total yang ditampilkan daftar ini.
  const statusTotal = statusRows.reduce((sum, [, count]) => sum + count, 0);
  // Kesegaran metrik per sumber: cap CLI dan SNMP bisa berbeda umur,
  // jadi kartu Sinkron metrik menyebut keduanya, bukan satu waktu
  // gabungan yang menyembunyikan sumber yang tertinggal.
  const healthLatest = healthLatestAt(d.health_cli_at, d.health_snmp_at) ?? d.last_sync_at;
  const healthNote = d.health_cli_at || d.health_snmp_at
    ? (
      <MetaSegments segments={[
        <span key="cli" className="whitespace-nowrap">CLI <span className="font-mono-num">{fmtAgo(d.health_cli_at ?? null)}</span></span>,
        <span key="snmp" className="whitespace-nowrap">SNMP <span className="font-mono-num">{fmtAgo(d.health_snmp_at ?? null)}</span></span>,
      ]} />
    )
    : healthLatest ? "last device sync" : "never synced yet";
  // Tombol mati selama job perbarui berjalan, bukan hanya saat permintaan
  // terkirim: klik berulang tidak menumpuk job yang sama.
  // Status job gagal dibaca tidak boleh membuat tombol Perbarui
  // sibuk selamanya: JobTrace menampilkan galatnya dan tombol
  // hidup lagi untuk coba ulang (pola diagRunning Detail ONU).
  const jobBusy = isJobActive(jobId, job);
  return (
    <>
      <TabHead title="Monitoring" action={isManager ? (
        <Button blocked={inactive}
                aria-label={inactive ? "Refresh metrics: this OLT is inactive, enable it in OLT Management first" : undefined}
                onClick={() => (inactive ? setInactiveNote(true) : refresh.mutate())} disabled={refresh.isPending || jobBusy} busy={refresh.isPending || jobBusy}>
          <ArrowClockwise size={14} aria-hidden /> Refresh metrics
        </Button>
      ) : undefined} />
      {inactiveNote && inactive && (
        <NoticeBanner tone="neutral" role="status" className="mb-6">
          This OLT is inactive, so metrics cannot be refreshed from the device. Enable it in OLT Management first.
        </NoticeBanner>
      )}
      {/* Galat aksi tampil tepat di bawah TabHead, dekat tombol
          Perbarui metrik pemicunya: posisi lama di bawah panel
          Status ONU membuat kegagalan terbaca jauh dari aksi yang
          gagal dan bisa di luar layar (putaran 123, pola galat cek
          koneksi daftar OLT putaran 122). Jejak job ikut naik
          karena ia umpan balik klik yang sama; Panel "Kesalahan
          terakhir" di bawah tetap di tempatnya karena isinya data
          device, bukan galat aksi. */}
      {refresh.isError && !(refresh.error instanceof ApiError && refresh.error.activeJobId !== undefined) && (
        <NoticeBanner tone="down" flex className="mb-6">
          Refresh metrics failed: {refresh.error.message}
          {isManager && (
            /* Try Again mutasi yang berhasil (atau 409 berjob aktif
               yang beralih menonton jobnya) melepas banner galat ini
               dari DOM bersama tombol terfokusnya, jadi fokus jatuh
               ke body tepat saat JobTrace tampil; helper bersama
               memulihkannya ke kontrol aktif pertama yang terlihat
               di section atau main terdekat, ditunda satu frame dan
               hanya bila fokus sungguh di body. mutateAsync yang
               gagal lagi ditangkap di sini supaya tidak jadi
               penolakan tak tertangani dan banner beserta tombolnya
               tetap tampil untuk dipulihkan Button (putaran 523). */
            <Button size="sm" variant="secondary" className="ml-auto" aria-label="Try Again refreshing metrics" onClick={(e) => void retryRestoringFocus(() => refresh.mutateAsync().catch(() => undefined), e.currentTarget.closest("section, main"))} disabled={refresh.isPending || jobBusy} busy={refresh.isPending || jobBusy}>Try Again</Button>
          )}
        </NoticeBanner>
      )}
      {jobId !== null && (
        /* mt-3 bawaan JobTrace dinetralkan: jarak ke TabHead
           sudah dari mb-4 TabHead (dan mb-6 banner di atasnya
           bila galat tampil), pembungkus ini memegang jarak
           20px ke grid metrik di bawahnya. */
        <div className="mb-6 [&>div]:mt-0"><JobTrace jobId={jobId} /></div>
      )}
      {/* Temperature tidak diulang di sini: kartu KPI Temperature di kepala halaman
          sudah menampilkan nilai dan waktu sinkronnya di semua tab.
          Kartu keempat Monitoring adalah kesegaran metrik per sumber,
          info yang belum tampil di kepala. */}
      <div className={`stagger mb-6 ${kpiGrid4Rata}`}>
        <Metric label="CPU" value={<PctValue kpi value={d.cpu_pct} />} text={pct(d.cpu_pct)} fill={d.cpu_pct} />
        <Metric label="RAM" value={<PctValue kpi value={d.ram_pct} />} text={pct(d.ram_pct)} fill={d.ram_pct} />
        {/* Uptime adalah waktu sejak restart terakhir, bukan
            bukti tidak ada restart (putaran 285). */}
        <Metric label="Uptime" value={<UptimeValue value={d.uptime_seconds} />} text={fmtUptime(d.uptime_seconds)} note={d.uptime_seconds === null ? "not read at the last sync" : "since last restart"} />
        {/* Waktu persis terlihat, relatif per sumber di catatan:
            relatif saja menghilangkan jam sinkron terakhir yang
            ditelusuri operator saat metrik terasa basi. Cap waktu
            mono utuh seperti tanggal lain. */}
        <Metric label="Metrics sync" value={healthLatest ? <span className="font-mono-num">{fmtDateTime(healthLatest)}</span> : dashSr("never synced yet")} text={healthLatest ? fmtDateTime(healthLatest) : "—"} note={healthNote} />
      </div>
      <Panel title="ONU Status" className="mb-6">
        {statusRows.length === 0 ? (
          /* Kosong seukuran panel memakai EmptyState berikon
             seperti kalimat yang sama di pratinjau tab Detail
             OLT: teks polos lama satu-satunya kosong panel
             tanpa ikon di halaman ini (putaran 147). */
          <EmptyState icon={<ListBullets size={22} aria-hidden />} message="No ONUs registered on this OLT yet." />
        ) : (
          <>
            {/* Distribusi, bukan pengulangan KPI kepala: bar bertumpuk
                menunjukkan pangsa tiap status, ubin di bawahnya
                menyebut hitungan dan persennya. Nada segmen mengikuti
                peta status kanonik, kecuali keluarga down dibedakan
                intensitasnya: LOS (cable putus, butuh tindakan lapangan)
                merah penuh, Dying Gasp dan Mati listrik merah setengah.
                Tanpa pembeda ini segmen Dying Gasp dan LOS menyatu jadi
                satu balok merah yang terbaca seolah semua kritis setara
                LOS (tangkapan putaran 47). Ubin di bawah tetap legenda
                hitungannya, urutan segmen sama dengan urutan ubin. */}
            <div className="flex h-[14px] gap-[3px] overflow-hidden rounded-md bg-sunken" role="img"
                 aria-label={`ONU status distribution of ${nf.format(statusTotal)} ${pluralUnit("ONU", statusTotal)}: ${statusRows.filter(([, c]) => c > 0).map(([s, c]) => `${statusLabel(s)} ${nf.format(c)}${statusTotal > 0 ? ` (${fmt1((c / statusTotal) * 100)}%)` : ""}`).join(", ")}`}>
              {statusRows.filter(([, count]) => count > 0).map(([status, count]) => (
                <div key={status}
                     className={`h-full ${status === "dying_gasp" || status === "power_off" ? "bg-down/50" : statusDot(status)}`}
                     title={`${statusLabel(status)}: ${nf.format(count)} ${pluralUnit("ONU", count)}${statusTotal > 0 ? ` (${fmt1((count / statusTotal) * 100)}%)` : ""}`}
                     style={{ width: `${statusTotal > 0 ? (count / statusTotal) * 100 : 0}%`, minWidth: 3 }} />
              ))}
            </div>
            {/* Ubin fleksibel: baris terakhir meregang memenuhi lebar,
                jadi jumlah status berapa pun tidak menyisakan sel
                grid kosong seperti daftar dua kolom sebelumnya. */}
            <ul className="mt-4 flex flex-wrap gap-4">
              {statusRows.map(([status, count]) => (
                <li key={status} className="min-w-[180px] flex-1 rounded-xl bg-sunken p-5 max-sm:min-w-0 max-sm:basis-[calc(50%-0.5rem)]">
                  {/* Bantalan ubin p-5 setoken inset Graph Data dan
                      ubin metrik lain: px-4 py-4 lama membuat ubin
                      status ini satu-satunya inset rute fokus yang
                      4px lebih sempit dari saudaranya (putaran 245). */}
                  {/* Kapsul berlabel meluber dari ubin setengah
                      lebar ponsel: ikon saja berdampingan label
                      pendek yang membungkus di bawah sm, kapsul
                      berlabel mulai sm (putaran 163). */}
                  {/* gap-2.5 setoken tile ke judul SectionHead:
                      gap-2 lama membuat label status 8px dari
                      lingkaran ikonnya, satu-satunya pasangan
                      wadah ikon 32px ke labelnya yang lebih
                      rapat dari token tile (putaran 231). */}
                  <span className="flex items-center gap-2.5 sm:hidden">
                    <StatusBadge status={status} withLabel={false} />
                    <span className="min-w-0 text-xs font-medium leading-snug text-ink">{statusLabel(status)}</span>
                  </span>
                  <span className="hidden sm:inline-flex"><StatusBadge status={status} withLabel /></span>
                  <p className={`mt-2 ${titleSm} whitespace-nowrap`}>
                    <span className="font-mono-num">{nf.format(count)}</span>
                    {statusTotal > 0 && <span className="font-normal whitespace-nowrap text-muted"> <span aria-hidden>·</span> <PctValue value={(count / statusTotal) * 100} decimals={1} /></span>}
                  </p>
                </li>
              ))}
            </ul>
          </>
        )}
      </Panel>
      {Boolean(d.last_error?.trim()) && (
        <Panel title="Last error">
          {/* Banner berbingkai yang sama dengan Kesalahan terakhir
              tab Detail OLT: teks merah polos lama satu-satunya
              perlakuan ketiga untuk last_error yang sama
              (putaran 125). Nada mengikuti status (putaran 319):
              OLT online parsial ber-last_error adalah peringatan
              degradasi, bukan down. */}
          <NoticeBanner tone={oltLastErrorTone(d.status)}>{d.last_error}</NoticeBanner>
        </Panel>
      )}
    </>
  );
}
