import { Broadcast } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, errText, type OltCard, type PonPort, type Zone } from "../../lib/api";
import { DONE, useJob } from "../../lib/jobs";
import { Confirm, Drawer, Field, FilterStateNote, MetaSegments, MobileCard, TableCard, UsageBar, cardActions, cardMetaNext, cardTitle, dashSr, input, monoInput, monoNowrap, mutedText, mutedTextXs } from "../crud";
import { PairedTime, TempValue, fmt1, fmtAgo, fmtDateTime, nf, pluralUnit, ponLabel } from "../data";
/* Status port memakai kapsul ui yang sama dengan status ONU/OLT
   lain (putaran 138), bukan teks polos data.tsx. */
import { StatusBadge } from "../ui/StatusBadge";
import { OpticalBadge } from "../ui/OpticalBadge";
import { TabHead } from "./TabHead";
import { Button } from "../ui/button";
import { useToast } from "../ui/Toast";

/** Tabel port PON Detail OLT. Kolom mengikuti prototipe: status, jumlah ONU
 *  online, beban kapasitas, rata-rata signal, Tx, temperature, maks ONU. Aksi
 *  Atur (maks ONU), Ubah zone, dan Reboot ONU hanya pengelola dan memakai
 *  endpoint backend 2026-12-02. Status port tiga keadaan jujur: oper_state
 *  "up" = Online, "down" = Offline, null (SNMP belum terbaca) = Belum
 *  diketahui, bukan Offline. */
const ponStatus = (p: PonPort) => (p.oper_state === "up" ? "online" : p.oper_state === "down" ? "offline" : "unknown");
/* admin_state null (port terdeteksi dari posisi ONU sebelum
   bacaan admin-nya tiba) bukan "enabled": tombol Enable/Disable
   lama mengaku Disable untuk port yang keadaan adminnya belum
   pernah terbaca, dan konfirmasinya mengirim disable seolah
   port itu terbukti aktif (kelas cacat boolean null putaran
   259). Keadaan belum terbaca dinyatakan apa adanya dan aksi
   admin terhalang berpenjelasan sampai sinkron membacanya. */
