import type { ReactNode } from "react";
import { stripShell } from "../ui/Card";
import { MetaSegments, monoNowrap, mutedText, titleSm } from "../crud";
import { LOAD_DOWN_PCT, LOAD_WARN_PCT, PctValue, cardStatusKind, fmtAgo, fmtDateTime, fmtPct, nf, oltDownAdjective, oltLastErrorTone, pluralUnit, ponLabel, normalizedCounts, oltStatusIs, ponStateIs } from "../data";
import type { OltDetail as Detail } from "../../lib/api";

/** Health Strip Detail OLT (AUDIT §5 Tahap 3, UX-04): ringkasan anomali di atas
 *  halaman, di bawah PageTitle dan di atas tab, supaya operator melihatnya
 *  sebelum menggulir ke tabel. Hanya memakai data `GET /api/olts/{id}/detail`
 *  yang sudah di-fetch halaman ini — tanpa endpoint baru, tanpa field API baru.
 *
 *  Ambang yang dipakai (semuanya sudah ada di kode, bukan karangan):
 *  - CPU/RAM: LOAD_DOWN_PCT/LOAD_WARN_PCT dari components/data, ambang
 *    yang sama dengan bar metrik Monitoring dan sel persen kartu OLT.
 *  - Port PON down: hanya oper_state down (dinilai ponStateIs, putaran 673). Nilai null berarti
 *    SNMP belum terbaca (bukan port mati): dihitung terpisah sebagai
 *    peringatan "status port belum terbaca", tidak pernah diklaim down.
 *  - Kartu offline: `cards[].status === "offline"` saja. Status kartu adalah
 *    token mentah `show card` (parser `zte_c320._parse_cards`, lowercased)
 *    yang kosakatanya tidak terverifikasi di repo, jadi nilai lain tidak
 *    ditebak sebagai sehat atau sakit.
 *  - ONU bermasalah: jumlah `onu_by_status` berkunci down menurut
 *    `ONU_STATUS` di components/data.tsx (offline, los, dying_gasp,
 *    power_off, unreachable). `disabled`/`unknown` bukan anomali.
 *  - `last_error` terisi tampil apa adanya; severitasnya mengikuti status
 *    (oltLastErrorTone, putaran 319): down saat tidak online, peringatan
 *    saat online parsial (satu protokol test_connection gagal).
 *  - `last_sync_at` null = belum pernah tersinkron; tanpa ambang kedaluwarsa
 *    karena tidak ada ambang staleness yang ditetapkan di mana pun.
 *
 *  Yang SENGAJA tidak dideteksi (datanya tidak ada di API detail):
 *  - Temperature tinggi: tidak ada ambang temperature di kode, backend, DESIGN.md, maupun
 *    PRD mana pun (lihat komentar `TempPill` di Dashboard.tsx) — mewarnai
 *    temperature tanpa ambang berarti mengarang.
 *  - Port uplink down: `uplink_ports` di API detail hanya daftar nama string;
 *    status link live hanya ada di query terpisah tab Interfaces
 *    (`GET /api/olts/{id}/interfaces`, satu sesi CLI per buka tab). Strip ini
 *    tidak memanggilnya supaya halaman tidak membuka sesi CLI tambahan.
 *  - Jalur CLI/SNMP terputus per protokol: API detail tidak membawa boolean
 *    `cli_ok`/`snmp_ok` terpisah; yang ada hanya `status` + `last_error`
 *    sebagai proksi (DECISIONS.md "Audit fitur SmartOLT" juga melarang
 *    menentukan status protokol dari string-matching pesan).
 */
type Severity = "down" | "warn";
/** `title` = teks lengkap untuk tooltip; bila kosong, `detail` yang dipakai.
 *  `detailNode` = bentuk tampil rincian bersegmen (MetaSegments atau nama
 *  port nowrap); `detail` teksnya tetap untuk tooltip. */
type Item = { severity: Severity; title: string; titleNode?: ReactNode; detail?: string; detailNode?: ReactNode; full?: string };

/* Daftar nama port/kartu utuh per nama: koma menempel pada nama
   sebelumnya, bungkus baris hanya jatuh antar nama. Tanpa ini nama
   seperti 1/3 patah sesudah garis miring di strip sempit. */
