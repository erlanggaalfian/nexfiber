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
import { ArrowClockwise, ArrowLeft, Broadcast, Globe, LinkBreak, Thermometer } from "@phosphor-icons/react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router";
import {
  ErrorState, PageTitle, Skeleton, StatusBadge, fmtDateTime, nf,
} from "../components/data";
import { OltSyncProgress } from "../components/OltSyncProgress";
import { Button } from "../components/ui/button";
import { KpiCard } from "../components/ui/KpiCard";
import { PillTabs } from "../components/ui/PillTabs";
import { useAuth } from "../lib/auth";
import { api, type OltDetail as Detail } from "../lib/api";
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
/** Nama tab sebelum penyelarasan prototipe, dipetakan ke tab barunya. */
const LEGACY: Record<string, Tab> = {
  VLANs: "VLAN",
  Interfaces: "Uplink",
  Konfigurasi: "Detail OLT",
};

export function OltDetail() {
  const { id } = useParams();
  const oltId = Number(id);
  const { isManager } = useAuth();
  const tabs = isManager ? TABS : TABS.filter((t) => !MANAGER_ONLY.includes(t));
  const [params, setParams] = useSearchParams();
  const rawTab = params.get("tab");
  const tabParam = (rawTab !== null && rawTab in LEGACY ? LEGACY[rawTab] : rawTab) as Tab | null;
  const tab: Tab = tabParam !== null && tabs.includes(tabParam) ? tabParam : "Detail OLT";
  const setTab = (t: Tab) => {
    const p = new URLSearchParams(params);
    if (t === "Detail OLT") p.delete("tab"); else p.set("tab", t);
    setParams(p, { replace: true });
  };
  const syncAll = useSyncAll(oltId);
  const saveConfig = useMutation({
    mutationFn: () => api(`/api/olts/${oltId}/save-config`, { method: "POST" }),
  });

  const q = useQuery({
    queryKey: ["olts", oltId, "detail"],
    queryFn: () => api<Detail>(`/api/olts/${oltId}/detail`),
    enabled: Number.isFinite(oltId),
  });

  if (q.isPending) return <Skeleton rows={4} text="Memuat Detail OLT ..." />;
  if (q.isError) {
    return <ErrorState message={`Gagal memuat Detail OLT: ${q.error.message}`} onRetry={() => q.refetch()} />;
  }
  const d = q.data;
  const online = d.onu_by_status.online ?? 0;
  const los = d.onu_by_status.los ?? 0;
  const onlinePct = d.onu_count > 0 ? (online / d.onu_count) * 100 : 0;

  return (
    <>
      <PageTitle title={d.name}>
        <Link to="/settings/olts" className="text-brand hover:underline">
          <ArrowLeft size={16} className="inline" /> OLT
        </Link>
      </PageTitle>
      <div className="entrance mb-4 flex flex-wrap items-center gap-x-4 gap-y-3 rounded-card border border-subtle bg-surface p-5 shadow-card">
        <StatusBadge status={d.status} withLabel />
        <span className="min-w-0 break-all font-mono-num text-sm">{d.host}</span>
        <span className="text-sm text-muted">{d.vendor} {d.model}</span>
        {isManager && (
          <span className="ml-auto flex flex-wrap items-center gap-2">
            {/* Sinkronkan = POST /api/olts/{id}/sync-all. Save configuration
                = POST /api/olts/{id}/save-config (job save_olt_config yang
                sama dengan jadwal per jam, endpoint ditambah 2026-12-02). */}
            <Button size="sm" onClick={() => saveConfig.mutate()} disabled={saveConfig.isPending}>
              {saveConfig.isPending ? "Mengantre ..." : "Save configuration"}
            </Button>
            <Button size="sm" variant="fiber" onClick={() => syncAll.mutate()} disabled={syncAll.isPending}>
              <ArrowClockwise size={14} aria-hidden /> {syncAll.isPending ? "Mengantre ..." : "Sinkronkan"}
            </Button>
          </span>
        )}
        <OltSyncProgress oltId={oltId} showIdle />
        {syncAll.isError && (
          <p className="w-full text-sm text-down" role="alert">Sinkronkan gagal: {syncAll.error.message}</p>
        )}
      </div>

      <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-4 lg:gap-4">
        <KpiCard
          label="Total ONU"
          value={nf.format(d.onu_count)}
          context={`kapasitas ${nf.format(d.pon_port_count * d.max_onu_per_port)}`}
          icon={<Broadcast size={16} aria-hidden />}
        />
        <KpiCard
          label="Online"
          value={nf.format(online)}
          context={`${onlinePct.toFixed(1).replace(".", ",")}% dari total`}
          icon={<Globe size={16} aria-hidden />}
          tint="up"
        />
        <KpiCard
          label="LOS"
          value={nf.format(los)}
          context="kabel fiber putus"
          icon={<LinkBreak size={16} aria-hidden />}
          tint={los > 0 ? "down" : "idle"}
        />
        <KpiCard
          label="Suhu"
          value={d.temperature_c === null ? "—" : `${Number(d.temperature_c).toFixed(0)}°C`}
          context={`sinkron ${fmtDateTime(d.last_sync_at)}`}
          icon={<Thermometer size={16} aria-hidden />}
          tint="warn"
        />
      </div>

      <OltHealthStrip d={d} />

      {/* Tab pill menempel di bawah header aplikasi (bukan header tabel;
          thead tabel tidak pernah sticky, putusan terkunci 2026-10-29). */}
      <div className="sticky top-14 z-20 mb-4 bg-app py-2">
        <PillTabs
          label="Tab Detail OLT"
          tabs={tabs.map((t) => ({ value: t, label: t === "Daftar ONU" ? `Daftar ONU · ${nf.format(d.onu_count)}` : t }))}
          value={tab}
          onChange={setTab}
        />
      </div>

      {tab === "Detail OLT" && (
        <OltDetailTab d={d} oltId={oltId} isManager={isManager} onOpenOnuTab={() => setTab("Daftar ONU")} />
      )}
      {tab === "Kartu OLT" && <OltCardsTable cards={d.cards} />}
      {tab === "Port PON" && <OltPonTable ports={d.pon_ports} oltId={oltId} isManager={isManager} />}
      {tab === "Uplink" && <OltInterfacesTab oltId={oltId} />}
      {tab === "VLAN" && <OltVlansTab oltId={oltId} uplinkPorts={d.uplink_ports} />}
      {tab === "Daftar ONU" && <OltDaftarOnuTab oltId={oltId} />}
      {tab === "Pool IP" && <OltPoolsTab oltId={oltId} />}
      {tab === "ACL Remote" && <OltAclsTab oltId={oltId} />}
      {tab === "Profil VoIP" && <OltVoipTab oltId={oltId} />}
      {tab === "Monitoring" && <OltMonitoringTab d={d} oltId={oltId} />}
      {tab === "Lanjutan" && <OltAdvancedTab oltId={oltId} />}
    </>
  );
}
