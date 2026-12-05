import { Broadcast } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, errText, type PonPort, type Zone } from "../../lib/api";
import { Confirm, Drawer, Field, FilterStateNote, MobileCard, TableCard, UsageBar, cardActions, input, rowActions } from "../crud";
import { StatusBadge, fmt1, fmtAgo, fmtDateTime, fmtTemp, nf, ponLabel } from "../data";
import { OpticalBadge } from "../ui/OpticalBadge";
import { TabHead } from "./TabHead";
import { Button } from "../ui/button";
import { useToast } from "../ui/Toast";

/** Tabel port PON Detail OLT. Kolom mengikuti prototipe: status, jumlah ONU
 *  online, beban kapasitas, rata-rata sinyal, Tx, suhu, maks ONU. Aksi
 *  Atur (maks ONU), Ubah zone, dan Reboot ONU hanya pengelola dan memakai
 *  endpoint backend 2026-12-02. Status port tiga keadaan jujur: oper_state
 *  "up" = Online, "down" = Offline, null (SNMP belum terbaca) = Belum
 *  diketahui, bukan Offline. */
const ponStatus = (p: PonPort) => (p.oper_state === "up" ? "online" : p.oper_state === "down" ? "offline" : "unknown");
export function OltPonTable({ ports, oltId, isManager }: {
  ports: PonPort[]; oltId: number; isManager: boolean;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [configure, setConfigure] = useState<PonPort | null>(null);
  const [maxOnus, setMaxOnus] = useState("");
  const [zoneFor, setZoneFor] = useState<PonPort | null>(null);
  const [zoneId, setZoneId] = useState("");
  const [rebootFor, setRebootFor] = useState<PonPort | null>(null);
  const zones = useQuery({ queryKey: ["zones"], queryFn: () => api<Zone[]>("/api/zones"), enabled: isManager });
  const invalidate = () => qc.invalidateQueries({ queryKey: ["olts", oltId, "detail"] });
  const patch = useMutation({
    mutationFn: (v: { p: PonPort; body: unknown }) =>
      api(`/api/olts/${oltId}/pon-ports/${v.p.slot}/${v.p.port}`, { method: "PATCH", json: v.body }),
    onSuccess: () => { invalidate(); toast.success("Port PON tersimpan"); setConfigure(null); },
  });
  const changeZone = useMutation({
    mutationFn: (v: { p: PonPort; zone_id: number | null }) =>
      api<{ updated_onus: number }>(`/api/olts/${oltId}/pon-ports/${v.p.slot}/${v.p.port}/zone`,
        { method: "POST", json: { zone_id: v.zone_id } }),
    onSuccess: (r) => { invalidate(); toast.success(`Zona diubah untuk ${r.updated_onus} ONU`); setZoneFor(null); },
  });
  const reboot = useMutation({
    mutationFn: (p: PonPort) =>
      api<{ queued: number; skipped: number }>(`/api/olts/${oltId}/pon-ports/${p.slot}/${p.port}/reboot-onus`, { method: "POST" }),
    onSuccess: (r) => { toast.success(`${r.queued} reboot diantrekan, ${r.skipped} dilewati`); setRebootFor(null); },
  });
  const query = { isPending: false, isError: false, error: null, data: ports, refetch: () => {} };
  /* Maks ONU: kosong sah (ikut pengaturan OLT), selain itu bilangan
     bulat 1 sampai 256. Isian number di peramban tidak cukup: nilai
     seperti 0, 999, atau 1,5 tetap lolos ketikan, jadi Simpan mati
     dengan galat per isian sampai nilainya sah. */
  const maxOnusTrim = maxOnus.trim();
  const maxOnusValid = maxOnusTrim === ""
    || (/^\d+$/.test(maxOnusTrim) && Number(maxOnusTrim) >= 1 && Number(maxOnusTrim) <= 256);
  const maxOnusError = maxOnusValid ? undefined : "Maks ONU per port harus 1 sampai 256, atau kosong.";
  // Kolom Tx/Suhu hanya tampil bila perangkat melaporkan nilainya pada
  // port mana pun: dua kolom strip penuh terlihat belum selesai dan
  // memakan ruang napas tabel. Begitu ada bacaan, kolomnya kembali.
  const hasTx = ports.some((p) => p.tx_power_dbm !== null);
  const hasTemp = ports.some((p) => p.temperature_c !== null);
  // Lebar kolom berjumlah 100% saat Aksi tampil: Aksi mengambil sisa
  // supaya tiga tombolnya sebaris (sekitar 275px termasuk bantalan
  // sel), kolom lain menyusut saat Tx/Suhu ikut tampil. Kelas ditulis
  // literal (Tailwind tidak memindai interpolasi dinamis).
  const aksiClass = hasTx && hasTemp ? "w-[30%] text-right"
    : hasTx ? "w-[29%] text-right"
    : hasTemp ? "w-[31%] text-right"
    : "w-[30%] text-right";
  const onuClass = hasTx && hasTemp ? "w-[13%] text-right" : hasTx || hasTemp ? "w-[16%] text-right" : "w-[18%] text-right";
  const rxClass = hasTx && hasTemp ? "w-[10%] text-right" : hasTx || hasTemp ? "w-[13%] text-right" : "w-[14%] text-right";
  const syncClass = hasTx && hasTemp ? "w-[11%] text-right" : hasTx || hasTemp ? "w-[13%] text-right" : "w-[14%] text-right";
  /* Satu daftar aksi, dua rupa: baris tabel memakai teks tenang
     (quiet/dangerQuiet) sebaris seperti tabel settings, kartu mobile
     memakai tombol berbingkai dalam grid dua kolom (Reboot ONU
     melebar penuh di baris kedua). */
  const actions = (p: PonPort, inCard: boolean) => isManager ? (
    <div className={inCard ? cardActions : rowActions}>
      <Button size="sm" variant={inCard ? "secondary" : "quiet"} className={inCard ? "w-full" : ""}
              aria-label={`Atur PON ${ponLabel(p.slot, p.port)}`}
              onClick={() => { setConfigure(p); setMaxOnus(p.max_onus ? String(p.max_onus) : ""); }}>Atur</Button>
      <Button size="sm" variant={inCard ? "secondary" : "quiet"} className={inCard ? "w-full" : ""}
              aria-label={`Ubah zona PON ${ponLabel(p.slot, p.port)}`}
              onClick={() => { setZoneFor(p); setZoneId(""); }}>Ubah zona</Button>
      {/* Reboot satu port memutus semua pelanggan di port itu: garis
          rose, terbedakan dari Atur dan Ubah zona yang rutin. Port
          tanpa ONU online tidak punya yang di-reboot: tombol
          terhalang berpenjelasan (klik membuka dialog sebabnya),
          bukan mati ber-title yang tidak tampil di sentuh dan bukan
          job kosong yang hasilnya 0 diantrekan. */}
      <Button size="sm" variant={inCard ? "danger" : "dangerQuiet"} className={inCard ? "col-span-2 w-full" : ""}
              blocked={p.online_count === 0}
              aria-label={p.online_count === 0 ? `Reboot ONU di PON ${ponLabel(p.slot, p.port)}: tidak ada ONU online di port ini` : `Reboot ONU di PON ${ponLabel(p.slot, p.port)}`}
              onClick={() => setRebootFor(p)}>Reboot ONU</Button>
    </div>
  ) : null;
  return (
    <section className="entrance mb-4">
      <TabHead title="Port PON" />
      <TableCard
          caption="Daftar port PON"
          query={query}
          cardPageSize={12}
          columns={[
                    { label: "PON", className: hasTx || hasTemp ? "w-[9%]" : "w-[11%]" },
                    { label: "Status", className: hasTx || hasTemp ? "w-[11%]" : "w-[13%]" },
                    { label: "ONU online · terpasang", className: onuClass },
                    { label: "Rata-rata sinyal", className: rxClass },
                    ...(hasTx ? [{ label: "Tx", className: "w-[9%] text-right" }] : []),
                    ...(hasTemp ? [{ label: "Suhu", className: "w-[7%] text-right" }] : []),
                    { label: "Sinkron terakhir", className: syncClass },
                    ...(isManager ? [{ label: "Aksi", className: aksiClass }] : [])]}
          card={(p) => (
            <MobileCard key={p.id}>
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono-num font-medium">{ponLabel(p.slot, p.port)}</span>
                <StatusBadge status={ponStatus(p)} withLabel />
              </div>
              {/* Bar pangsa online dari terpasang, sama seperti desktop;
                  kapasitas disebut teks, bukan penyebut bar. */}
              <p className="mt-2"><UsageBar used={p.onu_count} capacity={p.capacity} active={p.online_count} /></p>
              {/* Pemisah "·" di dalam segmen nowrap berikutnya (pola
                  OltManagement): bungkus baris tidak meninggalkan
                  pemisah sendirian di ujung baris. */}
              <p className="mt-1.5 flex flex-wrap gap-x-1.5 font-mono-num text-xs text-muted">
                <span>{p.onu_count === 0 ? "Belum ada ONU" : `${nf.format(p.online_count)} dari ${nf.format(p.onu_count)} online`}</span>
                <span className="whitespace-nowrap">· kapasitas {nf.format(p.capacity)}</span>
                <span className="whitespace-nowrap">· sinyal {p.avg_rx_dbm === null ? "—" : `${fmt1(p.avg_rx_dbm)} dBm`}</span>
                {/* Tx/suhu ikut tampil di kartu bila perangkat melaporkannya,
                    sama seperti kolom desktop; kosong tidak ditulis. */}
                {p.tx_power_dbm !== null && (
                  <span className="whitespace-nowrap">· Tx {fmt1(p.tx_power_dbm)} dBm</span>
                )}
                {p.temperature_c !== null && (
                  <span className="whitespace-nowrap">· {fmtTemp(p.temperature_c)}</span>
                )}
              </p>
              <p className="mt-0.5 font-mono-num text-xs text-muted">{p.last_sync_at ? `sinkron terakhir ${fmtDateTime(p.last_sync_at)}` : "belum pernah tersinkron"}</p>
              {actions(p, true)}
            </MobileCard>
          )}
          empty="Belum ada port PON tersinkron. Jalankan Sinkronkan untuk memindai OLT."
          emptyIcon={<Broadcast size={22} aria-hidden />}
          loadingText="Memuat port PON…"
          row={(p) => (
            <tr key={p.id}>
              <td className="font-mono-num font-semibold">{ponLabel(p.slot, p.port)}</td>
              <td><StatusBadge status={ponStatus(p)} withLabel /></td>
              <td className="text-right" title={`${nf.format(p.online_count)} online, ${nf.format(p.onu_count)} terpasang dari kapasitas ${nf.format(p.capacity)}`}>
                {/* Bar adalah pangsa online dari terpasang: port 4 ONU
                    yang semuanya online tampil penuh, bukan segmen
                    kecil 4/128 yang terbaca sedikit yang online
                    (tangkapan putaran 54). Kapasitas disebut sebagai
                    teks di bawah bar, bukan penyebut bar. */}
                <span className="block font-mono-num">{p.onu_count === 0 ? "Belum ada ONU" : `${nf.format(p.online_count)} dari ${nf.format(p.onu_count)} online`}</span>
                <span className="mt-1 block"><UsageBar used={p.onu_count} capacity={p.capacity} active={p.online_count} /></span>
                <span className="mt-1 block font-mono-num text-xs text-muted">kapasitas {nf.format(p.capacity)}</span>
              </td>
              <td className="text-right"><OpticalBadge kind="neutral" title={p.avg_rx_dbm === null ? "Rata-rata sinyal: tanpa bacaan" : `Rata-rata sinyal ${fmt1(p.avg_rx_dbm)} dBm`} dbm={p.avg_rx_dbm} /></td>
              {hasTx && <td className="text-right"><OpticalBadge kind="tx" dbm={p.tx_power_dbm} /></td>}
              {hasTemp && <td className="text-right font-mono-num">{fmtTemp(p.temperature_c)}</td>}
              <td className="text-right">
                <span className="block font-mono-num whitespace-nowrap">{fmtDateTime(p.last_sync_at)}</span>
                <span className="block font-mono-num text-xs whitespace-nowrap text-muted">{fmtAgo(p.last_sync_at)}</span>
              </td>
              {isManager && <td className="text-right">{actions(p, false)}</td>}
            </tr>
          )}
      />
      {configure && (
        <Drawer title={`Atur PON ${ponLabel(configure.slot, configure.port)}`} onClose={() => setConfigure(null)}
                onSubmit={() => { if (maxOnusValid) patch.mutate({ p: configure, body: { max_onus: maxOnusTrim ? Number(maxOnusTrim) : null } }); }}
                busy={patch.isPending}
                dirty={maxOnus !== (configure.max_onus ? String(configure.max_onus) : "")}
                disabled={maxOnus === (configure.max_onus ? String(configure.max_onus) : "") || !maxOnusValid}
                disabledReason={maxOnusError}
                error={patch.isError ? errText(patch.error) : undefined}>
          <Field label="Maks ONU per port (kosong = ikut pengaturan OLT)" error={maxOnusError}>
            <input className={`${input} font-mono-num`} type="number" min={1} max={256} value={maxOnus}
                   placeholder={String(configure.capacity)}
                   onChange={(e) => setMaxOnus(e.target.value)} />
          </Field>
          <p className="text-sm text-muted">Status admin, rentang, dan deteksi ONU liar belum bisa diubah dari sini karena perintah perangkatnya belum terverifikasi.</p>
        </Drawer>
      )}
      {zoneFor && (
        <Drawer title={`Ubah zona PON ${ponLabel(zoneFor.slot, zoneFor.port)}`} onClose={() => setZoneFor(null)}
                onSubmit={() => changeZone.mutate({ p: zoneFor, zone_id: zoneId === "none" ? null : Number(zoneId) })}
                busy={changeZone.isPending} dirty={zoneId !== ""}
                /* Daftar zona yang belum termuat atau gagal tidak boleh
                   terbaca sebagai tidak ada zona: Simpan mati selama
                   query berjalan atau gagal, sama seperti penjaga
                   port splitter di Authorize. */
                disabled={zoneId === "" || zones.isPending || zones.isError}
                disabledReason={zones.isPending ? "Memuat daftar zona…"
                  : zones.isError ? "Daftar zona gagal dimuat."
                  : zoneId === "" ? "Pilih zona tujuan dulu."
                  : undefined}
                error={changeZone.isError ? errText(changeZone.error) : undefined}>
          <Field label="Zona untuk semua ONU di port ini">
            <select className={input} value={zoneId} onChange={(e) => setZoneId(e.target.value)}
                    disabled={zones.isPending || zones.isError}>
              <option value="" disabled>Pilih zona…</option>
              <option value="none">Tanpa zona (lepas dari semua ONU di port ini)</option>
              {(zones.data ?? []).map((z) => <option key={z.id} value={z.id}>{z.name}</option>)}
            </select>
          </Field>
          <FilterStateNote loading={zones.isPending}
                           error={zones.isError ? errText(zones.error) : null}
                           onRetry={() => zones.refetch()} retryBusy={zones.isFetching} label="Zona" />
          <p className="text-sm text-muted">Zona tersimpan per ONU dan bisa berbeda antar ONU di port yang sama. Pilihan di sini menimpa zona semua ONU aktif di port ini, jadi zona tujuan wajib dipilih secara eksplisit.</p>
        </Drawer>
      )}
      {rebootFor && (
        <Confirm title={`Reboot semua ONU di PON ${ponLabel(rebootFor.slot, rebootFor.port)}?`}
                 body={rebootFor.online_count === 0
                   ? "Tidak ada ONU online di port ini, jadi belum ada yang bisa di-reboot. Tombol ini aktif sesudah ada ONU online di port ini."
                   : `${rebootFor.online_count} ONU online akan diantrekan reboot satu per satu lewat job. Pelanggan terputus sesaat.`}
                 action="Reboot ONU" onClose={() => setRebootFor(null)} busy={reboot.isPending}
                 disabled={rebootFor.online_count === 0}
                 disabledReason={rebootFor.online_count === 0 ? "Tidak ada ONU online di port ini" : undefined}
                 error={reboot.isError ? errText(reboot.error) : undefined}
                 onConfirm={() => reboot.mutate(rebootFor)} />
      )}
    </section>
  );
}
