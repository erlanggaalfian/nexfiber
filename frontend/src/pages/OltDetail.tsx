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
import { detailCardShell } from "../components/ui/Card";
import { sectionTitle } from "../components/ui/KpiCard";
import { useEffect, useState } from "react";
import { ArrowClockwise, Broadcast, Cpu, PlugsConnected } from "@phosphor-icons/react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useNavigate, useParams, useSearchParams } from "react-router";
import {
  BackLink, ErrorPage, NoticeBanner, NotFoundPage, PageTitle, StaleBanner, fmtAgo, fmtDateTime, nf, oltDownAdjective, vendorLabel,
} from "../components/data";
/* Kapsul status ui yang sama dengan Daftar OLT Dashboard dan OLT
   Management (putaran 138): strip kepala ini tidak lagi memakai
   bentuk teks polos data.tsx. */
import { StatusBadge } from "../components/ui/StatusBadge";
import { OltSyncProgress } from "../components/OltSyncProgress";
import { Button } from "../components/ui/button";
import { OltKpiRow } from "../components/olt/OltKpiRow";
import { PillTabs, pillTabId } from "../components/ui/PillTabs";
import { useToast } from "../components/ui/Toast";
import { useAuth } from "../lib/auth";
import { api, ApiError, type OltDetail as Detail } from "../lib/api";
import { canonicalIdParam } from "../lib/pagination";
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
import { OLT_MANAGER_ONLY as MANAGER_ONLY, OLT_TABS as TABS, OltDetailSkeleton, resolveOltTab as resolveTab, type OltTab as Tab } from "../components/olt/OltDetailSkeleton";
import { mutedText } from "../components/crud";


/** Keadaan kosong tab live (Kartu, Port PON, Uplink) saat OLT tidak
 *  terjangkau: data basi tidak ditampilkan seolah data kini. */
function UnreachableTab({ title, status, lastSyncAt, onSync, syncing, inactive = false }: {
  title: string; status: string; lastSyncAt: string | null; onSync: () => void; syncing: boolean;
  /* OLT nonaktif ditolak antre job 409 backend: tombol
     sinkron terhalang berpenjelasan, bukan mengirim
     permintaan yang pasti ditolak (putaran 273). */
  inactive?: boolean;
}) {
  const [inactiveNote, setInactiveNote] = useState(false);
  /* Ikon tab yang sama dengan ikon kosong tabelnya saat OLT
     terjangkau (Cpu Kartu OLT, Broadcast Port PON,
     PlugsConnected Uplink): panel ini menggantikan TabHead dan
     tabelnya, jadi judulnya setinggi judul tab text-lg dan
     berikon lingkaran seperti EmptyPageCard, bukan judul
     text-base polos satu-satunya di tabpanel ini
     (putaran 147). */
  const icon = title === "OLT Cards" ? <Cpu size={24} /> : title === "PON Ports" ? <Broadcast size={24} /> : <PlugsConnected size={24} />;
  return (
    /* Bantalan kartu aplikasi 20/24px dan aksi fiber ukuran md
       seperti keadaan kosong/ErrorState lain: bantalan 24/32px
       keluarga kartu auth dan tombol sm lama membuat panel ini
       satu-satunya keadaan kosong tab yang lebih renggang dan
       beraksi lebih kecil (putaran 113). */
    <section className={`entrance ${detailCardShell} text-center`}>
      <span aria-hidden className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-full bg-subtle text-muted">
        {icon}
      </span>
      <h2 className={sectionTitle}>{title} not available yet</h2>
      <p className={`mx-auto mt-1.5 max-w-md ${mutedText}`}>
        The OLT is {oltDownAdjective(status)}, so this tab cannot be read yet.{" "}
        {lastSyncAt ? <>Last synced data <span className="font-mono-num">{fmtDateTime(lastSyncAt)}</span> (<span className="font-mono-num">{fmtAgo(lastSyncAt)}</span>).</> : "Never synced yet."}
      </p>
      <Button className="mt-4" variant="fiber" blocked={inactive}
              aria-label={inactive ? "Try syncing: this OLT is inactive, enable it in OLT Management first" : undefined}
              onClick={() => (inactive ? setInactiveNote(true) : onSync())} disabled={syncing} busy={syncing}>
        <ArrowClockwise size={14} aria-hidden /> {syncing ? "Queued…" : "Try syncing"}
      </Button>
      {inactiveNote && inactive && (
        <p role="status" className={`mx-auto mt-3 max-w-md ${mutedText}`}>
          This OLT is inactive, so device jobs cannot be queued. Enable it in OLT Management first.
        </p>
      )}
    </section>
  );
}

