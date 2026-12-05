/** Detail OLT (PRD 3.4.7, DESIGN 12). Susunan tab mengikuti prototipe
 *  sejauh fiturnya ada di backend: Detail OLT, Kartu OLT, Port PON,
 *  Uplink, VLAN, Daftar ONU, Pool IP, ACL Remote, Profil VoIP,
 *  Monitoring, Lanjutan (backend master ditambah 2026-12-02). Peran
 *  user melihat Detail OLT, Port PON,
 *  Daftar ONU, dan Monitoring; tabel pengaturan di tab Detail OLT hanya
 *  untuk pengelola.
 *
 *  Halaman ini hanya komposisi: judul, strip status, kartu KPI, strip
 *  kesehatan, tab pill, dan sakelar tab. Isi tiap tab tinggal di
 *  components/olt/. Tab aktif tersimpan di URL (?tab=), dengan pemetaan
 *  nama tab lama (VLANs, Interfaces, Konfigurasi) supaya tautan lama
 *  tetap membuka tab yang sama isinya.
 */
import { useState } from "react";
import { ArrowClockwise, Broadcast, Globe, LinkBreak, Thermometer } from "@phosphor-icons/react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useParams, useSearchParams } from "react-router";
import {
  BackLink, ErrorPage, NotFoundPage, PageTitle, Skeleton, StaleBanner, StatusBadge, fmt1, fmtDateTime, fmtTemp, nf, vendorLabel,
} from "../components/data";
import { OltSyncProgress } from "../components/OltSyncProgress";
import { Button } from "../components/ui/button";
import { KpiCard } from "../components/ui/KpiCard";
import { PillTabs, pillTabId } from "../components/ui/PillTabs";
import { useToast } from "../components/ui/Toast";
import { useAuth } from "../lib/auth";
import { api, ApiError, type OltDetail as Detail } from "../lib/api";
import { useSyncAll } from "../lib/oltSync";
import { OltHealthStrip } from "../components/olt/OltHealthStrip";
import { OltDetailTab } from "../components/olt/OltDetailTab";
import { OltCardsTable } from "../components/olt/OltCardsTable";
import { OltPonTable } from "../components/olt/OltPonTable";
import { OltMonitoringTab } from "../components/olt/OltMonitoringTab";
import { OltVlansTab } from "../components/olt/OltVlansTab";
import { OltInterfacesTab } from "../components/olt/OltInterfacesTab";
import { OltDaftarOnuTab } from "../components/olt/OltDaftarOnuTab";
import { OltAclsTab, OltAdvancedTab, OltPoolsTab, OltVoipTab } from "../components/olt/OltNetworkTabs";

const TABS = ["Detail OLT", "Kartu OLT", "Port PON", "Uplink", "VLAN", "Daftar ONU", "Pool IP", "ACL Remote", "Profil VoIP", "Monitoring", "Lanjutan"] as const;
type Tab = (typeof TABS)[number];
const MANAGER_ONLY: Tab[] = ["Kartu OLT", "Uplink", "VLAN", "Pool IP", "ACL Remote", "Profil VoIP", "Lanjutan"];
/** Nama tab sebelum penyelarasan prototipe, dipetakan ke tab barunya.
 *  Kunci dicocokkan tanpa peduli huruf besar-kecil dan slug Inggris lama
 *  (cards, pons, monitoring, ...) diterima: deep link tebakan tidak boleh
 *  jatuh diam-diam ke tab Detail OLT. */
const LEGACY: Record<string, Tab> = {
  vlans: "VLAN",
  interfaces: "Uplink",
  konfigurasi: "Detail OLT",
  cards: "Kartu OLT",
  pons: "Port PON",
  uplinks: "Uplink",
  onus: "Daftar ONU",
  "ip-pools": "Pool IP",
  "remote-acls": "ACL Remote",
  "voip-profiles": "Profil VoIP",
  advanced: "Lanjutan",
};

function resolveTab(raw: string | null): Tab | null {
  if (raw === null) return null;
  const exact = TABS.find((t) => t.toLowerCase() === raw.toLowerCase());
  return exact ?? LEGACY[raw.toLowerCase()] ?? null;
}

/** Keadaan kosong tab live (Kartu, Port PON, Uplink) saat OLT tidak
 *  terjangkau: data basi tidak ditampilkan seolah data kini. */
