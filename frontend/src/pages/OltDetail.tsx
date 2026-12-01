/** Detail OLT (PRD 3.4.7, DESIGN 12). Satu halaman, tab Monitoring / VLANs / Konfigurasi /
 *  Daftar ONU. Role user hanya melihat Monitoring dan Daftar ONU.
 *
 *  Halaman ini hanya komposisi: judul, strip status, health strip, tab bar,
 *  dan sakelar tab.
 *  Isi tiap tab tinggal di components/olt/ (OltMonitoringTab, OltVlansTab,
 *  OltInterfacesTab, OltKonfigurasiTab, OltDaftarOnuTab). Semua tabel/drawer
 *  memakai komponen bersama di components/crud.tsx dan data.tsx — jangan
 *  menulis markup tabel atau drawer sendiri di sini, itu yang membuat halaman kehilangan
 *  animasi MOTION 2 (lihat bug UserManagement sebelumnya).
 */
import { ArrowLeft } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router";
import {
  ErrorState, PageTitle, Skeleton, StatusBadge, nf,
} from "../components/data";
import { OltSyncProgress } from "../components/OltSyncProgress";
import { useAuth } from "../lib/auth";
import { api, type OltDetail as Detail } from "../lib/api";
import { OltHealthStrip } from "../components/olt/OltHealthStrip";
import { OltMonitoringTab } from "../components/olt/OltMonitoringTab";
import { OltVlansTab } from "../components/olt/OltVlansTab";
import { OltInterfacesTab } from "../components/olt/OltInterfacesTab";
import { OltKonfigurasiTab } from "../components/olt/OltKonfigurasiTab";
import { OltDaftarOnuTab } from "../components/olt/OltDaftarOnuTab";

const TABS = ["Monitoring", "VLANs", "Interfaces", "Konfigurasi", "Daftar ONU"] as const;
type Tab = (typeof TABS)[number];
const MANAGER_ONLY: Tab[] = ["VLANs", "Interfaces", "Konfigurasi"];

export function OltDetail() {
  const { id } = useParams();
  const oltId = Number(id);
  const { isManager } = useAuth();
  const tabs = isManager ? TABS : TABS.filter((t) => !MANAGER_ONLY.includes(t));
  const [params, setParams] = useSearchParams();
  const tabParam = params.get("tab") as Tab | null;
  const tab: Tab = tabParam !== null && tabs.includes(tabParam) ? tabParam : "Monitoring";
  const setTab = (t: Tab) => {
    const p = new URLSearchParams(params);
    if (t === "Monitoring") p.delete("tab"); else p.set("tab", t);
    setParams(p, { replace: true });
  };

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

  return (
    <>
      <PageTitle title={d.name}>
        <Link to="/settings/olts" className="text-fiber hover:underline">
          <ArrowLeft size={16} className="inline" /> OLT
        </Link>
      </PageTitle>
      <div className="entrance mb-3 flex flex-wrap items-center gap-3 rounded-xl border border-subtle bg-surface p-4 sm:p-5">
        <StatusBadge status={d.status} withLabel />
        <span className="min-w-0 break-all font-mono-num text-sm">{d.host}</span>
        <span className="text-sm text-muted">{d.vendor} {d.model}</span>
        <span className="ml-auto text-sm">
          <span className="font-mono-num font-semibold">{nf.format(online)}</span>
          <span className="text-muted"> / {nf.format(d.onu_count)} ONU online</span>
        </span>
        {/* Progres sinkron otomatis; satu baris penuh di mobile maupun desktop. */}
        <OltSyncProgress oltId={oltId} showIdle />
      </div>

      {/* Health Strip (UX-04): anomali dari data detail yang sama, di atas tab. */}
      <OltHealthStrip d={d} />

      {/* z-20 di bawah header aplikasi z-40. thead tabel sudah tidak sticky
          (putusan user 2026-10-29), jadi bar tab ini tidak mungkin bersaing
          offset dengan header tabel. top-14 = header aplikasi 56px (D5 revisi
          2026-11-30); bg-surface penuh supaya konten yang lewat di bawah
          tidak tembus. */}
      {/* Tab gaya clean underline (Precision Utility): tab aktif garis bawah 2px
          bg-brand + teks brand tegas; nonaktif muted. Urutan tab dipertahankan. */}
      <div className="sticky top-14 z-20 mb-3 flex gap-1 overflow-x-auto border-b bg-surface [scrollbar-width:none] [&::-webkit-scrollbar]:hidden" role="tablist">
        {tabs.map((t) => (
          <button
            key={t}
            type="button"
            role="tab"
            aria-selected={tab === t}
            onClick={() => setTab(t)}
            className={`-mb-px whitespace-nowrap border-b-2 px-3 py-2 text-sm transition-colors duration-150 ease-out motion-reduce:transition-none max-lg:min-h-12 ${
              tab === t ? "border-brand font-semibold text-brand" : "border-transparent text-muted hover:text-ink"
            }`}
          >
            {t === "Daftar ONU" ? `Daftar ONU · ${nf.format(d.onu_count)}` : t}
          </button>
        ))}
      </div>

      {tab === "Monitoring" && <OltMonitoringTab d={d} oltId={oltId} />}
      {tab === "VLANs" && <OltVlansTab oltId={oltId} uplinkPorts={d.uplink_ports} />}
      {tab === "Interfaces" && <OltInterfacesTab oltId={oltId} />}
      {tab === "Konfigurasi" && <OltKonfigurasiTab d={d} />}
      {tab === "Daftar ONU" && <OltDaftarOnuTab oltId={oltId} />}
    </>
  );
}