export function OltDetail() {
  const { id } = useParams();
  /* Id segmen dinilai bentuk kanonis backend (digit, 1..
     bigint): Number(id) lama menerima 007, +7, 7e0, dan
     0x7 sebagai OLT 7 lalu alamat non-kanonis menetap
     (putaran 273). */
  const canonicalId = canonicalIdParam(id ?? null);
  const oltId = canonicalId === "" ? NaN : Number(canonicalId);
  const validId = canonicalId !== "";
  const { isManager } = useAuth();
  const tabs = isManager ? TABS : TABS.filter((t) => !MANAGER_ONLY.includes(t));
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const tabParam = resolveTab(params.get("tab"));
  const tab: Tab = tabParam !== null && tabs.includes(tabParam) ? tabParam : "OLT Detail";
  const setTab = (t: Tab) => {
    const p = new URLSearchParams();
    if (t !== "OLT Detail") p.set("tab", t);
    setParams(p, { replace: true });
  };
  /* Alamat dikanonisasi ke tab yang benar-benar tampil:
     alias lama (VLANs, Konfigurasi), huruf berbeda, tab tak
     dikenal, dan tab khusus pengelola untuk peran user
     tidak boleh menetap di URL sementara tab lain yang
     tampil (putaran 271, pola parameter kanonis 270).
     Segmen id ikut dikanonisasi dan kunci asing dibuang
     (whitelist seperti Configured putaran 272): satu-satunya
     parameter halaman ini adalah tab (putaran 273). */
  useEffect(() => {
    if (!validId) return;
    const canonical = tab === "OLT Detail" ? null : tab;
    const p = new URLSearchParams();
    if (canonical !== null) p.set("tab", canonical);
    const search = p.toString();
    if (id !== canonicalId || params.toString() !== search) {
      navigate(`/olt/${canonicalId}${search ? `?${search}` : ""}`, { replace: true });
    }
  }, [id, canonicalId, validId, params, tab, navigate]);
  const syncAll = useSyncAll(oltId);
  const toast = useToast();
  const [saveNote, setSaveNote] = useState(false);
  const saveConfig = useMutation({
    mutationFn: () => api(`/api/olts/${oltId}/save-config`, { method: "POST" }),
    // Sukses tidak lagi diam: job simpan berjalan di latar belakang,
    // toast menyebutnya seperti tab Lanjutan menyebut jobnya.
    onSuccess: () => toast.success("Save configuration job queued"),
  });

  const q = useQuery({
    queryKey: ["olts", oltId, "detail"],
    queryFn: () => api<Detail>(`/api/olts/${oltId}/detail`),
    enabled: validId,
  });
  // Nota terhalang Simpan konfigurasi hanya untuk klik yang baru
  // terjadi: tanpa reset, nota lama muncul lagi tanpa klik bila
  // OLT sempat terjangkau lalu tidak terjangkau lagi
  // (putaran 125).
  useEffect(() => {
    if (q.data?.status === "online") setSaveNote(false);
  }, [q.data?.status]);

  // Id bukan bilangan bulat positif (mis. /olt/abc): halaman tidak
  // ditemukan, bukan skeleton selamanya dari query nonaktif.
  if (!validId) {
    return <NotFoundPage title="OLT not found" detail="The OLT number in this address is not valid." />;
  }
  if (q.isPending) return <OltDetailSkeleton tab={tab} isManager={isManager} />;
  if (!q.data) {
    if (q.error instanceof ApiError && q.error.status === 404) {
      return <NotFoundPage title="OLT not found" detail="The OLT you are looking for does not exist or has been deleted." />;
    }
    return <ErrorPage title="OLT Detail" message={`Failed to load OLT Detail: ${q.error?.message ?? ""}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} />;
  }
  const d = q.data;
  const online = d.onu_by_status.online ?? 0;
  const los = d.onu_by_status.los ?? 0;
  const unknown = d.onu_by_status.unknown ?? 0;
  // OLT tidak terjangkau (prototipe putaran 13-14): angka status ONU di
  // bawahnya adalah data terakhir, bukan keadaan kini. KPI status tampil
  // strip, tab live tampil keadaan kosong jujur, tab konfigurasi diberi
  // catatan bahwa perubahan belum dapat dikirim ke OLT.
  const unreachable = d.status !== "online";
  /* OLT nonaktif: statusnya beku pada bacaan terakhir dan
     backend menolak antre job 409 (get_olt_for_action).
     Keadaan ini dinyatakan apa adanya: status kini tidak
     diketahui, aksi job terhalang berpenjelasan, suntingan
     DB murni tetap boleh (putaran 273, kelas F272-A1). */
  const inactive = !d.is_active;
  const statusCurrent = !unreachable && !inactive;
  /* Kapasitas total adalah jumlah kapasitas per PON
     (override max_onus per port menang atas default OLT):
     perkalian pon_port_count × default lama mengabaikan
     override (putaran 273). */
  const totalCapacity = d.pon_ports.length > 0
    ? d.pon_ports.reduce((sum, p) => sum + p.capacity, 0)
    : d.pon_port_count * d.max_onu_per_port;
  /* Kata keadaan banner mengikuti status enum-nya: OLT offline
     tidak disebut unreachable (putaran 265). */
  const downWord = oltDownAdjective(d.status);
  const lastSync = fmtDateTime(d.last_sync_at);
  const configTabs: Tab[] = ["OLT Detail", "VLAN", "IP Pools", "Remote ACL", "VoIP Profiles", "Advanced"];

  return (
    <>
      {/* mb-6: banner setingkat bagian di halaman ini berjarak 24px
          ke blok berikutnya seperti banner tak terjangkau di bawah
          (ritme antar bagian putaran 167). */}
      {q.isError && <StaleBanner className="mb-6" onRetry={() => q.refetch()} busy={q.isFetching} />}
      {/* Mobile sudah punya panah kembali di header aplikasi; tautan ini
          hanya untuk desktop supaya tidak ada dua tombol kembali. */}
      <BackLink to="/settings/olts" label="OLT Management" className="mb-1 hidden lg:inline-flex" />
      <PageTitle title={d.name} />
      {/* Distance antar bagian 24px (ritme putaran 166-167, setara
          bantalan kartu p-6) seperti Detail ONU dan Settings:
          blok kepala, KPI, strip kesehatan, dan tab mengikuti
          ritme yang sama dengan isi tab Detail OLT. */}
      <div className={`entrance mb-6 flex flex-wrap items-center gap-x-4 gap-y-3 ${detailCardShell}`}>
        {/* OLT nonaktif tidak mengaku status beku sebagai
            keadaan kini: kapsulnya Unknown seperti Dashboard
            putaran 272, status terakhir disebut di banner. */}
        <StatusBadge status={inactive ? "unknown" : d.status} withLabel />
        {inactive && <span className={mutedText}>Inactive</span>}
        <span className="min-w-0 break-words font-mono-num text-sm">{d.host}</span>
        {/* Model kode mono seperti permukaan OLT lain sejak
            putaran 148 (daftar OLT, Dashboard, Graph Data): kepala
            ini satu-satunya permukaan OLT yang masih sans
            (putaran 149). */}
        <span className={mutedText}>{vendorLabel(d.vendor)} <span className="font-mono-num">{d.model}</span></span>
        {isManager && (
          <span className="ml-auto flex flex-wrap items-center gap-x-2 gap-y-3">
            {/* Sinkronkan = POST /api/olts/{id}/sync-all. Save configuration
                = POST /api/olts/{id}/save-config (job save_olt_config yang
                sama dengan jadwal per jam, endpoint ditambah 2026-12-02). */}
            {/* OLT tidak terjangkau: tombol terhalang berpenjelasan,
                klik menampilkan catatan sebabnya di kartu ini, bukan
                mati ber-title yang tidak tampil di sentuh. */}
            <Button size="sm" blocked={unreachable || inactive} disabled={saveConfig.isPending} busy={saveConfig.isPending}
                    aria-label={inactive ? "Save configuration: this OLT is inactive, enable it in OLT Management first" : unreachable ? `Save configuration: OLT ${downWord}, the configuration cannot be saved to the device yet` : undefined}
                    onClick={() => (unreachable || inactive ? setSaveNote(true) : saveConfig.mutate())}>
              {saveConfig.isPending ? "Queued…" : "Save configuration"}
            </Button>
            {/* Satu tombol solid per layar: tab Detail OLT (Ubah pengaturan),
                VLAN, Pool IP, ACL Remote, Profil VoIP, dan Lanjutan
                (Simpan) punya tombol solid sendiri, jadi Sinkronkan
                turun menjadi sekunder di tab itu. Lanjutan sempat
                tertinggal dari daftar ini sehingga dua tombol solid
                tampil bersamaan (putaran 125). Tab live (Kartu OLT,
                Port PON, Uplink) saat OLT tak terjangkau ikut turun:
                panel UnreachableTab di bawahnya membawa tombol fiber
                "Coba sinkronkan" untuk aksi yang sama, jadi tombol
                kepala ini adalah solid kedua berlabel sama persis
                (putaran 131). Keadaan kosong Kartu OLT dan Port PON
                yang terjangkau membawa tombol fiber Sinkronkan yang
                sama sejak putaran 133, jadi kepala ikut turun
                selama daftarnya kosong. */}
            <Button size="sm" blocked={inactive}
                    aria-label={inactive ? "Sync: this OLT is inactive, enable it in OLT Management first" : undefined}
                    variant={["OLT Detail", "VLAN", "IP Pools", "Remote ACL", "VoIP Profiles", "Advanced"].includes(tab) || (unreachable && ["OLT Cards", "PON Ports", "Uplink"].includes(tab)) || (!unreachable && ((tab === "OLT Cards" && d.cards.length === 0) || (tab === "PON Ports" && d.pon_ports.length === 0))) ? "secondary" : "fiber"} onClick={() => (inactive ? setSaveNote(true) : syncAll.mutate())} disabled={syncAll.isPending} busy={syncAll.isPending}>
              <ArrowClockwise size={14} aria-hidden /> {syncAll.isPending ? "Queued…" : unreachable ? "Try syncing" : "Sync"}
            </Button>
          </span>
        )}
        <OltSyncProgress oltId={oltId} showIdle />
        {/* Galat aksi di dalam kartu kepala memakai keluarga banner
            halaman yang sama (rounded-xl, semibold, sm:px-5): teks
            merah lepas lama terbaca catatan kaki padahal aksi yang
            baru ditekan gagal (putaran 115). Nota terhalang menjadi
            banner netral seperti nota Daftar ONU tak terjangkau. */}
        {syncAll.isError && (
          <NoticeBanner tone="down" className="w-full">Sync failed: {syncAll.error.message}</NoticeBanner>
        )}
        {saveConfig.isError && (
          <NoticeBanner tone="down" className="w-full">Save configuration failed: {saveConfig.error.message}</NoticeBanner>
        )}
        {saveNote && inactive && (
          <NoticeBanner tone="neutral" role="status" className="w-full">
            This OLT is inactive, so device jobs cannot be queued. Enable it in OLT Management first.
          </NoticeBanner>
        )}
        {saveNote && !inactive && unreachable && (
          <NoticeBanner tone="neutral" role="status" className="w-full">
            The OLT is {downWord}, so the configuration cannot be saved to the device yet. Try syncing first until the OLT responds.
          </NoticeBanner>
        )}
      </div>

      {inactive && (
        <NoticeBanner tone="neutral" role="status" className="mb-6">
          This OLT is inactive. Device jobs (sync, save configuration, VLAN and port changes) cannot be queued until it is enabled again in OLT Management; the data below is from the last sync
          {d.last_sync_at ? <> <span className="font-mono-num">{lastSync}</span> (<span className="font-mono-num">{fmtAgo(d.last_sync_at)}</span>)</> : " (never synced yet)"}
          {" "}and its current status is unknown.
        </NoticeBanner>
      )}

      {unreachable && !inactive && (
        /* Keluarga banner bersama (rounded-xl, semibold, sm:px-5)
           seperti banner tak terjangkau Detail ONU dan Graph Data:
           bentuk lama tanpa semibold terbaca keterangan biasa
           padahal seluruh angka di bawahnya data terakhir
           (putaran 111). */
        <NoticeBanner tone="down" className="mb-6">
          The OLT is {downWord}.{" "}
          {d.last_sync_at
            ? <>The data below is from the last sync <span className="font-mono-num">{lastSync}</span> (<span className="font-mono-num">{fmtAgo(d.last_sync_at)}</span>); ONU status cannot be confirmed until the OLT responds again.</>
            : "Never synced yet. ONU status cannot be confirmed until the OLT responds again."}
        </NoticeBanner>
      )}

      <OltKpiRow
        className="mb-6"
        onuCount={d.onu_count}
        capacity={totalCapacity}
        online={online}
        los={los}
        unknown={unknown}
        statusOnline={statusCurrent}
        temperatureC={d.temperature_c}
        lastSyncAt={d.last_sync_at}
      />

      <OltHealthStrip d={d} />

      {/* Tab pill menempel di bawah header aplikasi (bukan header tabel;
          thead tabel tidak pernah sticky, putusan terkunci 2026-10-29). */}
      {/* Bantalan vertikal saja: bantalan horizontal pembungkus ditambah
          px-1 PillTabs membuat pill menjorok dari tepi kolom konten,
          sementara kartu KPI dan tabel rata tepi. */}
      <div className="sticky top-[calc(3.5rem+env(safe-area-inset-top))] z-20 mb-6 rounded-xl bg-app py-2 lg:top-14">
        <PillTabs
          label="OLT Detail tabs"
          idPrefix="olt-detail"
          tabs={tabs.map((t) => ({ value: t, label: t === "ONU List" ? <>ONU List · <span className="font-mono-num">{nf.format(d.onu_count)}</span></> : t }))}
          value={tab}
          onChange={setTab}
        />
      </div>

      {/* Isi tab adalah tabpanel tab aktifnya: pembaca layar tahu
          wilayah ini milik tab yang mana, bukan isi lepas sesudah
          daftar tab. Satu wadah dipakai bergantian mengikuti tab. */}
      <div role="tabpanel" id={pillTabId("olt-detail", tab, "panel")} aria-labelledby={pillTabId("olt-detail", tab, "tab")} tabIndex={0} className="outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
      {unreachable && configTabs.includes(tab) && (
        /* Banner nota netral satu keluarga dengan nota Detail ONU
           dan Authorize (border-line bg-sunken, semibold,
           sm:px-5): bentuk lama text-muted tanpa semibold terbaca
           catatan kaki, padahal perubahan di tab ini belum dapat
           dikirim ke device (putaran 111). */
        <NoticeBanner tone="neutral" role="status" className="mb-6">
          What you see is the saved configuration. Changes cannot be sent to the OLT until it responds again.
        </NoticeBanner>
      )}
      {tab === "OLT Detail" && (
        <OltDetailTab d={d} oltId={oltId} isManager={isManager} onOpenOnuTab={() => setTab("ONU List")} />
      )}
      {tab === "OLT Cards" && (unreachable
        ? <UnreachableTab title="OLT Cards" status={d.status} lastSyncAt={d.last_sync_at} inactive={inactive} onSync={() => syncAll.mutate()} syncing={syncAll.isPending} />
        : <OltCardsTable cards={d.cards} inactive={inactive} onSync={() => (inactive ? setSaveNote(true) : syncAll.mutate())} syncing={syncAll.isPending} />)}
      {tab === "PON Ports" && (unreachable
        ? <UnreachableTab title="PON Ports" status={d.status} lastSyncAt={d.last_sync_at} inactive={inactive} onSync={() => syncAll.mutate()} syncing={syncAll.isPending} />
        : <OltPonTable ports={d.pon_ports} cards={d.cards} oltId={oltId} isManager={isManager} inactive={inactive} onSync={() => (inactive ? setSaveNote(true) : syncAll.mutate())} syncing={syncAll.isPending} />)}
      {tab === "Uplink" && (unreachable
        ? <UnreachableTab title="Uplink" status={d.status} lastSyncAt={d.last_sync_at} inactive={inactive} onSync={() => syncAll.mutate()} syncing={syncAll.isPending} />
        : <OltInterfacesTab oltId={oltId} inactive={inactive} />)}
      {tab === "VLAN" && <OltVlansTab oltId={oltId} uplinkPorts={d.uplink_ports} inactive={inactive} />}
      {tab === "ONU List" && (
        <>
          {unreachable && (
            /* Nota netral satu keluarga dengan nota konfigurasi
                tersimpan tab lain di panel yang sama: teks muted
                polos lama terbaca catatan kaki padahal daftar di
                bawahnya data terakhir (putaran 113). */
            <NoticeBanner tone="neutral" role="status" className="mb-6">
              {d.last_sync_at ? <>The ONU List below shows data from the last sync <span className="font-mono-num">{lastSync}</span>.</> : "Never synced yet."}
            </NoticeBanner>
          )}
          <OltDaftarOnuTab oltId={oltId} />
        </>
      )}
      {tab === "IP Pools" && <OltPoolsTab oltId={oltId} />}
      {tab === "Remote ACL" && <OltAclsTab oltId={oltId} />}
      {tab === "VoIP Profiles" && <OltVoipTab oltId={oltId} />}
      {tab === "Monitoring" && <OltMonitoringTab d={d} oltId={oltId} inactive={inactive} />}
      {tab === "Advanced" && <OltAdvancedTab oltId={oltId} inactive={inactive} />}
      </div>
    </>
  );
}
