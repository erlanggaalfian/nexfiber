import { detailCardShell } from "../ui/Card";
import { ListBullets } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { MetaItem, MobileCard, TableCard, dashSr, headLink, onuCardNameLink, onuRowLink, orDashSr, retryRestoringFocus, tableScrollLg, tblFixed, blockBreak, cellSubMono, mutedTextXs, strongBreak, strongInk, unitMuted } from "../crud";
import { NoticeBanner, PairedTime, StaleBanner, UptimeValue, fmt1, nf, onuDisplayName, onuPickLabel, oltLastErrorTone, oltNameOf, oltTotalCapacity, onuStatusKey, pluralUnit, ponLabel, vendorLabel, healthLatestAt, oltStatusIs } from "../data";
import { OpticalBadge } from "../ui/OpticalBadge";
/* Satu kapsul status ui untuk status OLT dan ONU di tab ini
   (putaran 138): alias OnuStatusBadge lama hanya ada karena status
   OLT memakai teks polos data.tsx. */
import { StatusBadge } from "../ui/StatusBadge";
import { api, qs, type AdvancedSettings, type OltDetail as Detail, type OnuRow, type OltSettings, type Page } from "../../lib/api";
import { TabHead } from "./TabHead";
import { OltSettingsModal } from "./OltNetworkTabs";
import { Button } from "../ui/button";

/* Grid Informasi OLT memakai MetaItem bersama (crud.tsx): satu
   bahasa label/nilai bertumpuk dengan kartu mobile dan statistik
   Graph Data, bukan InfoItem lokal berukuran menyimpang. */

/** Pratinjau 10 ONU pertama OLT ini (pola prototipe "ONU pada OLT ini").
 *  Daftar lengkapnya tetap di tab Daftar ONU dan Configured. */