function nameList(names: string[], extraCount?: number): ReactNode {
  return (
    <>
      {names.map((n, i) => (
        <span key={n}>{i > 0 ? " " : ""}<span className={monoNowrap}>{n}{i < names.length - 1 ? "," : ""}</span></span>
      ))}
      {extraCount ? <> +<span className="font-mono-num">{extraCount}</span> more</> : ""}
    </>
  );
}

/** Dot status per severity (Tahap 3 Precision Utility, token baru): severitas
 *  hanya lewat dot kecil + teks — tanpa ikon besar, tanpa fill latar warna
 *  pekat; wadah strip netral di kedua keadaan. */
const DOT: Record<Severity, string> = {
  down: "bg-down",
  warn: "bg-warn",
};

/** Status ONU yang dihitung sebagai bermasalah, dengan label singkat untuk
 *  rincian strip. Kunci mengikuti enum `onus.status` (lihat `ONU_STATUS`). */
const ONU_DOWN_LABELS: Record<string, string> = {
  offline: "Offline",
  los: "LOS",
  dying_gasp: "Dying Gasp",
  power_off: "Power Off",
  unreachable: "Unreachable",
};

function loadItem(label: string, v: number | null): Item | null {
  if (v === null) return null;
  /* Persen PctValue bersama di judul dan rincian ambang
     (putaran 165): pemisahan fmtPct inline lama menyalin token
     angka mono satuan sans di sini; string title/detail tetap
     fmtPct untuk tooltip. */
  const pctNode = <>{label} <PctValue value={v} /></>;
  if (v >= LOAD_DOWN_PCT) return { severity: "down", title: `${label} ${fmtPct(v)}`, titleNode: pctNode, detail: `critical (≥ ${LOAD_DOWN_PCT}%)`, detailNode: <>critical (≥ <PctValue value={LOAD_DOWN_PCT} />)</> };
  if (v >= LOAD_WARN_PCT) return { severity: "warn", title: `${label} ${fmtPct(v)}`, titleNode: pctNode, detail: `high (≥ ${LOAD_WARN_PCT}%)`, detailNode: <>high (≥ <PctValue value={LOAD_WARN_PCT} />)</> };
  return null;
}