function UnreachableTab({ title, lastSyncAt, onSync, syncing }: {
  title: string; lastSyncAt: string | null; onSync: () => void; syncing: boolean;
}) {
  return (
    <section className="entrance rounded-card border border-subtle bg-surface p-6 text-center shadow-card sm:p-8">
      <h3 className="text-base font-semibold text-ink">{title} belum tersedia</h3>
      <p className="mx-auto mt-2 max-w-md text-sm text-muted">
        OLT tidak terjangkau, jadi {title.toLowerCase()} tidak dapat dibaca.{" "}
        {lastSyncAt ? `Data terakhir sinkron ${fmtDateTime(lastSyncAt)}.` : "Belum pernah tersinkron."}
      </p>
      <Button className="mt-4" size="sm" variant="fiber" onClick={onSync} disabled={syncing} busy={syncing}>
        <ArrowClockwise size={14} aria-hidden /> {syncing ? "Mengantre…" : "Coba sinkronkan"}
      </Button>
    </section>
  );
}

export function OltDetail() {
  const { id } = useParams();
  const oltId = Number(id);
  const validId = Number.isInteger(oltId) && oltId > 0;
  const { isManager } = useAuth();
  const tabs = isManager ? TABS : TABS.filter((t) => !MANAGER_ONLY.includes(t));
  const [params, setParams] = useSearchParams();
  const tabParam = resolveTab(params.get("tab"));
  const tab: Tab = tabParam !== null && tabs.includes(tabParam) ? tabParam : "Detail OLT";
  const setTab = (t: Tab) => {
    const p = new URLSearchParams(params);
    if (t === "Detail OLT") p.delete("tab"); else p.set("tab", t);
    setParams(p, { replace: true });
  };
  const syncAll = useSyncAll(oltId);
  const toast = useToast();
  const [saveNote, setSaveNote] = useState(false);
  const saveConfig = useMutation({
    mutationFn: () => api(`/api/olts/${oltId}/save-config`, { method: "POST" }),
    // Sukses tidak lagi diam: job simpan berjalan di latar belakang,
    // toast menyebutnya seperti tab Lanjutan menyebut jobnya.
    onSuccess: () => toast.success("Job simpan konfigurasi diantrekan"),
  });

  const q = useQuery({
    queryKey: ["olts", oltId, "detail"],
    queryFn: () => api<Detail>(`/api/olts/${oltId}/detail`),
    enabled: validId,
  });

  // Id bukan bilangan bulat positif (mis. /olt/abc): halaman tidak
  // ditemukan, bukan skeleton selamanya dari query nonaktif.
  if (!validId) {
    return <NotFoundPage title="OLT tidak ditemukan" detail="Nomor OLT pada alamat ini tidak sah." />;
  }
  if (q.isPending) return <Skeleton rows={4} text="Memuat Detail OLT…" />;
  if (!q.data) {
    if (q.error instanceof ApiError && q.error.status === 404) {
      return <NotFoundPage title="OLT tidak ditemukan" detail="OLT yang dicari tidak ada atau sudah dihapus." />;
    }
    return <ErrorPage title="Detail OLT" message={`Gagal memuat Detail OLT: ${q.error?.message ?? ""}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} />;
  }
  const d = q.data;
  const online = d.onu_by_status.online ?? 0;
  const los = d.onu_by_status.los ?? 0;
  const unknown = d.onu_by_status.unknown ?? 0;
  const onlinePct = d.onu_count > 0 ? (online / d.onu_count) * 100 : 0;
  // OLT tidak terjangkau (prototipe putaran 13-14): angka status ONU di
  // bawahnya adalah data terakhir, bukan keadaan kini. KPI status tampil
  // strip, tab live tampil keadaan kosong jujur, tab konfigurasi diberi
  // catatan bahwa perubahan belum dapat dikirim ke OLT.
  const unreachable = d.status !== "online";
  const lastSync = fmtDateTime(d.last_sync_at);
  const configTabs: Tab[] = ["Detail OLT", "VLAN", "Pool IP", "ACL Remote", "Profil VoIP", "Lanjutan"];

  return (
    <>
      {q.isError && <StaleBanner onRetry={() => q.refetch()} busy={q.isFetching} />}
      {/* Mobile sudah punya panah kembali di header aplikasi; tautan ini
          hanya untuk desktop supaya tidak ada dua tombol kembali. */}
      <BackLink to="/settings/olts" label="OLT Management" className="mb-1 hidden lg:inline-flex" />
      <PageTitle title={d.name} />
      <div className="entrance mb-4 flex flex-wrap items-center gap-x-4 gap-y-3 rounded-card border border-subtle bg-surface p-5 shadow-card sm:p-6">
        <StatusBadge status={d.status} withLabel />
        <span className="min-w-0 break-all font-mono-num text-sm">{d.host}</span>
        <span className="text-sm text-muted">{vendorLabel(d.vendor)} {d.model}</span>
        {isManager && (
          <span className="ml-auto flex flex-wrap items-center gap-2">
            {/* Sinkronkan = POST /api/olts/{id}/sync-all. Save configuration
                = POST /api/olts/{id}/save-config (job save_olt_config yang
                sama dengan jadwal per jam, endpoint ditambah 2026-12-02). */}
            {/* OLT tidak terjangkau: tombol terhalang berpenjelasan,
                klik menampilkan catatan sebabnya di kartu ini, bukan
                mati ber-title yang tidak tampil di sentuh. */}
            <Button size="sm" blocked={unreachable} disabled={saveConfig.isPending} busy={saveConfig.isPending}
                    aria-label={unreachable ? "Simpan konfigurasi: OLT tidak terjangkau, konfigurasi belum dapat disimpan ke perangkat" : undefined}
                    onClick={() => (unreachable ? setSaveNote(true) : saveConfig.mutate())}>
              {saveConfig.isPending ? "Mengantre…" : "Simpan konfigurasi"}
            </Button>
            {/* Satu tombol solid per layar: tab Detail OLT (Ubah pengaturan),
                VLAN, Pool IP, ACL Remote, dan Profil VoIP punya tombol
                solid sendiri, jadi Sinkronkan turun menjadi sekunder di
                tab itu. */}
            <Button size="sm" variant={["Detail OLT", "VLAN", "Pool IP", "ACL Remote", "Profil VoIP"].includes(tab) ? "secondary" : "fiber"} onClick={() => syncAll.mutate()} disabled={syncAll.isPending} busy={syncAll.isPending}>
              <ArrowClockwise size={14} aria-hidden /> {syncAll.isPending ? "Mengantre…" : unreachable ? "Coba sinkronkan" : "Sinkronkan"}
            </Button>
          </span>
        )}
        <OltSyncProgress oltId={oltId} showIdle />
        {syncAll.isError && (
          <p className="w-full text-sm text-down" role="alert">Sinkronkan gagal: {syncAll.error.message}</p>
        )}
        {saveConfig.isError && (
          <p className="w-full text-sm text-down" role="alert">Simpan konfigurasi gagal: {saveConfig.error.message}</p>
        )}
        {saveNote && unreachable && (
          <p className="w-full text-sm text-muted" role="status">
            OLT tidak terjangkau, konfigurasi belum dapat disimpan ke perangkat. Coba sinkronkan dulu sampai OLT menjawab.
          </p>
        )}
      </div>

      {unreachable && (
        <p className="mb-4 rounded-card border border-down/30 bg-down/10 px-4 py-3 text-sm text-down" role="alert">
          OLT tidak terjangkau.{" "}
          {d.last_sync_at
            ? `Data di bawah adalah data terakhir sinkron ${lastSync}; status ONU belum dapat dipastikan sampai OLT menjawab lagi.`
            : "Belum pernah tersinkron. Status ONU belum dapat dipastikan sampai OLT menjawab lagi."}
        </p>
      )}

      <div className="mb-4 grid grid-cols-2 gap-4 lg:grid-cols-4">
        <KpiCard
          label="Total ONU"
          value={nf.format(d.onu_count)}
          context={d.pon_port_count > 0 ? `kapasitas ${nf.format(d.pon_port_count * d.max_onu_per_port)}` : "port PON belum terdeteksi"}
          icon={<Broadcast size={16} aria-hidden />}
        />
        <KpiCard
          label="Online"
          value={unreachable ? "—" : nf.format(online)}
          context={unreachable ? `${nf.format(unknown)} belum diketahui` : `${fmt1(onlinePct)}% dari total`}
          icon={<Globe size={16} aria-hidden />}
          tint="up"
        />
        <KpiCard
          label="LOS"
          value={unreachable ? "—" : <span className={los > 0 ? "text-down" : undefined}>{nf.format(los)}</span>}
          context={unreachable ? "belum diketahui" : "kabel fiber putus"}
          icon={<LinkBreak size={16} aria-hidden />}
          tint={!unreachable && los > 0 ? "down" : "idle"}
        />
        <KpiCard
          label="Suhu"
          value={fmtTemp(d.temperature_c)}
          context={d.last_sync_at ? (unreachable ? `terakhir ${lastSync}` : `sinkron metrik ${lastSync}`) : "belum pernah tersinkron"}
          icon={<Thermometer size={16} aria-hidden />}
          tint="idle"
        />
      </div>

      <OltHealthStrip d={d} />

      {/* Tab pill menempel di bawah header aplikasi (bukan header tabel;
          thead tabel tidak pernah sticky, putusan terkunci 2026-10-29). */}
      {/* Bantalan vertikal saja: bantalan horizontal pembungkus ditambah
          px-1 PillTabs membuat pill menjorok dari tepi kolom konten,
          sementara kartu KPI dan tabel rata tepi. */}
      <div className="sticky top-[calc(3.5rem+env(safe-area-inset-top))] z-20 mb-4 rounded-xl bg-app py-2 lg:top-14">
        <PillTabs
          label="Tab Detail OLT"
          idPrefix="olt-detail"
          tabs={tabs.map((t) => ({ value: t, label: t === "Daftar ONU" ? `Daftar ONU · ${nf.format(d.onu_count)}` : t }))}
          value={tab}
          onChange={setTab}
        />
      </div>

      {/* Isi tab adalah tabpanel tab aktifnya: pembaca layar tahu
          wilayah ini milik tab yang mana, bukan isi lepas sesudah
          daftar tab. Satu wadah dipakai bergantian mengikuti tab. */}
      <div role="tabpanel" id={pillTabId("olt-detail", tab, "panel")} aria-labelledby={pillTabId("olt-detail", tab, "tab")} tabIndex={0} className="outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
      {unreachable && configTabs.includes(tab) && (
        <p className="mb-4 rounded-card border border-subtle bg-subtle px-4 py-3 text-sm text-muted">
          Yang tampil adalah konfigurasi tersimpan. Perubahan belum dapat dikirim ke OLT sampai OLT terjangkau lagi.
        </p>
      )}
      {tab === "Detail OLT" && (
        <OltDetailTab d={d} oltId={oltId} isManager={isManager} onOpenOnuTab={() => setTab("Daftar ONU")} />
      )}
      {tab === "Kartu OLT" && (unreachable
        ? <UnreachableTab title="Kartu OLT" lastSyncAt={d.last_sync_at} onSync={() => syncAll.mutate()} syncing={syncAll.isPending} />
        : <OltCardsTable cards={d.cards} />)}
      {tab === "Port PON" && (unreachable
        ? <UnreachableTab title="Port PON" lastSyncAt={d.last_sync_at} onSync={() => syncAll.mutate()} syncing={syncAll.isPending} />
        : <OltPonTable ports={d.pon_ports} oltId={oltId} isManager={isManager} />)}
      {tab === "Uplink" && (unreachable
        ? <UnreachableTab title="Uplink" lastSyncAt={d.last_sync_at} onSync={() => syncAll.mutate()} syncing={syncAll.isPending} />
        : <OltInterfacesTab oltId={oltId} />)}
      {tab === "VLAN" && <OltVlansTab oltId={oltId} uplinkPorts={d.uplink_ports} />}
      {tab === "Daftar ONU" && (
        <>
          {unreachable && (
            <p className="mb-4 text-sm text-muted">
              {d.last_sync_at ? `Daftar ONU di bawah adalah data terakhir sinkron ${lastSync}.` : "Belum pernah tersinkron."}
            </p>
          )}
          <OltDaftarOnuTab oltId={oltId} />
        </>
      )}
      {tab === "Pool IP" && <OltPoolsTab oltId={oltId} />}
      {tab === "ACL Remote" && <OltAclsTab oltId={oltId} />}
      {tab === "Profil VoIP" && <OltVoipTab oltId={oltId} />}
      {tab === "Monitoring" && <OltMonitoringTab d={d} oltId={oltId} />}
      {tab === "Lanjutan" && <OltAdvancedTab oltId={oltId} />}
      </div>
    </>
  );
}