function OnuPreview({ oltId, onOpenAll }: { oltId: number; onOpenAll: () => void }) {
  const q = useQuery({
    queryKey: ["onus", { olt_id: oltId, preview: true }],
    queryFn: () => api<Page<OnuRow>>(`/api/onus${qs({ olt_id: oltId, page: 1, size: 10 })}`),
    /* Pratinjau menyegar semenit seirama tab Daftar ONU
       (putaran 299): status dan Rx pratinjau lama membeku
       sejak tab dibuka. */
    refetchInterval: 60_000,
  });
  const rows = { ...q, data: q.data?.items };
  const total = q.data?.total ?? 0;
  return (
    <section className="entrance mt-6">
      {/* Celah bungkus kepala setoken TabHead/SectionHeader
          (gap-x-2.5 gap-y-3, putaran 193): tautan Lihat semua
          yang turun baris tidak menempel 8px ke judul. */}
      <div className="mb-4 flex flex-wrap items-baseline justify-between gap-x-2.5 gap-y-3">
        <h3 className={`text-base ${strongInk}`}>ONUs on this OLT</h3>
        {/* Tombol hilang sesudah data tiba dengan total nol: "Lihat
            semua 0 ONU" menuju tab Daftar ONU yang sama kosongnya,
            jadi ia jalan buntu, bukan aksi keadaan kosong. */}
        {(!q.data || total > 0) && (
          <button type="button" onClick={onOpenAll} className={headLink}>
            {/* Total hanya disebut sesudah data tiba: selama memuat angka
                0 akan terbaca sebagai OLT tanpa ONU. */}
            {/* Satu span membungkus seluruh label (putaran 291):
                headLink adalah inline-flex, jadi teks, angka,
                dan satuan sebagai anak flex terpisah kehilangan
                spasi tepinya dan tampil tergabung
                ("View all264ONUs" di tangkapan mobile). */}
            {q.data ? <span>View all <span className="font-mono-num">{nf.format(total)}</span> {pluralUnit("ONU", total)}</span> : "View all ONUs"}
          </button>
        )}
      </div>
      <TableCard
        caption="ONU list on this OLT"
        query={rows}
        /* Identitas dua baris yang sama dengan tab Daftar ONU:
           pitch 71px (tautan 44 + bantalan td 26 + garis 1px),
           bar 67px (putaran 151, 156). */
        skeletonRowClass="h-[67px]"
        /* Kartu mobile pratinjau: bantalan 42 + nama 44 +
           seri 18 (mt-0.5 putaran 183) + status 30 + Rx 30 = 164px. */
        cardSkeletonHeight={164}
        /* Lebar dan rata Status sama dengan tab ONU List
           (34/10/34/22, rata kiri): kapsul + sebab satu unit
           sehingga tepi kiri kapsul lurus antarbaris; rata
           tengah lama membuat dua tabel ONU di halaman yang
           sama beda keluarga (putaran 253). */
        columns={[{ label: "Customer", className: "w-[34%]" }, { label: "PON", className: "w-[10%]" },
          { label: "Status", className: "w-[34%]" }, { label: "Rx", className: "w-[22%] text-right" }]}
        card={(o) => (
          <MobileCard key={o.id}>
            {/* Nama adalah jalan utama ke Detail ONU: target sentuh
                44px, bukan baris teks 20px (probe tangkapan 0200). */}
            {/* Judul kartu mobile satu keluarga 15px semibold seperti
                kartu Daftar ONU di halaman yang sama dan kartu mobile
                Configured (putaran 108/109): font-medium lama membuat
                nama pratinjau lebih lemah dari sel utama tabelnya. */}
            {/* Tautan nama berkualifikasi serial seperti kartu
                Daftar ONU (putaran 329): serial di subbaris
                bawahnya bukan bagian nama tautan, jadi nama
                senama tidak terbedakan bagi pembaca layar
                (putaran 330). */}
            <Link to={`/onu/${o.id}`} aria-label={`${onuPickLabel(o)}: ONU details`} className={onuCardNameLink}>
              <span className={blockBreak}>{onuDisplayName(o)}</span>
            </Link>
            {/* Subbaris seri mt-0.5 setoken subbaris seri kartu
                Configured dan baris berpasangan desktopnya: mt-1
                lama satu-satunya subbaris seri 4px (putaran 183). */}
            <p className={`mt-0.5 font-mono-num ${mutedTextXs} break-words`}>{o.serial_number}</p>
            {/* flex-wrap: pill status panjang (Dying Gasp) dan PON
                tidak saling menyempitkan di layar sempit; celah
                bungkus gap-y-2 setoken baris bungkus ber-pill lain,
                bukan gap-y-1.5 di luar token (putaran 183). */}
            <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-2">
              <StatusBadge status={onuStatusKey(o)} reason={o.last_down_reason} withLabel />
              <span className="ml-auto font-mono-num text-xs whitespace-nowrap text-muted">{ponLabel(o.slot, o.port, o.onu_index)}</span>
            </div>
            {/* Rx sama seperti kolom tabel desktop dan kartu Daftar ONU:
                pratinjau mobile tidak boleh menghilangkan signal-nya. */}
            <p className={`mt-2 flex items-center gap-1.5 ${mutedTextXs}`}>
              <span className="font-semibold tracking-wide">RX ONU</span>
              <OpticalBadge dbm={o.rx_power_dbm} status={onuStatusKey(o)} />
            </p>
          </MobileCard>
        )}
        empty="No ONUs registered on this OLT yet."
        emptyIcon={<ListBullets size={22} aria-hidden />}
        loadingText="Loading ONUs…"
        row={(o) => (
          <tr key={o.id}>
            <td>
              {/* Nama + serial number satu tautan 44px, pola sama dengan
                  tab Daftar ONU (probe tablet 0810: nama saja 18px). */}
              <Link to={`/onu/${o.id}`}
                    className={onuRowLink}>
                <span className={`block text-sm ${strongBreak} text-brand-text transition-colors duration-[var(--motion-hover)] ease-out motion-reduce:transition-none group-hover:underline`}>
                  {onuDisplayName(o)}
                </span>
                <span className={cellSubMono}>{o.serial_number}</span>
              </Link>
            </td>
            <td className="font-mono-num">{ponLabel(o.slot, o.port, o.onu_index)}</td>
            <td><StatusBadge status={onuStatusKey(o)} reason={o.last_down_reason} withLabel /></td>
            <td className="text-right"><OpticalBadge dbm={o.rx_power_dbm} status={onuStatusKey(o)} /></td>
          </tr>
        )}
      />
    </section>
  );
}