function collectItems(d: Detail): Item[] {
  const down: Item[] = [];
  const warn: Item[] = [];
  /* OLT nonaktif: status beku bukan keadaan kini dan strip
     tidak boleh mengaku All healthy (putaran 273). Status
     beku itu disebut sebagai status terakhir di item
     inactive, bukan item down tersendiri yang mengaku
     keadaan kini; OLT aktif memakai kata sifat jujur
     oltDownAdjective (offline dan unreachable beda sebab,
     putaran 285). */
  if (!d.is_active) warn.push({ severity: "warn", title: "OLT inactive", detail: `current status unknown; last status ${oltDownAdjective(d.status)}; showing last synced data` });
  /* Item tak terjangkau menyebut cakupan datanya seperti item
     nonaktif di atasnya (putaran 319): item turunan sesudahnya
     (CPU, port, kartu, ONU) menilai potret sinkron terakhir,
     dan strip ini terbaca sendiri oleh pembaca layar tanpa
     banner halaman di atasnya. */
  else if (!oltStatusIs(d.status, "online")) down.push({ severity: "down", title: `OLT ${oltDownAdjective(d.status)}`, detail: "showing last synced data" });
  const cpu = loadItem("CPU", d.cpu_pct);
  const ram = loadItem("RAM", d.ram_pct);
  for (const it of [cpu, ram]) if (it) (it.severity === "down" ? down : warn).push(it);
  /* Bacaan kesehatan belum pernah tiba bukan "sehat"
     (putaran 287): CPU/RAM null dan kedua cap kesehatan
     kosong selagi OLT online lama jatuh ke "All healthy"
     padahal tab Monitoring untuk data yang sama jujur
     menulis belum terbaca. */
  if (d.is_active && oltStatusIs(d.status, "online") && d.cpu_pct === null && d.ram_pct === null
      && !d.health_cli_at && !d.health_snmp_at) {
    warn.push({ severity: "warn", title: "Health metrics not read yet", detail: "CPU and RAM have not been read from the device" });
  } else if (d.is_active && oltStatusIs(d.status, "online") && (d.cpu_pct === null || d.ram_pct === null)) {
    /* Satu metrik belum terbaca bukan sehat (putaran 289):
       syarat F287-17 menuntut keduanya null dan cap kosong,
       jadi CPU null ber-RAM terbaca lolos ke All healthy. */
    const missing = [d.cpu_pct === null ? "CPU" : null, d.ram_pct === null ? "RAM" : null].filter(Boolean).join(" and ");
    warn.push({ severity: "warn", title: `${missing} not read yet`, detail: `${missing} was not returned at the last metrics sync` });
  }
  /* Bacaan lain yang belum pernah tiba bukan "sehat"
     (putaran 315, kelas F287-17/F289): temperature null,
     daftar kartu kosong, dan port PON belum terdeteksi lama
     lolos ke "All healthy" padahal KPI Temperature, tab
     Kartu, dan tab Port PON untuk data yang sama jujur
     menulis belum terbaca. Backend hanya menulis nilai
     yang benar-benar terbaca, jadi kosong berarti bacaan
     itu belum pernah berhasil, bukan keadaan sehat. */
  if (d.is_active && oltStatusIs(d.status, "online") && d.temperature_c === null) {
    warn.push({ severity: "warn", title: "Temperature not read yet", detail: "temperature was not returned at the last metrics sync" });
  }
  if (d.is_active && oltStatusIs(d.status, "online") && d.cards.length === 0) {
    warn.push({ severity: "warn", title: "Card list not read yet", detail: "no cards were read at the last sync" });
  }
  if (d.is_active && oltStatusIs(d.status, "online") && d.pon_ports.length === 0) {
    warn.push({ severity: "warn", title: "PON ports not detected yet", detail: "no PON ports were read at the last sync" });
  }
  /* ONU berstatus unknown bukan sehat (putaran 289): strip
     lama hanya menghitung status down, jadi armada yang
     belum terbaca statusnya mengaku All healthy. */
  const onuCounts = normalizedCounts(d.onu_by_status);
  const onuUnknown = onuCounts.unknown ?? 0;
  if (onuUnknown > 0) {
    warn.push({
      severity: "warn",
      title: `Status of ${nf.format(onuUnknown)} ${pluralUnit("ONU", onuUnknown)} not read yet`,
      titleNode: <>Status of <span className="font-mono-num">{nf.format(onuUnknown)}</span> {pluralUnit("ONU", onuUnknown)} not read yet</>,
    });
  }
  // Port kosong (belum ada ONU terpasang) memang down secara fisik dan
  // bukan gangguan: enumerasi port kini lengkap dari device, jadi
  // hanya port down yang punya ONU yang layak jadi peringatan. Port
  // kosong tetap tampil apa adanya di tab Port PON.
  const ponDown = d.pon_ports.filter((p) => ponStateIs(p.oper_state, "down") && p.onu_count > 0);
  if (ponDown.length > 0) {
    const names = ponDown.slice(0, 3).map((p) => ponLabel(p.slot, p.port));
    down.push({
      severity: "down",
      /* Satuan mengikuti hitungan (putaran 249): "1 PON ports"
         salah jamak sesudah aplikasi berbahasa Inggris, sama
         seperti satuan kapsul Logs putaran 248. */
      title: `${nf.format(ponDown.length)} ${pluralUnit("PON port", ponDown.length)} inactive`,
      titleNode: <><span className="font-mono-num">{nf.format(ponDown.length)}</span> {pluralUnit("PON port", ponDown.length)} inactive</>,
      /* Nama port diawali kata "port": tanpa itu "1 port PON tidak
         aktif 1/2/2" terbaca seperti hitungan ganda. */
      detail: ponDown.length > 3 ? `ports ${names.join(", ")} +${ponDown.length - 3} more` : `${pluralUnit("port", ponDown.length)} ${names.join(", ")}`,
      detailNode: <>{pluralUnit("port", ponDown.length)} {nameList(names, ponDown.length > 3 ? ponDown.length - 3 : undefined)}</>,
    });
  }
  const ponUnknown = d.pon_ports.filter((p) => !ponStateIs(p.oper_state, "up") && !ponStateIs(p.oper_state, "down") && p.onu_count > 0);
  if (ponUnknown.length > 0) {
    const names = ponUnknown.slice(0, 3).map((p) => ponLabel(p.slot, p.port));
    warn.push({
      severity: "warn",
      title: `Status of ${nf.format(ponUnknown.length)} ${pluralUnit("PON port", ponUnknown.length)} not read yet`,
      titleNode: <>Status of <span className="font-mono-num">{nf.format(ponUnknown.length)}</span> {pluralUnit("PON port", ponUnknown.length)} not read yet</>,
      detail: ponUnknown.length > 3 ? `ports ${names.join(", ")} +${ponUnknown.length - 3} more` : `${pluralUnit("port", ponUnknown.length)} ${names.join(", ")}`,
      detailNode: <>{pluralUnit("port", ponUnknown.length)} {nameList(names, ponUnknown.length > 3 ? ponUnknown.length - 3 : undefined)}</>,
    });
  }
  const cardsDown = d.cards.filter((c) => cardStatusKind(c.status) === "offline");
  /* Kartu berstatus di luar kosakata dikenal bukan sehat
     (putaran 287): tab Kartu menampilkannya "Unknown",
     strip lama melewatkannya diam-diam. */
  const cardsUnknown = d.cards.filter((c) => cardStatusKind(c.status) === "unknown");
  if (cardsUnknown.length > 0) {
    const slots = cardsUnknown.map((c) => String(c.slot));
    warn.push({
      severity: "warn",
      title: `Status of ${nf.format(cardsUnknown.length)} ${pluralUnit("card", cardsUnknown.length)} not known yet`,
      titleNode: <>Status of <span className="font-mono-num">{nf.format(cardsUnknown.length)}</span> {pluralUnit("card", cardsUnknown.length)} not known yet</>,
      detail: `${pluralUnit("slot", cardsUnknown.length)} ${slots.join(", ")}`,
      detailNode: <>{pluralUnit("slot", cardsUnknown.length)} {nameList(slots)}</>,
    });
  }
  if (cardsDown.length > 0) {
    const slots = cardsDown.map((c) => String(c.slot));
    down.push({
      severity: "down",
      /* "1 cards offline" pada tangkapan sebelum 249: kartu dan
         slotnya mengikuti hitungan yang sama (putaran 249). */
      title: `${nf.format(cardsDown.length)} ${pluralUnit("card", cardsDown.length)} offline`,
      titleNode: <><span className="font-mono-num">{nf.format(cardsDown.length)}</span> {pluralUnit("card", cardsDown.length)} offline</>,
      detail: `${pluralUnit("slot", cardsDown.length)} ${slots.join(", ")}`,
      detailNode: <>{pluralUnit("slot", cardsDown.length)} {nameList(slots)}</>,
    });
  }
  /* Spasi-saja bukan galat (putaran 621): strip tidak boleh
     mengumumkan Last error berdetail kosong. */
  if (d.last_error?.trim()) {
    const msg = d.last_error;
    /* Severitas mengikuti status (putaran 319, helper
       oltLastErrorTone): OLT online ber-last_error adalah
       test_connection parsial — terjangkau tetapi satu
       protokol gagal — jadi peringatan, bukan down yang
       bertabrakan dengan lencana Online di kepala halaman. */
    const severity = oltLastErrorTone(d.status);
    (severity === "down" ? down : warn).push({
      severity,
      title: "Last error",
      detail: msg,
      full: msg,
    });
  }
  // Urutan tetap menurut urgensi (LOS cable putus paling dulu), bukan urutan
  // kunci objek dari backend yang berubah antar muat: strip pernah terbaca
  // "LOS 1 · Dying Gasp 22" lalu "Dying Gasp 22 · LOS 1" pada data sama.
  const onuDown = ["los", "dying_gasp", "power_off", "offline", "unreachable"]
    .filter((k) => (onuCounts[k] ?? 0) > 0)
    .map((k) => ({ label: ONU_DOWN_LABELS[k], n: onuCounts[k] }));
  const onuDownTotal = onuDown.reduce((s, e) => s + e.n, 0);
  if (onuDownTotal > 0) {
    // LOS berarti serat putus: severitas down (titik merah), sejajar
    // banner LOS di Dashboard. Tanpa LOS cukup peringatan.
    const hasLos = (onuCounts.los ?? 0) > 0;
    (hasLos ? down : warn).push({
      severity: hasLos ? "down" : "warn",
      title: `${nf.format(onuDownTotal)} ${pluralUnit("ONU", onuDownTotal)} with issues`,
      titleNode: <><span className="font-mono-num">{nf.format(onuDownTotal)}</span> {pluralUnit("ONU", onuDownTotal)} with issues</>,
      detail: onuDown.map((e) => `${e.label} ${nf.format(e.n)}`).join(" · "),
      /* Segmen MetaSegments: pemisah tidak menggantung di ujung
         baris dan pasangan label-angka ("Dying Gasp 91") tidak
         patah di tengah saat strip membungkus di mobile. */
      detailNode: (
        <MetaSegments segments={onuDown.map((e) => (
          <span key={e.label} className="whitespace-nowrap">{e.label} <span className="font-mono-num">{nf.format(e.n)}</span></span>
        ))} />
      ),
    });
  }
  if (d.last_sync_at === null) warn.push({ severity: "warn", title: "Never synced yet" });
  // Umur health per sumber: nilai CPU atau temperature lama tidak boleh tampil
  // segar hanya karena sinkron bersama baru jalan. Ambang 45 menit sama
  // dengan tiga siklus metrik 15 menit yang terlewat.
  const stale = (iso: string | null | undefined) =>
    iso != null && Date.now() - new Date(iso).getTime() > 45 * 60_000;
  if (stale(d.health_cli_at)) {
    warn.push({ severity: "warn", title: "Stale CLI metrics", detail: `last read ${fmtDateTime(d.health_cli_at ?? null)} (${fmtAgo(d.health_cli_at ?? null)})`, detailNode: <>last read <span className="font-mono-num">{fmtDateTime(d.health_cli_at ?? null)}</span> (<span className="font-mono-num">{fmtAgo(d.health_cli_at ?? null)}</span>)</> });
  }
  if (stale(d.health_snmp_at)) {
    warn.push({ severity: "warn", title: "Stale SNMP metrics", detail: `last read ${fmtDateTime(d.health_snmp_at ?? null)} (${fmtAgo(d.health_snmp_at ?? null)})`, detailNode: <>last read <span className="font-mono-num">{fmtDateTime(d.health_snmp_at ?? null)}</span> (<span className="font-mono-num">{fmtAgo(d.health_snmp_at ?? null)}</span>)</> });
  }
  return [...down, ...warn];
}