const ponAdminKnown = (p: PonPort) => p.admin_state === "enabled" || p.admin_state === "disabled";
export function OltPonTable({ ports, cards = [], oltId, isManager, onSync, syncing = false, inactive = false }: {
  ports: PonPort[]; cards?: OltCard[]; oltId: number; isManager: boolean;
  /** Aksi keadaan kosong: port belum tersinkron hanya sembuh lewat
      Sinkronkan kepala halaman, jadi tombolnya ikut tampil di
      keadaan kosongnya (pola UnreachableTab). */
  onSync?: () => void; syncing?: boolean;
  /* OLT nonaktif: job admin/reboot/sinkron ditolak 409
     backend, jadi aksinya terhalang berpenjelasan;
     Configure dan Change zone (DB murni) tetap boleh
     (putaran 273). */
  inactive?: boolean;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [configure, setConfigure] = useState<PonPort | null>(null);
  const [maxOnus, setMaxOnus] = useState("");
  const [zoneFor, setZoneFor] = useState<PonPort | null>(null);
  const [zoneId, setZoneId] = useState("");
  const [rebootFor, setRebootFor] = useState<PonPort | null>(null);
  const [adminFor, setAdminFor] = useState<PonPort | null>(null);
  const [adminJob, setAdminJob] = useState<{ id: number; pon: PonPort; enabled: boolean } | null>(null);
  const zones = useQuery({ queryKey: ["zones"], queryFn: () => api<Zone[]>("/api/zones"), enabled: isManager });
  const invalidate = () => qc.invalidateQueries({ queryKey: ["olts", oltId, "detail"] });
  const patch = useMutation({
    mutationFn: (v: { p: PonPort; body: unknown }) =>
      api(`/api/olts/${oltId}/pon-ports/${v.p.slot}/${v.p.port}`, { method: "PATCH", json: v.body }),
    onSuccess: () => { invalidate(); toast.success("PON port saved"); setConfigure(null); },
  });
  const changeZone = useMutation({
    mutationFn: (v: { p: PonPort; zone_id: number | null }) =>
      api<{ updated_onus: number }>(`/api/olts/${oltId}/pon-ports/${v.p.slot}/${v.p.port}/zone`,
        { method: "POST", json: { zone_id: v.zone_id } }),
    onSuccess: (r) => { invalidate(); toast.success(`Zone changed for ${r.updated_onus} ${pluralUnit("ONU", r.updated_onus)}`); setZoneFor(null); },
  });
  const reboot = useMutation({
    mutationFn: (p: PonPort) =>
      api<{ queued: number; skipped: number }>(`/api/olts/${oltId}/pon-ports/${p.slot}/${p.port}/reboot-onus`, { method: "POST", json: { confirm: true } }),
    onSuccess: (r) => { toast.success(`${nf.format(r.queued)} ${pluralUnit("reboot", r.queued)} queued, ${nf.format(r.skipped)} skipped`); setRebootFor(null); },
  });
  /* Aktif/nonaktif admin port PON lewat job pon_port_admin
     (perintah pemilik 2026-12-09): dialog konfirmasi menutup
     saat job antre, lalu job ditonton sampai selesai supaya
     keadaan port yang tampil adalah keadaan terbukti dari
     device, bukan tebakan sesudah klik. */
  const setAdmin = useMutation({
    mutationFn: (v: { p: PonPort; enabled: boolean }) =>
      api<{ job_id: number }>(`/api/olts/${oltId}/pon-ports/${v.p.slot}/${v.p.port}/admin`,
        /* Shutdown PON wajib confirm:true di server (putaran
           274 A274-5); mutasi ini hanya jalan dari dialog
           konfirmasi admin PON. Mengaktifkan tidak butuh. */
        { method: "POST", json: { enabled: v.enabled, ...(v.enabled ? {} : { confirm: true }) } }),
    onSuccess: (r, v) => { setAdminJob({ id: r.job_id, pon: v.p, enabled: v.enabled }); setAdminFor(null); },
  });
  const adminJobState = useJob(adminJob?.id ?? null);
  /* Galat baca status job menghentikan polling useJob: tanpa
     cabang ini tombol Enable/Disable berputar selamanya tanpa
     toast (putaran 253, pola penjaga job lain di tab ini). */
  useEffect(() => {
    if (adminJob && adminJobState.isError) {
      toast.error(`PON port ${ponLabel(adminJob.pon.slot, adminJob.pon.port)} failed to ${adminJob.enabled ? "enable" : "disable"}: ${adminJobState.error.message}`);
      invalidate();
      setAdminJob(null);
    }
  }, [adminJobState.isError]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (adminJob && adminJobState.data && DONE.has(adminJobState.data.status)) {
      const label = ponLabel(adminJob.pon.slot, adminJob.pon.port);
      if (adminJobState.data.status === "success") {
        toast.success(`PON port ${label} ${adminJob.enabled ? "enabled" : "disabled"}`);
      } else {
        toast.error(`PON port ${label} failed to ${adminJob.enabled ? "enable" : "disable"}${adminJobState.data.error_message ? `: ${adminJobState.data.error_message}` : ""}`);
      }
      invalidate();
      setAdminJob(null);
    }
  }, [adminJobState.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const adminBusyFor = (p: PonPort) =>
    (setAdmin.isPending && setAdmin.variables?.p.id === p.id)
    || (adminJob !== null && adminJob.pon.id === p.id);
  const query = { isPending: false, isError: false, error: null, data: ports, refetch: () => {} };
  /* Port dipisah per board (slot kartu), bukan satu daftar
     panjang (perintah pemilik 2026-12-08): operator membaca
     keadaan per kartu layanan, dan kartu offline langsung
     terlihat dari kepala kelompoknya. Urutan slot dan port
     menaik; kartu dicocokkan dari daftar kartu detail. */
  const cardBySlot = new Map(cards.map((c) => [c.slot, c]));
  const groups = [...new Set(ports.map((p) => p.slot))].sort((a, b) => a - b)
    .map((slot) => ({
      slot,
      card: cardBySlot.get(slot),
      ports: ports.filter((p) => p.slot === slot).sort((a, b) => a.port - b.port),
    }));
  /* Maks ONU: kosong sah (ikut pengaturan OLT), selain itu bilangan
     bulat 1 sampai 256. Isian number di peramban tidak cukup: nilai
     seperti 0, 999, atau 1,5 tetap lolos ketikan, jadi Simpan mati
     dengan galat per isian sampai nilainya sah. */
  const maxOnusTrim = maxOnus.trim();
  const maxOnusRangeValid = maxOnusTrim === ""
    || (/^\d+$/.test(maxOnusTrim) && Number(maxOnusTrim) >= 1 && Number(maxOnusTrim) <= 256);
  /* Kapasitas di bawah jumlah ONU yang sudah terpasang
     ditolak backend sebagai konflik umum: tahan di isian
     dengan hitungan baris PON ini (putaran 267). Penjaga
     backend juga menilai ONU ID terbesar, yang tidak
     dikirim API baris ini, jadi bagian itu tetap dijaga
     server. */
  const belowCount = maxOnusRangeValid && configure !== null && maxOnusTrim !== ""
    && Number(maxOnusTrim) < configure.onu_count;
  const maxOnusValid = maxOnusRangeValid && !belowCount;
  /* Perbandingan berubah memakai nilai kanonis: " 0128 "
     adalah 128 yang sama dengan tersimpan, bukan perubahan
     yang menghidupkan Simpan untuk mengirim nilai yang sama
     (putaran 271). */
  const maxOnusUnchanged = configure !== null && maxOnusRangeValid
    && (maxOnusTrim === "" ? configure.max_onus == null : Number(maxOnusTrim) === configure.max_onus);
  const maxOnusError = !maxOnusRangeValid
    ? "Max ONUs per port must be 1 to 256, or empty."
    : belowCount
      ? `Capacity ${maxOnusTrim} is smaller than the ${configure?.onu_count} ONUs already on this PON. Move the ONUs first before lowering the capacity.`
      : undefined;
  // Kolom Tx/Temperature hanya tampil bila device melaporkan nilainya pada
  // port mana pun: dua kolom strip penuh terlihat belum selesai dan
  // memakan ruang napas tabel. Begitu ada bacaan, kolomnya kembali.
  const hasTx = ports.some((p) => p.tx_power_dbm !== null);
  const hasTemp = ports.some((p) => p.temperature_c !== null);
  // Lebar kolom berjumlah 100% saat Aksi tampil: Aksi mengambil sisa
  // supaya tiga tombolnya sebaris (sekitar 275px termasuk bantalan
  // sel), kolom lain menyusut saat Tx/Temperature ikut tampil. Kelas ditulis
  // literal (Tailwind tidak memindai interpolasi dinamis).
  /* Status rata tengah setoken kolom status Kartu OLT dan Daftar
     ONU di halaman yang sama. Lebarnya 10% di lg dan 12% mulai
     xl: di bawah 2xl status tampil ikon saja (putaran 163)
     sehingga 13% lama tidak lagi dibutuhkan pill berlabelnya,
     dan mulai 2xl pill 138px muat di 12% dari lebar isi maksimum
     1440px. Satu persennya di lg untuk kepala ONU dan Rx di
     bawah (putaran 255): isi kolomnya 66px di lg, kepala STATUS
     ±48px dan ikon 24px tetap muat. */
  const statusClass = "w-[10%] text-center xl:w-[12%]";
  /* Kepala Temperature satu kata butuh ±108px termasuk bantalan
     sel: lebar 7% lama (±71px di lg, ±100px di lebar isi
     maksimum) membuatnya meluber menimpa kepala Tx di lg dan
     menempel di desktop, pola yang sama dengan kepala
     Temperature daftar OLT (putaran 244). Lebar tabel di lg
     944px (isi 1440 maks, bantalan halaman lg 64px + frame
     16px), jadi 11% putaran 245 hanya 104px dan kata itu
     masih meluber 4px di lg; kini 12% di lg (113px) dan 10%
     mulai xl, satu baris (putaran 247; pendanaan lebar lg
     diatur ulang putaran 255 di bawah). */
  /* Kepala ONUs online · installed (±170px) di kolom ONU 9% lg
     (isi ±57px) membungkus tiga baris dan kepala Average signal
     (±105px) di Rx 8% (isi ±47px) dua baris sempit, sehingga
     kepala tabel Tx+Temperature setinggi tiga baris (75px) di lg
     melawan bar skeletonnya 59px dan kepala lain dua baris.
     ONU 13% (isi 95px) dan Rx 12% (isi 85px) di lg membuat
     keduanya dua baris setoken kepala lain; ruangnya dari Status
     1% di atas dan Aksi 32% menjadi 25% (236px di lg, isi 208px:
     empat tombolnya tetap membungkus dua baris, baris pertama
     Configure + Change zone ±192px). Kelas xl tidak berubah
     supaya desktop 1600px dan 2xl tidak regresi (putaran 255). */
  const aksiClass = hasTx && hasTemp ? "w-[25%] text-right xl:w-[31%]"
    : hasTx ? "w-[35%] text-right xl:w-[34%]"
    : hasTemp ? "w-[32%] text-right"
    : "w-[35%] text-right xl:w-[34%]";
  const onuClass = hasTx && hasTemp ? "w-[13%] text-right xl:w-[10%]" : hasTx || hasTemp ? "w-[12%] text-right" : "w-[15%] text-right";
  const rxClass = hasTx && hasTemp ? "w-[12%] text-right xl:w-[9%]" : hasTx || hasTemp ? "w-[13%] text-right" : "w-[14%] text-right";
  const syncClass = hasTx && hasTemp ? "w-[10%] text-right" : hasTx ? "w-[12%] text-right" : hasTemp ? "w-[13%] text-right" : "w-[14%] text-right";
  /* Satu daftar aksi, dua rupa: baris tabel memakai teks tenang
     (quiet/dangerQuiet) sebaris seperti tabel settings, kartu mobile
     memakai tombol berbingkai dalam grid dua kolom dua baris
     (Atur, Ubah zone, Aktifkan/Nonaktifkan, Reboot ONU). */
  const actions = (p: PonPort, inCard: boolean) => isManager ? (
    /* Empat tombol sm terukur ±357px termasuk bantalan tombol:
       ruang isi kolom Aksi hanya ±208px di lg (25% putaran 255)
       dan ±339px di xl, jadi flex-nowrap lama meluber ke kiri
       menimpa Last sync (putaran 253). Membungkus dua baris pola
       Resend VLAN; di 2xl kolomnya ±392px dan tombol kembali
       sebaris. */
    <div className={inCard ? cardActions : "flex flex-wrap items-center justify-end gap-x-1 gap-y-2"}>
      <Button size="sm" variant={inCard ? "secondary" : "quiet"} className={inCard ? "w-full" : ""}
              aria-label={`Configure PON ${ponLabel(p.slot, p.port)}`}
              onClick={() => { setConfigure(p); setMaxOnus(p.max_onus ? String(p.max_onus) : ""); }}>Configure</Button>
      <Button size="sm" variant={inCard ? "secondary" : "quiet"} className={inCard ? "w-full" : ""}
              aria-label={`Change zone for PON ${ponLabel(p.slot, p.port)}`}
              onClick={() => { setZoneFor(p); setZoneId(""); }}>Change zone</Button>
      {/* Admin port: label mengikuti keadaan admin terbukti
          device. Nonaktifkan memutus semua ONU di port ini,
          jadi dialog konfirmasinya menyebut jumlah ONU online;
          Aktifkan mengembalikan port menerima ONU. */}
      <Button size="sm" variant={inCard ? (p.admin_state === "disabled" || !ponAdminKnown(p) ? "secondary" : "danger") : (p.admin_state === "disabled" || !ponAdminKnown(p) ? "quiet" : "dangerQuiet")}
              className={inCard ? "w-full" : ""} busy={adminBusyFor(p)} blocked={inactive || !ponAdminKnown(p)}
              aria-label={inactive
                ? `Enable or disable PON ${ponLabel(p.slot, p.port)}: this OLT is inactive`
                : !ponAdminKnown(p)
                ? `Enable or disable PON ${ponLabel(p.slot, p.port)}: admin status not read yet`
                : p.admin_state === "disabled"
                  ? `Enable PON ${ponLabel(p.slot, p.port)}`
                  : `Disable PON ${ponLabel(p.slot, p.port)}`}
              onClick={() => setAdminFor(p)}>{!ponAdminKnown(p) ? "Enable/Disable" : p.admin_state === "disabled" ? "Enable" : "Disable"}</Button>
      {/* Reboot satu port memutus semua pelanggan di port itu: garis
          rose, terbedakan dari Atur dan Ubah zone yang rutin. Port
          tanpa ONU online tidak punya yang di-reboot: tombol
          terhalang berpenjelasan (klik membuka dialog sebabnya),
          bukan mati ber-title yang tidak tampil di sentuh dan bukan
          job kosong yang hasilnya 0 diantrekan. */}
      <Button size="sm" variant={inCard ? "danger" : "dangerQuiet"} className={inCard ? "w-full" : ""}
              blocked={inactive || p.online_count === 0}
              aria-label={inactive ? `Reboot ONUs on PON ${ponLabel(p.slot, p.port)}: this OLT is inactive` : p.online_count === 0 ? `Reboot ONUs on PON ${ponLabel(p.slot, p.port)}: no ONUs online on this port` : `Reboot ONUs on PON ${ponLabel(p.slot, p.port)}`}
              onClick={() => setRebootFor(p)}>Reboot ONUs</Button>
    </div>
  ) : null;
  /* Satu tabel per board: kolom, kartu mobile, dan baris yang
     sama untuk semua kelompok; yang berbeda hanya datanya. */
  const ponTable = (data: PonPort[], caption: string) => (
      <TableCard
          caption={caption}
          query={{ ...query, data }}
          cardPageSize={12}
          /* Sel ONU tiga baris (hitungan lh20 + mt-1 + bar 7px
             + mt-1 + kapasitas lh16 = 51px) membuat pitch
             baris 78px (51 + bantalan td 26 + garis bawah 1px):
             bar tall 62px lama 15px lebih pendek per baris
             (putaran 151, garis sel putaran 156).
             PairedTime dua baris di bawahnya. */
          /* Baris pengelola membungkus aksinya dua baris di
             bawah 2xl (pitch ±115px, bar 111px); baca-saja
             tanpa aksi tetap pitch sel ONU 78px (putaran 253). */
          skeletonRowClass={isManager
            ? (hasTx && hasTemp ? "h-[111px] 2xl:h-[79px]" : "h-[111px] 2xl:h-[74px]")
            : (hasTx && hasTemp ? "h-[94px] 2xl:h-[79px]" : hasTx || hasTemp ? "h-[94px] xl:h-[79px] 2xl:h-[74px]" : "h-[79px] xl:h-[74px]")}
          skeletonHeadClass={hasTx && hasTemp ? "h-[59px]" : "h-[59px] xl:h-[43px]"}
          /* Kartu mobile pengelola membawa empat tombol dua
             baris (262px: bantalan 42 + judul 22 + bar 15 +
             meta 71 + aksi dua baris 112 sesudah blok aksi
             mt-4 putaran 170); tanpa aksi 150px
             (42 + 22 + 15 + 71 = 150; 151px lama 1px berlebih
             dari pembulatan meta, putaran 159). */
          cardSkeletonHeight={isManager ? 262 : 150}
          columns={[
                    { label: "PON", className: hasTx || hasTemp ? "w-[8%]" : "w-[11%]" },
                    { label: "Status", className: statusClass },
                    { label: "ONUs online · installed", className: onuClass },
                    { label: "Average signal", className: rxClass },
                    ...(hasTx ? [{ label: "Tx", className: hasTemp ? "w-[10%] text-right" : "w-[9%] text-right" }] : []),
                    ...(hasTemp ? [{ label: "Temperature", className: "w-[12%] text-right whitespace-nowrap xl:w-[10%]" }] : []),
                    { label: "Last sync", className: syncClass },
                    ...(isManager ? [{ label: "Actions", className: aksiClass }] : [])]}
          card={(p) => (
            <MobileCard key={p.id}>
              {/* Kepala kartu gap-3 setoken kartu mobile lain
                  (putaran 139). */}
              <div className="flex items-center justify-between gap-3">
                {/* Judul cardTitle bersama (putaran 235): label PON
                    mono sebaris dengan lencana statusnya, pembungkus
                    items-center dipertahankan seperti kartu Slot. */}
              <span className={`font-mono-num ${cardTitle}`}>{ponLabel(p.slot, p.port)}</span>
                <StatusBadge status={ponStatus(p)} withLabel />
              </div>
              {/* Bar pangsa online dari terpasang, sama seperti desktop;
                  kapasitas disebut teks, bukan penyebut bar. */}
              <p className="mt-2"><UsageBar used={p.onu_count} capacity={p.capacity} active={p.online_count} /></p>
              {/* Dua baris segmen tetap seperti meta ONU Types
                  (putaran 94): satu baris lima segmen membiarkan
                  pemisah membuka baris bungkus sebagai yatim, dan
                  pemisah tulisan tangan ikut dibunyikan pembaca
                  layar. Kata sans, angka mono per segmen. */}
              {/* Antar meta 4px setoken sel desktopnya (bar ke
                  teks kapasitas mt-1) dan meta kartu lain:
                  mt-1.5 lama satu-satunya celah 6px di kartu ini
                  (putaran 139). */}
              <p className={cardMetaNext}>
                <MetaSegments segments={[
                  <span key="on" className="whitespace-nowrap">{p.onu_count === 0 ? "No ONUs yet" : <><span className="font-mono-num">{nf.format(p.online_count)}</span> of <span className="font-mono-num">{nf.format(p.onu_count)}</span> online</>}</span>,
                  <span key="cap" className="whitespace-nowrap">capacity <span className="font-mono-num">{nf.format(p.capacity)}</span></span>,
                  ...(p.admin_state === "disabled" ? [<span key="adm" className="whitespace-nowrap">disabled</span>]
                    : !ponAdminKnown(p) ? [<span key="adm" className="whitespace-nowrap">admin status not read yet</span>] : []),
                ]} />
              </p>
              <p className={cardMetaNext}>
                <MetaSegments segments={[
                  /* Satuan dBm sans 11px setoken OpticalBadge sel
                     desktopnya (putaran 162): bentuk lama memono-kan
                     satuan di kartu mobile saja. */
                  <span key="rx" className="whitespace-nowrap">signal {p.avg_rx_dbm === null ? dashSr("not read yet") : <><span className="font-mono-num">{fmt1(p.avg_rx_dbm)}</span> <span className="font-sans text-[11px]">dBm</span></>}</span>,
                  /* Tx/temperature ikut tampil di kartu bila device
                     melaporkannya, sama seperti kolom desktop;
                     kosong tidak ditulis. */
                  ...(p.tx_power_dbm !== null ? [<span key="tx" className="whitespace-nowrap">Tx <span className="font-mono-num">{fmt1(p.tx_power_dbm)}</span> <span className="font-sans text-[11px]">dBm</span></span>] : []),
                  ...(p.temperature_c !== null ? [<span key="temp" className="whitespace-nowrap"><TempValue value={p.temperature_c} /></span>] : []),
                ]} />
              </p>
              {/* Waktu sinkron berpasangan seperti kolom desktop:
                  relatif terlihat, bukan absolut saja (putaran 95). */}
              <p className={cardMetaNext}>
                {p.last_sync_at ? (
                  <MetaSegments segments={[
                    <span key="sync" className="whitespace-nowrap">last sync <span className="font-mono-num">{fmtDateTime(p.last_sync_at)}</span></span>,
                    <span key="ago" className={monoNowrap}>{fmtAgo(p.last_sync_at)}</span>,
                  ]} />
                ) : "never synced yet"}
              </p>
              {actions(p, true)}
            </MobileCard>
          )}
          empty={isManager ? "No PON ports synced yet. Sync to scan the OLT." : "No PON ports synced yet."}
          emptyIcon={<Broadcast size={22} aria-hidden />}
          emptyAction={isManager && onSync ? (
            <Button variant="fiber" blocked={inactive} busy={syncing} onClick={onSync}
                    aria-label={inactive ? "Sync: this OLT is inactive, enable it in OLT Management first" : undefined}>Sync</Button>
          ) : undefined}
          loadingText="Loading PON ports…"
          row={(p) => (
            <tr key={p.id}>
              <td className="font-mono-num font-semibold">{ponLabel(p.slot, p.port)}</td>
              {/* Kapsul berlabel Belum diketahui 138px meluber
                  dari lebar dalam Status 13% di lg dan xl:
                  ikon saja di bawah 2xl, berlabel mulai 2xl,
                  nama penuh tetap di aria-label dan title
                  (putaran 163). */}
              <td className="text-center">
                <span className="2xl:hidden"><StatusBadge status={ponStatus(p)} withLabel={false} /></span>
                <span className="hidden 2xl:inline-flex"><StatusBadge status={ponStatus(p)} withLabel /></span>
                {/* Sebab offline yang disengaja operator disebut
                    apa adanya, bukan terbaca gangguan. */}
                {p.admin_state === "disabled" && (
                  <span className={`mt-1 block ${mutedTextXs}`}>disabled</span>
                )}
                {!ponAdminKnown(p) && (
                  <span className={`mt-1 block ${mutedTextXs}`}>admin status not read yet</span>
                )}
              </td>
              <td className="text-right">
                {/* Bar adalah pangsa online dari terpasang: port 4 ONU
                    yang semuanya online tampil penuh, bukan segmen
                    kecil 4/128 yang terbaca sedikit yang online
                    (tangkapan putaran 54). Kapasitas disebut sebagai
                    teks di bawah bar, bukan penyebut bar. */}
                <span className="block">{p.onu_count === 0 ? "No ONUs yet" : <><span className="font-mono-num">{nf.format(p.online_count)}</span> of <span className="font-mono-num">{nf.format(p.onu_count)}</span> online</>}</span>
                <span className="mt-1 block"><UsageBar used={p.onu_count} capacity={p.capacity} active={p.online_count} /></span>
                <span className={`mt-1 block ${mutedTextXs}`}>capacity <span className="font-mono-num">{nf.format(p.capacity)}</span></span>
              </td>
              {/* Kapsul Rx dan Tx meluber dari lebar dalam
                  kolomnya di lg: bentuk polos di bawah xl,
                  kapsul mulai xl (putaran 163). */}
              <td className="text-right">
                <span className="hidden xl:inline-flex"><OpticalBadge kind="neutral" title={p.avg_rx_dbm === null ? "Average signal: no reading" : `Average signal ${fmt1(p.avg_rx_dbm)} dBm`} dbm={p.avg_rx_dbm} /></span>
                <span className="xl:hidden"><OpticalBadge kind="neutral" plain title={p.avg_rx_dbm === null ? "Average signal: no reading" : `Average signal ${fmt1(p.avg_rx_dbm)} dBm`} dbm={p.avg_rx_dbm} /></span>
              </td>
              {hasTx && <td className="text-right">
                <span className="hidden xl:inline-flex"><OpticalBadge kind="tx" dbm={p.tx_power_dbm} /></span>
                <span className="xl:hidden"><OpticalBadge kind="tx" plain dbm={p.tx_power_dbm} /></span>
              </td>}
              {/* Temperature TempValue bersama (putaran 165): angka mono,
                  satuan sans 11px redup, belum terbaca strip
                  redup + sr-only seperti sel Temperature daftar OLT
                  (putaran 154/155), bukan pemisahan fmtTemp
                  inline yang menyalin token itu di sini. */}
              {hasTemp && <td className="text-right"><TempValue value={p.temperature_c} /></td>}
              <td className="text-right">
                <PairedTime iso={p.last_sync_at} />
              </td>
              {isManager && <td className="text-right">{actions(p, false)}</td>}
            </tr>
          )}
      />
  );

  return (
    /* Tanpa margin bawah seperti akar tab lain (putaran 139). */
    <section className="entrance">
      <TabHead title="PON Ports" />
      {groups.length === 0 ? ponTable(ports, "PON port list") : groups.map((g) => {
        const online = g.ports.reduce((sum, p) => sum + p.online_count, 0);
        const total = g.ports.reduce((sum, p) => sum + p.onu_count, 0);
        const cardType = g.card?.real_type ?? g.card?.cfg_type;
        const cardStatus = (g.card?.status ?? "").toLowerCase();
        return (
          <div key={g.slot} className="mt-6 first:mt-0">
            {/* mb-4 + gap-y-3 setoken kepala tab TabHead:
                kepala grup slot ke tabelnya 16px dan meta yang
                turun baris di ponsel berjarak 12px; mb-3/gap-y-1
                lama membuat kepala grup ini satu-satunya kepala
                di atas tabel yang 4px lebih rapat ke isinya dan
                meta bungkusnya menempel 4px ke judul slot
                (putaran 221). */}
            <div className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-3">
              {/* Judul grup cardTitle bersama (putaran 235); h3 tetap untuk struktur judul grup slot. */}
              <h3 className={cardTitle}>Slot {g.slot}</h3>
              {cardType && <span className={`font-mono-num ${mutedText}`}>{cardType}</span>}
              {cardStatus.includes("offline") && <StatusBadge status="offline" withLabel />}
              {cardStatus.includes("standby") && <span className={mutedText}>Standby</span>}
              <span className={mutedText}>
                <MetaSegments segments={[
                  <span key="ports" className="whitespace-nowrap"><span className="font-mono-num">{nf.format(g.ports.length)}</span> {pluralUnit("port", g.ports.length)}</span>,
                  <span key="onu" className="whitespace-nowrap">{total === 0 ? "no ONUs yet" : <><span className="font-mono-num">{nf.format(online)}</span> of <span className="font-mono-num">{nf.format(total)}</span> {pluralUnit("ONU", total)} online</>}</span>,
                ]} />
              </span>
            </div>
            {ponTable(g.ports, `PON ports slot ${g.slot}`)}
          </div>
        );
      })}
      {configure && (
        <Drawer title={`Configure PON ${ponLabel(configure.slot, configure.port)}`} onClose={() => { setConfigure(null); patch.reset(); }}
                onSubmit={() => { if (maxOnusValid) patch.mutate({ p: configure, body: { max_onus: maxOnusTrim ? Number(maxOnusTrim) : null } }); }}
                busy={patch.isPending}
                dirty={!maxOnusUnchanged}
                disabled={maxOnusUnchanged || !maxOnusValid}
                disabledReason={maxOnusError}
                error={patch.isError ? errText(patch.error) : undefined}>
          <Field label="Max ONUs per port (empty = follow OLT settings)" error={maxOnusError}>
            <input className={monoInput} type="number" min={1} max={256} inputMode="numeric" value={maxOnus}
                   placeholder={`Example: ${configure.capacity}`}
                   onChange={(e) => { if (patch.isError) patch.reset(); setMaxOnus(e.target.value); }} />
          </Field>
          <p className={mutedTextXs}>Admin status is changed with the Enable or Disable button in the Actions column. Range and rogue ONU detection cannot be changed here yet because their device commands are not verified.</p>
        </Drawer>
      )}
      {zoneFor && (
        <Drawer title={`Change zone for PON ${ponLabel(zoneFor.slot, zoneFor.port)}`} onClose={() => { setZoneFor(null); changeZone.reset(); }}
                onSubmit={() => changeZone.mutate({ p: zoneFor, zone_id: zoneId === "none" ? null : Number(zoneId) })}
                busy={changeZone.isPending} dirty={zoneId !== ""}
                /* Daftar zone yang belum termuat atau gagal tidak boleh
                   terbaca sebagai tidak ada zone: Simpan mati selama
                   query berjalan atau gagal, sama seperti penjaga
                   port splitter di Authorize. */
                disabled={zoneId === "" || zones.isPending || zones.isError}
                disabledReason={zones.isPending ? "Loading zone list…"
                  : zones.isError ? "Zone list failed to load."
                  : zoneId === "" ? "Select the target zone first."
                  : undefined}
                submitDescribedBy="pon-zone-consequence"
                error={changeZone.isError ? errText(changeZone.error) : undefined}>
          <Field label="Zone for all ONUs on this port">
            {/* Nota keadaan daftar zone terhubung ke select-nya
                (putaran 205, pola F204-4). */}
            <select className={input} value={zoneId} onChange={(e) => { if (changeZone.isError) changeZone.reset(); setZoneId(e.target.value); }}
                    disabled={zones.isPending || zones.isError}
                    aria-describedby={zones.isPending || zones.isError ? "pon-zone-note" : undefined}>
              <option value="" disabled>Select zone…</option>
              <option value="none">No zone (remove from all ONUs on this port)</option>
              {(zones.data ?? []).map((z) => <option key={z.id} value={z.id}>{z.name}</option>)}
            </select>
          </Field>
          <FilterStateNote id="pon-zone-note" loading={zones.isPending}
                           error={zones.isError ? errText(zones.error) : null}
                           onRetry={() => zones.refetch()} retryBusy={zones.isFetching} label="Zone" />
          <p id="pon-zone-consequence" className={mutedTextXs}>Zones are stored per ONU and can differ between ONUs on the same port. The choice here overwrites the zone of all active ONUs on this port, so the target zone must be selected explicitly.</p>
        </Drawer>
      )}
      {adminFor && (
        <Confirm title={!ponAdminKnown(adminFor)
                   ? `PON ${ponLabel(adminFor.slot, adminFor.port)} admin status unknown`
                   : adminFor.admin_state === "disabled"
                     ? `Enable PON ${ponLabel(adminFor.slot, adminFor.port)}?`
                     : `Disable PON ${ponLabel(adminFor.slot, adminFor.port)}?`}
                 body={inactive
                   ? "This OLT is inactive, so the admin state cannot be changed on the device. Enable the OLT in OLT Management first."
                   : !ponAdminKnown(adminFor)
                   ? "The admin status of this port has not been read from the OLT yet, so Enable or Disable cannot be chosen honestly from here. Sync the OLT first, then try again."
                   : adminFor.admin_state === "disabled"
                     ? "The port will accept ONUs again. Installed ONUs will reconnect after the port becomes active."
                     : adminFor.online_count === 0
                       ? "No ONUs are online on this port. The port will stop accepting ONUs until it is enabled again."
                       : `${nf.format(adminFor.online_count)} online ${pluralUnit("ONU", adminFor.online_count)} on this port will be disconnected and stay disconnected until the port is enabled again.`}
                 action={!ponAdminKnown(adminFor) ? "Enable/Disable" : adminFor.admin_state === "disabled" ? "Enable" : "Disable"}
                 disabled={inactive || !ponAdminKnown(adminFor)}
                 disabledReason={inactive ? "This OLT is inactive" : !ponAdminKnown(adminFor) ? "Admin status not read yet" : undefined}
                 onClose={() => { setAdminFor(null); setAdmin.reset(); }} busy={setAdmin.isPending}
                 error={setAdmin.isError ? errText(setAdmin.error) : undefined}
                 onConfirm={() => setAdmin.mutate({ p: adminFor, enabled: adminFor.admin_state === "disabled" })} />
      )}
      {rebootFor && (
        <Confirm title={`Reboot all ONUs on PON ${ponLabel(rebootFor.slot, rebootFor.port)}?`}
                 body={inactive
                   ? "This OLT is inactive, so reboot jobs cannot be queued. Enable the OLT in OLT Management first."
                   : rebootFor.online_count === 0
                   ? "No ONUs are online on this port, so there is nothing to reboot yet. This button becomes active once an ONU is online on this port."
                   : `${nf.format(rebootFor.online_count)} online ${pluralUnit("ONU", rebootFor.online_count)} will be queued for reboot one by one as jobs. Customers will be disconnected briefly.`}
                 action="Reboot ONUs" onClose={() => { setRebootFor(null); reboot.reset(); }} busy={reboot.isPending}
                 disabled={inactive || rebootFor.online_count === 0}
                 disabledReason={inactive ? "This OLT is inactive" : rebootFor.online_count === 0 ? "No ONUs online on this port" : undefined}
                 error={reboot.isError ? errText(reboot.error) : undefined}
                 onConfirm={() => reboot.mutate(rebootFor)} />
      )}
    </section>
  );
}