/** Tab Detail OLT: informasi dua kolom dari data detail yang sama, tabel
 *  pengaturan OLT (data tab Konfigurasi lama, hanya pengelola), dan
 *  pratinjau ONU. Kredensial tidak pernah dikirim backend ke frontend,
 *  jadi baris kredensial hanya menyatakan tersimpan terenkripsi. */
export function OltDetailTab({ d, oltId, isManager, onOpenOnuTab }: {
  d: Detail; oltId: number; isManager: boolean; onOpenOnuTab: () => void;
}) {
  const [editSettings, setEditSettings] = useState(false);
  const settingsQ = useQuery({
    queryKey: ["olt-settings", oltId],
    queryFn: () => api<OltSettings>(`/api/olts/${oltId}/settings`),
    enabled: isManager,
    /* Tabel pengaturan menyegar semenit (putaran 299):
       modal Edit settings menyegar kunci yang sama 15
       detik selagi terbuka, tetapi tabel di belakangnya
       lama membeku sesudah modal ditutup. */
    refetchInterval: 60_000,
  });
  /* Baris Save configuration membaca pengaturan lanjutan
     nyata: teks statis lama mengklaim simpan otomatis tiap
     jam walau sakelarnya mati atau intervalnya lain
     (putaran 273). */
  const advancedQ = useQuery({
    queryKey: ["advanced-settings"],
    queryFn: () => api<AdvancedSettings>("/api/olts/settings/advanced"),
    enabled: isManager,
    refetchInterval: 60_000,
  });
  const extra = settingsQ.data;
  const totalCapacity = oltTotalCapacity(d);
  const autoSaveValue = advancedQ.data
    ? advancedQ.data.auto_save_config_enabled
      ? `Every ${nf.format(advancedQ.data.auto_save_config_minutes)} ${pluralUnit("minute", advancedQ.data.auto_save_config_minutes)} automatically, or on demand`
      : "On demand only (automatic save off)"
    : advancedQ.isError ? "Automatic save setting could not be loaded" : "Automatic save setting not loaded yet";
  // Nilai teknis (IP, port, angka, versi) mono; nilai kalimat biasa
  // memakai huruf normal supaya tabel tidak terasa seperti keluaran CLI.
  // Nama, alamat manajemen, versi device lunak, dan sinkron terakhir
  // sudah tampil di Informasi OLT di atas; tabel ini hanya memuat
  // pengaturan yang belum terlihat di sana supaya halaman tidak
  // mengulang nilai yang sama dua kali.
  /* Nilai pengaturan: angka mono satuan sans untuk nilai
     ber-dBm; kode lain mono utuh, kata sans (putaran 163). */
  const settingValue = (value: string, mono: boolean, emptySr?: string) => {
    /* Strip pengaturan bersalinan sr-only per baris
       (putaran 211): sebab kosongnya beda per pengaturan
       (belum terbaca dari device vs memang tidak ada),
       strip polos menyamakan keduanya. */
    if (value === "—") return dashSr(emptySr ?? "not read yet");
    if (value.endsWith(" dBm")) {
      return <><span className="font-mono-num">{value.slice(0, -4)}</span> <span className={unitMuted}>dBm</span></>;
    }
    if (value.includes(" ONUs across ")) {
      const [onus, portsRaw] = value.split(" ONUs across ");
      const ports = (portsRaw ?? "").replace(/ PON ports?$/, "");
      const onusNum = Number(onus.replace(/,/g, ""));
      const portsNum = Number(ports.replace(/,/g, ""));
      return <><span className="font-mono-num">{onus}</span> {pluralUnit("ONU", onusNum)} across <span className="font-mono-num">{ports}</span> {pluralUnit("PON port", portsNum)}</>;
    }
    return mono ? <span className="font-mono-num">{value}</span> : value;
  };
  const settings: [string, string, boolean, string?][] = [
    ["CLI Protocol", d.cli_protocol === "ssh" ? "SSH" : d.cli_protocol === "telnet" ? "Telnet" : d.cli_protocol.toUpperCase(), true],
    ["CLI Port", String(d.cli_port), true],
    ["CLI Username", "Stored, not shown", false],
    ["CLI Password", "Stored encrypted", false],
    ["SNMP Port", String(d.snmp_port), true],
    ["SNMP Community", "Stored encrypted", false],
    /* Nilai spasi-saja dari device/settings adalah belum ada
       nilai, sama seperti penilaian orDashSr di Informasi OLT
       di atas: gerbang ?? lama meloloskannya sebagai sel
       kosong polos tanpa strip dan tanpa salinan sr-only
       sebab kosongnya (putaran 627). */
    ["System name (sysName)", d.sys_name?.trim() ? d.sys_name : "—", true, "not read from the device yet"],
    ["System location (sysLocation)", d.sys_location?.trim() ? d.sys_location : "—", false, "not read from the device yet"],
    /* Kapasitas adalah jumlah kapasitas per-PON (override
       per port ikut dihitung), bukan perkalian jumlah port
       dengan default yang mengabaikan override (putaran 273). */
    ["Capacity", d.pon_port_count > 0 ? `${nf.format(totalCapacity)} ONUs across ${nf.format(d.pon_port_count)} ${pluralUnit("PON port", d.pon_port_count)}` : "PON ports not detected yet", false],
    ["Save configuration", autoSaveValue, false],
    ...(extra ? ([
      // Maks ONU per port tidak diulang: baris Kapasitas di atas
      // sudah menyebutnya ("16 port PON × 128 ONU").
      ["Signal warning threshold", `${fmt1(extra.signal_warn_dbm)} dBm`, true],
      ["Signal critical threshold", `${fmt1(extra.signal_critical_dbm)} dBm`, true],
      ["Warn on Rx below", extra.reject_below_dbm === null ? "No warning" : `${fmt1(extra.reject_below_dbm)} dBm`, extra.reject_below_dbm !== null],
      ["NTP Servers", extra.ntp_servers.map((s) => s.trim()).filter(Boolean).join(", ") || "—", true, "no NTP servers recorded"],
      ["IPTV Module", extra.iptv_enabled ? "Active" : "Inactive", false],
      ["SNMP Traps", extra.snmp_traps_enabled ? "Active" : "Inactive", false],
      ["Connection note", extra.connection_note?.trim() ? extra.connection_note : "—", false, "no note"],
    ] as [string, string, boolean, string?][]) : []),
  ];
  return (
    <>
      <TabHead title="OLT Detail" />
      <section className={`entrance ${detailCardShell}`}>
        <h3 className={`mb-4 text-base ${strongInk}`}>OLT Information</h3>
        {/* 10 item: 5 kolom di desktop memberi dua baris penuh, 4 kolom
            menyisakan setengah baris kosong di bawah. */}
        {/* Celah grid MetaItem setoken grid MetaItem lain
            (gap-x-4 gap-y-3 di Configured, Daftar ONU, dan
            Graph Data): gap-x-6 gap-y-5 lama satu-satunya
            grid MetaItem yang lebih renggang dari keluarganya
            (putaran 181). */}
        <dl className="grid grid-cols-2 gap-x-4 gap-y-3 lg:grid-cols-5">
          <MetaItem label="Name">{oltNameOf(d)}</MetaItem>
          {/* Model kode mono seperti kepala Detail OLT dan
              permukaan OLT lain: vendor tetap sans
              (putaran 149). */}
          <MetaItem label="Model">{vendorLabel(d.vendor)} <span className="font-mono-num">{d.model}</span></MetaItem>
          {/* OLT nonaktif: status tersimpan beku dari sinkron
              terakhir, bukan keadaan kini (putaran 273). */}
          <MetaItem label="Status"><StatusBadge status={d.is_active ? d.status : "unknown"} withLabel />{!d.is_active && " Inactive"}</MetaItem>
          {/* Uptime UptimeValue bersama (putaran 165): angka mono
              kata sans, tak terbaca strip redup; sufiks terakhir
              hanya saat OLT tak online dan uptime memang terbaca. */}
          <MetaItem label="Uptime"><UptimeValue value={d.uptime_seconds} />{(!d.is_active || !oltStatusIs(d.status, "online")) && d.uptime_seconds !== null ? " (last)" : ""}</MetaItem>
          <MetaItem label="Management address" mono>{d.host}</MetaItem>
          <MetaItem label="Location">{orDashSr(d.location, "location not recorded yet")}</MetaItem>
          <MetaItem label="Owner">{orDashSr(d.owner_name, "owner not recorded yet")}</MetaItem>
          <MetaItem label="Credentials">Stored encrypted</MetaItem>
          <MetaItem label="Software version" mono>{orDashSr(d.software_version, "version not read yet")}</MetaItem>
          {/* Waktu berpasangan sebaris (putaran 253): kolom grid
              242px pada 1600px memuat absolut + relatif satu
              baris ±228px, sejajar nilai satu baris item lain;
              bentuk bertumpuk dua baris membuat baris grid ini
              satu-satunya yang menjulang. Di kolom sempit ia
              membungkus sesudah koma secara jujur. */}
          {/* Label mengikuti cap yang ditampilkan (putaran 289):
              last_sync_at adalah kontak sinkron mana pun, cap
              kesehatan adalah sinkron metriknya. */}
          {healthLatestAt(d.health_cli_at, d.health_snmp_at)
            ? <MetaItem label="Last metrics sync" mono><PairedTime inline iso={healthLatestAt(d.health_cli_at, d.health_snmp_at)} /></MetaItem>
            : <MetaItem label="Last sync" mono><PairedTime inline iso={d.last_sync_at} /></MetaItem>}
        </dl>
        {Boolean(d.last_error?.trim()) && (
          /* Kotak galat dalam kartu memakai NoticeBanner
             bersama: bentuk lama rounded-md px-3 py-2 tanpa
             bingkai adalah varian kotak ketiga di tab ini
             (putaran 111, migrasi komponen putaran 233).
             Nada mengikuti status (putaran 319): online
             parsial ber-last_error adalah peringatan. */
          <NoticeBanner tone={oltLastErrorTone(d.status)} className="mt-4">
            Last error: {d.last_error}
          </NoticeBanner>
        )}
      </section>

      {editSettings && <OltSettingsModal oltId={oltId} ponPorts={d.pon_ports} onClose={() => setEditSettings(false)} />}
      {isManager && (
        <section className={`entrance mt-6 ${detailCardShell}`}>
          {/* Kepala yang sama dengan pratinjau ONU di atas dan
              TabHead (gap-x-2.5 gap-y-3, putaran 193): gap-3
              lama satu-satunya kepala tab Detail OLT berjarak
              sebaris 12px. */}
          <div className="mb-4 flex flex-wrap items-center justify-between gap-x-2.5 gap-y-3">
            <h3 className={`text-base ${strongInk}`}>OLT Settings</h3>
            {/* Aksi kepala bagian setinggi aksi TabHead lain (md 42px):
              sm 40px lama satu-satunya aksi kepala bagian yang
              lebih pendek dari saudaranya (putaran 125). */}
            <Button variant="fiber" aria-haspopup="dialog" aria-expanded={editSettings} onClick={() => setEditSettings(true)}>Edit settings</Button>
          </div>
          {/* Mobile: label dan nilai bertumpuk seperti kartu mobile
              tabel lain. Tabel 38/62 persen lama satu-satunya
              tabel tab OLT tanpa varian mobile, nilai panjang
              membungkus rapat di kolom sempit (putaran 125). */}
          <dl className="lg:hidden">
            {settings.map(([label, value, mono, emptySr]) => (
              /* MetaItem bersama setoken Informasi OLT di tab
                 yang sama: label buatan tangan 12px semibold
                 lama bahasa kedua dalam satu tab (putaran 163). */
              <MetaItem key={label} label={label} mono={mono} className="border-b border-subtle py-2.5 last:border-b-0">
                {settingValue(value, mono, emptySr)}
              </MetaItem>
            ))}
            {settingsQ.isPending && Array.from({ length: 7 }, (_, i) => (
              <div key={i} aria-hidden className="border-b border-subtle py-2.5 last:border-b-0">
                {/* Bar setinggi baris aslinya (label text-xs 16px +
                    mt-0.5 + nilai text-sm 18px = 36px + py-2.5 +
                    garis = 57px): bar label 14px dan nilai 20px
                    berjarak 6px lama membuat tiap baris 4px lebih
                    tinggi dan daftar menyusut 28px saat baris
                    tambahan tiba (putaran 159). rounded-sm
                    setoken bar skeleton lain (putaran 129). */}
                <div className="h-5 w-32 max-w-full rounded-sm bg-sunken" />
                <div className="mt-0.5 h-[18px] w-44 max-w-full rounded-sm bg-sunken" />
              </div>
            ))}
          </dl>
          <div className={tableScrollLg}>
            {/* Tanpa modifier flush, sama dengan tabel dalam kartu
                Detail ONU (perintah pengguna 2026-12-05) dan tabel
                tab OLT lain: teks kepala dan baris zebra berinset
                bantalan sel, tidak menempel tepi pita kepala tabel. */}
            <table className={tblFixed}>
              <caption className="sr-only">OLT Settings</caption>
              <thead>
                <tr><th scope="col" className="w-[38%]">Setting</th><th scope="col">Value</th></tr>
              </thead>
              <tbody>
                {settings.map(([label, value, mono, emptySr]) => (
                  <tr key={label}>
                    <td className="text-muted">{label}</td>
                    <td className="break-words">{settingValue(value, mono, emptySr)}</td>
                  </tr>
                ))}
                {/* Baris tambahan mencerminkan tujuh baris extra
                    yang akan tiba: teks "Memuat…" sebaris lama
                    membuat tabel tumbuh tujuh baris dan mendorong
                    pratinjau ONU turun saat data tiba
                    (putaran 125). */}
                {settingsQ.isPending && Array.from({ length: 7 }, (_, i) => (
                  <tr key={i} aria-hidden>
                    <td><div className="h-5 w-40 max-w-full rounded-sm bg-sunken" /></td>
                    <td><div className="h-5 w-28 max-w-full rounded-sm bg-sunken" /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {settingsQ.isPending && (
            <p className="sr-only" role="status">Loading additional settings…</p>
          )}
          {settingsQ.isError && extra && (
            <StaleBanner className="mt-4" onRetry={() => settingsQ.refetch()} busy={settingsQ.isFetching} />
          )}
          {settingsQ.isError && !extra && (
            /* Pemberitahuan data belum lengkap memakai kotak
               banner bersama seperti galat daftar profil Preset
               putaran 110: teks merah polos lama terbaca catatan
               kaki di bawah tabel yang barisnya belum tampil
               (putaran 111). */
            /* gap-y-2 setoken StaleBanner di cabang slot yang
               sama, bukan gap-y-1 yang menempelkan tombol ke
               teks saat membungkus (putaran 179). */
            <NoticeBanner tone="down" flex className="mt-4">
              Additional settings failed to load, so their rows are not shown in this table yet.
              {/* Secondary di banner berwarna seperti StaleBanner:
                  quiet tenggelam di latar down banner ini
                  (putaran 113, aturan putaran 112). */}
              <Button size="sm" variant="secondary" aria-label="Try Again loading additional settings" onClick={(e) => void retryRestoringFocus(() => settingsQ.refetch(), e.currentTarget.closest("section, main"))} busy={settingsQ.isFetching}>Try Again</Button>
            </NoticeBanner>
          )}
          {/* Galat pengaturan lanjutan punya jalan coba lagi di
              tempat baris Save configuration dinyatakan, bukan
              hanya teks "could not be loaded" tanpa retry
              (putaran 285). */}
          {advancedQ.isError && !advancedQ.data && (
            <NoticeBanner tone="down" flex className="mt-4">
              The automatic save setting failed to load, so the Save configuration row above cannot show it yet.
              <Button size="sm" variant="secondary" aria-label="Try Again loading the automatic save setting" onClick={(e) => void retryRestoringFocus(() => advancedQ.refetch(), e.currentTarget.closest("section, main"))} busy={advancedQ.isFetching}>Try Again</Button>
            </NoticeBanner>
          )}
          <p className={`mt-4 ${mutedTextXs}`}>
            Passwords and SNMP communities are never shown, only stored encrypted; a new entry replaces the old one.
          </p>
        </section>
      )}

      <OnuPreview oltId={oltId} onOpenAll={onOpenOnuTab} />
    </>
  );
}