export function OltHealthStrip({ d }: { d: Detail }) {
  const items = collectItems(d);
  const online = normalizedCounts(d.onu_by_status).online ?? 0;
  if (items.length === 0) {
    return (
      /* gap-x-1.5 gap-y-0.5 setoken klaster titik-judul-rincian
         strip tidak sehat di bawahnya: gap-2 rata lama membuat
         titik sehat 8px dari judulnya dan hitungan 8px dari
         judul, padahal pasangan yang sama di strip bermasalah
         berjarak 6px (putaran 231). */
      <div className={`entrance mb-6 flex flex-wrap items-center gap-x-1.5 gap-y-2 ${stripShell}`} role="status">
        <span className="size-2 shrink-0 rounded-full bg-up" aria-hidden />
        <span className={titleSm}>All healthy</span>
        <span className={mutedText}>
          {d.onu_count === 0 ? "no ONUs yet" : <><span className="font-mono-num">{nf.format(online)}</span> of <span className="font-mono-num">{nf.format(d.onu_count)}</span> {pluralUnit("ONU", d.onu_count)} online</>}
        </span>
      </div>
    );
  }
  return (
    <div
      className={`entrance mb-6 flex flex-wrap items-center gap-x-5 gap-y-3 ${stripShell}`}
      role="status"
    >
      {items.map((it) => (
        /* Rincian membungkus, tidak terpotong elipsis: strip ini
           tampil di mobile juga, dan sentuhan tidak punya tooltip
           untuk memulihkan rincian yang terpotong. */
        <span key={it.title} className="inline-flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1" title={it.full && it.full !== it.detail ? it.full : undefined}>
          <span className={`size-2 shrink-0 rounded-full ${DOT[it.severity]}`} aria-hidden />
          <span className="text-sm font-semibold whitespace-nowrap text-ink">{it.titleNode ?? it.title}</span>
          {(it.detailNode ?? it.detail) && <span className="min-w-0 text-sm break-words text-muted">{it.detailNode ?? it.detail}</span>}
          {/* Rincian yang dipotong elipsis (pesan kesalahan
              terakhir di atas 100 karakter) membawa teks penuhnya
              sebagai salinan sr-only (putaran 207): title saja
              tidak terbaca pembaca layar maupun sentuhan, dan
              sisa pesan kesalahan adalah bahan penelusurannya. */}
          {it.full && it.full !== it.detail && <span className="sr-only">Full message: {it.full}</span>}
        </span>
      ))}
    </div>
  );
}
