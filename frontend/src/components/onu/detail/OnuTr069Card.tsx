/** Panel TR-069 Detail ONU: profil ACS, data device GenieACS, dan aksi
 *  job (pasang/lepas profil via CLI OLT; refresh/reboot/reset/ubah
 *  parameter via NBI). Tanpa optimistic update: hasil job tampil lewat
 *  JobTrace dan data dimuat ulang sesudah job selesai.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import {
  ArrowClockwise, Broadcast, CaretDown, ChartLine, Globe, Info,
  MagnifyingGlass, Pencil, PhoneCall, PlugsConnected, Plus, ShareNetwork,
  ShieldCheck, Trash, Users,
} from "@phosphor-icons/react";
import { Confirm, Drawer, Field, JobTrace, input } from "../../crud";
import { Help, ModalShell, PasswordInput, Radios, Row as ModalRow, Select } from "../modals/ModalShell";
import { fmtAgo, formatBytes } from "../../data";
import { Button } from "../../ui/button";
import { TonePill } from "../../ui/StatusBadge";
import { useToast } from "../../ui/Toast";
import {
  api, type OnuDetail, type OnuTr069, type Tr069Profile,
} from "../../../lib/api";
import { useJob } from "../../../lib/jobs";
import { Section } from "./shared";

type PppEdit = { path: string; username: string | null; vlan: unknown; nat: boolean | null };
type WlanEdit = {
  index: number; ssid: string | null; channel: unknown;
  auto_channel: boolean | null; ssid_broadcast: boolean | null; enable: boolean | null;
  radio_enabled?: boolean | null; beacon_type?: string | null;
  wpa_encryption?: string | null; tx_power?: unknown;
  tx_power_supported?: string | null; max_devices?: unknown;
  regulatory_domain?: string | null; standard?: string | null;
};

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 py-1">
      <span className="w-40 shrink-0 text-sm text-muted">{label}</span>
      <span className="min-w-0 text-sm">{children}</span>
    </div>
  );
}

const dash = (v: unknown) => (v == null || v === "" ? "—" : String(v));
const yesNo = (v: boolean | null | undefined) => (v == null ? "—" : v ? "Ya" : "Tidak");
/* Ukuran byte memakai formatBytes bersama di components/data. */
const fmtUptime = (v: unknown) => {
  const n = typeof v === "number" ? v : Number(v);
  if (!Number.isFinite(n) || n <= 0) return "—";
  const d = Math.floor(n / 86400), h = Math.floor((n % 86400) / 3600), m = Math.floor((n % 3600) / 60);
  return [d ? `${d} hari` : "", h ? `${h} jam` : "", `${m} mnt`].filter(Boolean).join(" ");
};
const fmtSpeed = (v: unknown) => {
  const s = dash(v);
  const m = s.match(/^(?:Auto_)?(\d+)$/);
  return m ? `${m[1]} Mbps${s.startsWith("Auto") ? " (auto)" : ""}` : s;
};
const fmtDuplex = (v: unknown) => {
  const s = dash(v);
  if (s === "Auto_Half") return "Half (auto)";
  if (s === "Auto_Full") return "Full (auto)";
  return s;
};
const fmtRam = (kb: unknown) => {
  const n = typeof kb === "number" ? kb : Number(kb);
  return Number.isFinite(n) ? `${Math.round(n / 1024)} MB` : "—";
};

/** Kartu akordeon panel TR-069: kepala bisa diklik untuk buka tutup,
 *  isi tampil dengan animasi tinggi halus. Ikon + judul + ringkasan
 *  satu baris di kepala; tombol muat ulang subtree dan Ubah di kanan. */
function AccordionCard({ icon, title, summary, defaultOpen, onRefresh, refreshBusy, onEdit, editDisabled, editTitle, children }: {
  icon: React.ReactNode; title: string; summary?: string;
  defaultOpen?: boolean;
  onRefresh?: () => void; refreshBusy?: boolean;
  onEdit?: () => void; editDisabled?: boolean; editTitle?: string;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(!!defaultOpen);
  return (
    <div className="overflow-hidden rounded-xl border border-line bg-surface">
      <div className="flex items-center gap-2 pr-2">
        <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
                className="flex min-w-0 flex-1 items-center gap-3 px-3.5 py-3 text-left">
          <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-brand-soft text-brand">
            {icon}
          </span>
          <span className="min-w-0">
            <span className="block truncate text-sm font-semibold text-ink">{title}</span>
            {summary && <span className="block truncate text-xs text-muted">{summary}</span>}
          </span>
          <CaretDown size={16} aria-hidden
                     className={`ml-auto shrink-0 text-muted transition-transform duration-300 ${open ? "rotate-180" : ""}`} />
        </button>
        {onEdit && (
          <Button size="sm" variant="quiet" disabled={editDisabled} title={editTitle}
                  onClick={onEdit}>
            <Pencil size={14} aria-hidden /> Ubah
          </Button>
        )}
        {onRefresh && (
          <Button size="sm" variant="quiet" busy={refreshBusy} title="Muat ulang dari perangkat"
                  onClick={onRefresh} aria-label={`Muat ulang ${title}`}>
            <ArrowClockwise size={14} aria-hidden />
          </Button>
        )}
      </div>
      <div className="grid transition-[grid-template-rows] duration-300 ease-out"
           style={{ gridTemplateRows: open ? "1fr" : "0fr" }}>
        <div className="min-h-0 overflow-hidden">
          <div className="border-t border-subtle px-3.5 py-2.5">{children}</div>
        </div>
      </div>
    </div>
  );
}

export function OnuTr069Card({ d, embedded, watchJobId }: {
  d: OnuDetail; embedded?: boolean;
  /** Job dari popup profil: panel menontonnya di latar belakang
   *  (popup langsung tertutup sesudah job dibuat). */
  watchJobId?: number | null;
}) {
  const qc = useQueryClient();
  const [jobId, setJobId] = useState<number | null>(null);
  useEffect(() => {
    if (watchJobId != null) setJobId(watchJobId);
  }, [watchJobId]);
  const [profileId, setProfileId] = useState<string>("");
  const [confirm, setConfirm] = useState<"factory-reset" | "delete-device" | "remove" | null>(null);
  const [pppEdit, setPppEdit] = useState<PppEdit | null>(null);
  const [wlanEdit, setWlanEdit] = useState<WlanEdit | null>(null);
  const [mappingDelete, setMappingDelete] = useState<string | null>(null);

  const tr069 = useQuery({
    queryKey: ["onu-tr069", d.id],
    queryFn: () => api<OnuTr069>(`/api/onus/${d.id}/tr069`),
  });
  const profiles = useQuery({
    queryKey: ["tr069-profiles"],
    queryFn: () => api<Tr069Profile[]>("/api/settings/tr069/profiles"),
  });
  const job = useJob(jobId);
  const jobDone = job.data && ["success", "failed", "cancelled"].includes(job.data.status);
  useEffect(() => {
    if (jobDone) {
      qc.invalidateQueries({ queryKey: ["onu-tr069", d.id] });
      qc.invalidateQueries({ queryKey: ["onus", d.serial_number] });
      qc.invalidateQueries({ queryKey: ["onu", d.id] });
    }
  }, [jobDone, qc, d.id, d.serial_number]);

  const act = useMutation({
    mutationFn: ({ kind, body }: { kind: string; body: Record<string, unknown> }) =>
      api<{ job_id: number }>(`/api/onus/${d.id}/tr069/actions/${kind}`, {
        method: "POST", json: body,
      }),
    onSuccess: (r) => setJobId(r.job_id),
  });

  // Setiap panel dibuka, muat ulang semua subtree utama dari
  // perangkat sekali: pohon ACS bersifat malas (parameter baru ada
  // sesudah refreshObject), jadi tanpa ini kartu tampil setengah
  // kosong. Job selesai memicu muat ulang data panel.
  const autoRefreshed = useRef(false);
  const autoRefresh = useMutation({
    mutationFn: (paths: string[]) =>
      api<{ job_id: number }>(`/api/onus/${d.id}/tr069/actions/refresh`, {
        method: "POST", json: { paths },
      }),
    onSuccess: (r) => setJobId(r.job_id),
    // Job refresh lain masih berjalan (409) bukan galat untuk
    // ditampilkan: data tetap dimuat job yang sedang berjalan itu.
    onError: () => {},
  });
  useEffect(() => {
    const dev = tr069.data?.device;
    if (autoRefreshed.current || !dev || tr069.data?.config_method !== "tr069") return;
    autoRefreshed.current = true;
    autoRefresh.mutate([
      "InternetGatewayDevice.DeviceInfo",
      "InternetGatewayDevice.LANDevice.1",
      "InternetGatewayDevice.WANDevice.1",
      "InternetGatewayDevice.UserInterface",
      "InternetGatewayDevice.Services.VoiceService.1",
    ]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tr069.data]);

  const t = tr069.data;
  const dev = t?.device ?? null;
  const activeProfiles = (profiles.data ?? []).filter((p) => p.is_active);
  const selectedProfile = profileId || (t?.profile ? String(t.profile.id) : "");

  const headerAction = (
    <div className="flex items-center gap-2">
      <div className="w-44 shrink-0">
      <select
        className={input}
        value={selectedProfile}
        onChange={(e) => setProfileId(e.target.value)}
        aria-label="Profil TR-069"
      >
        <option value="">Pilih profil</option>
        {activeProfiles.map((p) => (
          <option key={p.id} value={p.id}>{p.name}{p.is_default ? " (bawaan)" : ""}</option>
        ))}
      </select>
      </div>
      <Button
        size="sm" variant="primary"
        disabled={!selectedProfile || act.isPending}
        busy={act.isPending}
        onClick={() => act.mutate({ kind: "push-profile", body: { profile_id: Number(selectedProfile) } })}
      >
        Pasang profil
      </Button>
      {t?.config_method === "tr069" && (
        <Button size="sm" variant="danger" onClick={() => setConfirm("remove")}>Lepas TR-069</Button>
      )}
    </div>
  );

  const body = (
    <>
      {tr069.isPending ? (
        <p className="text-muted">Memuat data TR-069</p>
      ) : tr069.isError ? (
        <p className="text-down">{tr069.error.message}</p>
      ) : (
        <>
          <Row label="Metode konfigurasi">
            <TonePill tone={t?.config_method === "tr069" ? "brand" : "idle"}>
              {t?.config_method === "tr069" ? "TR-069" : "OMCI"}
            </TonePill>
            {t?.profile && <span className="ml-2 text-muted">Profil {t.profile.name}</span>}
          </Row>
          {t?.acs_error && <p className="py-1 text-sm text-down">GenieACS: {t.acs_error}</p>}
          {t && t.config_method !== "tr069" && (
            <p className="py-1 text-sm text-muted">
              ONU ini belum memakai TR-069 dari aplikasi. Data ACS di bawah hanya dibaca;
              tombol aksi aktif sesudah profil TR-069 dipasang dari aplikasi.
            </p>
          )}
          {!dev && !t?.acs_error && (
            <p className="py-1 text-sm text-muted">
              ONU ini belum terdaftar di GenieACS. Pasang profil TR-069, lalu tunggu inform pertama dari ONU.
            </p>
          )}
          {dev && (
            <>
            <Tr069Sections
              dev={dev}
              managed={t?.config_method === "tr069"}
              busy={act.isPending}
              onRefresh={(paths) => act.mutate({ kind: "refresh", body: { paths } })}
              onEditPpp={(p) => setPppEdit({ path: p.path, username: p.username, vlan: p.vlan, nat: p.nat })}
              onEditWlan={(w) => setWlanEdit(w)}
              onEdit={(section, payload) => act.mutate({ kind: "set-params", body: { section, ...payload } })}
              onDeleteMapping={(path) => setMappingDelete(path)}
            />
            <div className="mt-3 flex flex-wrap gap-2">
              <Button size="sm" busy={act.isPending} disabled={t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Pasang profil TR-069 dari aplikasi dulu" : undefined}
                      onClick={() => act.mutate({ kind: "refresh", body: {} })}>
                Refresh interfaces
              </Button>
              <Button size="sm" busy={act.isPending} disabled={t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Pasang profil TR-069 dari aplikasi dulu" : undefined}
                      onClick={() => act.mutate({ kind: "reboot", body: {} })}>
                Reboot via TR-069
              </Button>
              <Button size="sm" variant="danger" disabled={t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Pasang profil TR-069 dari aplikasi dulu" : undefined}
                      onClick={() => setConfirm("factory-reset")}>
                Reset pabrik
              </Button>
              <Button size="sm" variant="danger" disabled={t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Pasang profil TR-069 dari aplikasi dulu" : undefined}
                      onClick={() => setConfirm("delete-device")}>
                Hapus dari ACS
              </Button>
            </div>
            </>
          )}
          {act.error && <p className="mt-2 text-sm text-down">{act.error.message}</p>}
          <JobTrace jobId={jobId} />
        </>
      )}

      {confirm === "factory-reset" && (
        <Confirm
          title="Reset pabrik via TR-069?"
          body="ONU kembali ke setelan pabrik dan konfigurasi pelanggan hilang sampai diprovisikan ulang."
          action="Reset pabrik"
          onConfirm={() => { act.mutate({ kind: "factory-reset", body: {} }); setConfirm(null); }}
          onClose={() => setConfirm(null)}
        />
      )}
      {confirm === "delete-device" && (
        <Confirm
          title="Hapus device dari GenieACS?"
          body="Record ACS (termasuk data WiFi/WAN lama) dihapus. ONU mendaftar ulang saat inform berikutnya bila profil TR-069 masih terpasang."
          action="Hapus dari ACS"
          onConfirm={() => { act.mutate({ kind: "delete-device", body: {} }); setConfirm(null); }}
          onClose={() => setConfirm(null)}
        />
      )}
      {confirm === "remove" && (
        <Confirm
          title="Lepas TR-069 dari ONU ini?"
          body="Profil TR-069 dikunci dan dihapus dari ONU lewat OLT; konfigurasi WAN kembali dikelola OMCI."
          action="Lepas TR-069"
          onConfirm={() => { act.mutate({ kind: "push-profile", body: { profile_id: null } }); setConfirm(null); }}
          onClose={() => setConfirm(null)}
        />
      )}
      {mappingDelete && (
        <Confirm
          title="Hapus port forward ini?"
          body="Aturan port forward dihapus dari ONU lewat TR-069."
          action="Hapus port forward"
          onConfirm={() => {
            act.mutate({ kind: "set-params", body: { section: "port_forward", fields: { action: "delete", path: mappingDelete } } });
            setMappingDelete(null);
          }}
          onClose={() => setMappingDelete(null)}
        />
      )}
      {pppEdit && (
        <PppDrawer
          edit={pppEdit}
          onClose={() => setPppEdit(null)}
          onSubmit={(fields) => {
            act.mutate({ kind: "set-params", body: { section: "ppp", fields, base_path: pppEdit.path } });
            setPppEdit(null);
          }}
        />
      )}
      {wlanEdit && (
        <WlanDrawer
          edit={wlanEdit}
          onClose={() => setWlanEdit(null)}
          onSubmit={(fields) => {
            act.mutate({ kind: "set-params", body: { section: "wlan", fields, wlan_index: wlanEdit.index } });
            setWlanEdit(null);
          }}
        />
      )}
    </>
  );

  // Tertanam di kartu Status: panel hanya tampil sesudah tombol TR-069
  // diklik (perintah pemilik 2026-12-04), bukan kartu tersendiri.
  if (embedded) {
    return (
      <div id="tr069" className="mt-3 rounded-xl border border-line bg-sunken/50 p-4">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <span className="text-sm font-semibold text-ink">TR-069</span>
          {headerAction}
        </div>
        {body}
      </div>
    );
  }
  return (
    <Section label="TR-069" card id="tr069" action={headerAction}>
      {body}
    </Section>
  );
}

type DevSummary = NonNullable<OnuTr069["device"]>;
type EditFn = (section: string, payload: Record<string, unknown>) => void;

const IGD = "InternetGatewayDevice";

/** Kartu-kartu akordeon isi device ACS (pola halaman device ACS,
 *  desain Nexfiber): Umum, PPP/IP Interface, Port Forward, LAN DHCP,
 *  LAN Ports + Counters, Wireless LAN + Counters, Survei WiFi, Hosts,
 *  Security, Voice, Device Log. */
function Tr069Sections({ dev, managed, busy, onRefresh, onEditPpp, onEditWlan, onEdit, onDeleteMapping }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: (paths: string[]) => void;
  onEditPpp: (p: DevSummary["ppp"][number]) => void;
  onEditWlan: (w: DevSummary["wlan"][number]) => void;
  onEdit: EditFn;
  onDeleteMapping: (path: string) => void;
}) {
  const [drawer, setDrawer] = useState<string | null>(null);
  const [portEdit, setPortEdit] = useState<NonNullable<DevSummary["lan_ports"]>[number] | null>(null);
  const [voiceEdit, setVoiceEdit] = useState<NonNullable<DevSummary["voice"]>[number] | null>(null);
  const [pfWan, setPfWan] = useState<string | null>(null);
  const g = dev.general;
  const editTitle = managed ? undefined : "Pasang profil TR-069 dari aplikasi dulu";
  const allMappings = [
    ...dev.ppp.flatMap((p) => (p.port_mappings ?? []).map((m) => ({ ...m, wan: p.name ?? "PPPoE" }))),
    ...dev.ip.flatMap((p) => (p.port_mappings ?? []).map((m) => ({ ...m, wan: p.name ?? "IP" }))),
  ];
  const wanBases = [
    ...dev.ppp.map((p) => ({ path: p.path, label: `PPPoE${p.name ? ` · ${p.name}` : ""}` })),
    ...dev.ip.map((p) => ({ path: p.path, label: `IP${p.name ? ` · ${p.name}` : ""}` })),
  ];

  return (
    <div className="mt-2 flex flex-col gap-2">
      <AccordionCard icon={<Info size={16} aria-hidden />} title="Umum"
        summary={[dev.manufacturer, dev.model].filter(Boolean).join(" ") || dev.device_id}
        defaultOpen
        onRefresh={() => onRefresh([`${IGD}.DeviceInfo`])} refreshBusy={busy}
        onEdit={() => setDrawer("general")} editDisabled={!managed} editTitle={editTitle}>
        <Row label="Produsen">{dash(g?.manufacturer)}{g?.manufacturer_oui ? ` (OUI: ${g.manufacturer_oui})` : ""}</Row>
        <Row label="Model">{dash(g?.model ?? dev.model)}</Row>
        <Row label="Versi perangkat lunak"><span className="font-mono-num">{dash(g?.software_version ?? dev.software_version)}</span></Row>
        <Row label="Versi perangkat keras"><span className="font-mono-num">{dash(g?.hardware_version ?? dev.hardware_version)}</span></Row>
        <Row label="Kode provisioning"><span className="font-mono-num">{dash(g?.provisioning_code)}</span></Row>
        <Row label="Model data">{dash(g?.data_model)}</Row>
        <Row label="Nomor seri GPON"><span className="font-mono-num">{dash(g?.gpon_serial)}</span></Row>
        <Row label="Nomor seri TR-069"><span className="font-mono-num">{dash(g?.serial_number ?? dev.serial_number)}</span></Row>
        <Row label="Device ACS"><span className="font-mono-num">{dev.device_id}</span></Row>
        <Row label="Penggunaan CPU">{g?.cpu_usage != null ? `${String(g.cpu_usage)} %` : "—"}</Row>
        <Row label="RAM total">{fmtRam(g?.ram_total_kb)}</Row>
        <Row label="RAM bebas">{fmtRam(g?.ram_free_kb)}</Row>
        <Row label="Uptime">{fmtUptime(g?.uptime)}</Row>
        <Row label="Inform terakhir">{fmtAgo(dev.last_inform)}</Row>
        {dev.optical_power != null && (
          <Row label="Daya optik ACS"><span className="font-mono-num">{String(dev.optical_power)} dBm</span></Row>
        )}
      </AccordionCard>

      {dev.ppp.map((p, i) => (
        <AccordionCard key={p.path} icon={<Globe size={16} aria-hidden />}
          title={`PPP Interface ${i + 1}.1${p.name ? ` · ${p.name}` : ""}`}
          summary={`${p.connection_status ?? "Tidak diketahui"} · ${p.external_ip ?? "—"}`}
          onRefresh={() => onRefresh([p.path])} refreshBusy={busy}
          onEdit={() => onEditPpp(p)} editDisabled={!managed} editTitle={editTitle}>
          <Row label="Status"><TonePill tone={p.connection_status === "Connected" ? "up" : "idle"}>{p.connection_status ?? "Tidak diketahui"}</TonePill></Row>
          <Row label="Nama koneksi">{dash(p.name)}</Row>
          <Row label="Tipe koneksi">{dash(p.connection_type)}</Row>
          <Row label="Nama pengguna"><span className="font-mono-num">{dash(p.username)}</span></Row>
          <Row label="Nama layanan PPPoE"><span className="font-mono-num">{dash(p.service_name)}</span></Row>
          <Row label="IP eksternal"><span className="font-mono-num">{dash(p.external_ip)}</span></Row>
          <Row label="MAC"><span className="font-mono-num">{dash(p.mac)}</span></Row>
          <Row label="VLAN">{dash(p.vlan)}</Row>
          <Row label="NAT">{yesNo(p.nat)}</Row>
          <Row label="MRU">{dash(p.mru)}{p.max_mru != null ? ` (maks ${String(p.max_mru)})` : ""}</Row>
          <Row label="Pemicu koneksi">{dash(p.trigger)}</Row>
          <Row label="Uptime koneksi">{fmtUptime(p.uptime)}</Row>
        </AccordionCard>
      ))}

      <AccordionCard icon={<ShareNetwork size={16} aria-hidden />} title="Port Forward"
        summary={`${allMappings.length} aturan`}
        onRefresh={() => onRefresh(wanBases.map((w) => w.path))} refreshBusy={busy}>
        {allMappings.length === 0 ? (
          <p className="py-1 text-sm text-muted">Belum ada aturan port forward.</p>
        ) : allMappings.map((m) => (
          <div key={m.path} className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-subtle py-1.5 last:border-0">
            <span className="font-mono-num text-sm">
              {dash(m.protocol)} {dash(m.external_port)} → {dash(m.internal_client)}:{dash(m.internal_port)}
            </span>
            <TonePill tone={m.enabled ? "up" : "idle"}>{m.enabled ? "Aktif" : "Nonaktif"}</TonePill>
            <span className="text-xs text-muted">{m.wan}{m.description ? ` · ${m.description}` : ""}</span>
            <span className="ml-auto">
              <Button size="sm" variant="quiet" disabled={!managed} title={editTitle}
                      onClick={() => onDeleteMapping(m.path)}>
                <Trash size={14} aria-hidden /> Hapus
              </Button>
            </span>
          </div>
        ))}
        <div className="pt-2">
          <Button size="sm" disabled={!managed || wanBases.length === 0} title={editTitle}
                  onClick={() => setPfWan(wanBases[0]?.path ?? "")}>
            <Plus size={14} aria-hidden /> Tambah port forward
          </Button>
        </div>
      </AccordionCard>

      {dev.ip.map((p, i) => (
        <AccordionCard key={p.path} icon={<Globe size={16} aria-hidden />}
          title={`IP Interface ${i + 2}.1${p.name ? ` · ${p.name}` : ""}`}
          summary={`${p.connection_status ?? "Tidak diketahui"} · ${p.external_ip ?? "—"}`}
          onRefresh={() => onRefresh([p.path])} refreshBusy={busy}>
          <Row label="Status"><TonePill tone={p.connection_status === "Connected" ? "up" : "idle"}>{p.connection_status ?? "Tidak diketahui"}</TonePill></Row>
          <Row label="Tipe koneksi">{dash(p.connection_type)}</Row>
          <Row label="Pengalamatan">{dash(p.addressing_type)}</Row>
          <Row label="IP eksternal"><span className="font-mono-num">{dash(p.external_ip)}</span></Row>
          <Row label="Subnet"><span className="font-mono-num">{dash(p.subnet_mask)}</span></Row>
          <Row label="Gateway"><span className="font-mono-num">{dash(p.gateway)}</span></Row>
          <Row label="DNS"><span className="font-mono-num">{dash(p.dns)}</span></Row>
          <Row label="MAC"><span className="font-mono-num">{dash(p.mac)}</span></Row>
          <Row label="VLAN">{dash(p.vlan)}</Row>
          <Row label="NAT">{yesNo(p.nat)}</Row>
        </AccordionCard>
      ))}

      <AccordionCard icon={<PlugsConnected size={16} aria-hidden />} title="LAN DHCP Server"
        summary={dev.lan.dhcp_enable ? `Aktif · ${dev.lan.ip ?? "—"}` : "Nonaktif"}
        onRefresh={() => onRefresh([`${IGD}.LANDevice.1.LANHostConfigManagement`])} refreshBusy={busy}
        onEdit={() => setDrawer("lan_dhcp")} editDisabled={!managed} editTitle={editTitle}>
        <Row label="IP LAN"><span className="font-mono-num">{dash(dev.lan.ip)}</span></Row>
        <Row label="Subnet"><span className="font-mono-num">{dash(dev.lan.subnet)}</span></Row>
        <Row label="Server DHCP">{yesNo(dev.lan.dhcp_enable)}</Row>
        <Row label="Rentang DHCP"><span className="font-mono-num">{dash(dev.lan.dhcp_start)} – {dash(dev.lan.dhcp_end)}</span></Row>
        <Row label="Masa sewa">{dev.lan.lease_time != null ? `${String(dev.lan.lease_time)} detik` : "—"}</Row>
        <Row label="DNS"><span className="font-mono-num">{dash(dev.lan.dns_servers)}</span></Row>
        <Row label="Gateway"><span className="font-mono-num">{dash(dev.lan.ip_routers)}</span></Row>
        <Row label="Nama domain">{dash(dev.lan.domain_name)}</Row>
      </AccordionCard>

      <AccordionCard icon={<PlugsConnected size={16} aria-hidden />} title="LAN Ports"
        summary={`${(dev.lan_ports ?? []).filter((p) => p.status === "Up").length} dari ${(dev.lan_ports ?? []).length} port terhubung`}
        onRefresh={() => onRefresh([`${IGD}.LANDevice.1.LANEthernetInterfaceConfig`])} refreshBusy={busy}>
        {(dev.lan_ports ?? []).length === 0 ? (
          <p className="py-1 text-sm text-muted">Data port LAN belum termuat. Muat ulang kartu ini.</p>
        ) : (dev.lan_ports ?? []).map((p) => (
          <div key={p.index} className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-subtle py-1.5 last:border-0">
            <span className="font-mono-num text-sm font-medium">{dash(p.name)}</span>
            <TonePill tone={p.status === "Up" ? "up" : "idle"}>{p.status ?? "—"}</TonePill>
            <span className="font-mono-num text-xs text-muted">
              {fmtSpeed(p.speed)} · {fmtDuplex(p.duplex)} · L3 {yesNo(p.l3_enable)} · Flow {yesNo(p.flow_control)}
            </span>
            <span className="ml-auto">
              <Button size="sm" variant="quiet" disabled={!managed} title={editTitle}
                      onClick={() => setPortEdit(p)}>
                <Pencil size={14} aria-hidden /> Ubah
              </Button>
            </span>
          </div>
        ))}
      </AccordionCard>

      <AccordionCard icon={<ChartLine size={16} aria-hidden />} title="LAN Counters"
        summary="Trafik per port LAN"
        onRefresh={() => onRefresh([`${IGD}.LANDevice.1.LANEthernetInterfaceConfig`])} refreshBusy={busy}>
        {(dev.lan_ports ?? []).map((p) => (
          <Row key={p.index} label={dash(p.name)}>
            <span className="font-mono-num text-xs">
              ↓ {formatBytes(p.counters.bytes_received)} · ↑ {formatBytes(p.counters.bytes_sent)}
              {" "}· paket ↓ {dash(p.counters.packets_received)} ↑ {dash(p.counters.packets_sent)}
              {" "}· galat ↓ {dash(p.counters.errors_received)} ↑ {dash(p.counters.errors_sent)}
            </span>
          </Row>
        ))}
        {(dev.lan_ports ?? []).length === 0 && <p className="py-1 text-sm text-muted">Belum ada data counter.</p>}
      </AccordionCard>

      {dev.wlan.map((w) => (
        <AccordionCard key={w.index} icon={<Broadcast size={16} aria-hidden />}
          title={`Wireless LAN ${w.index}${w.rf_band ? ` · ${w.rf_band}` : ""}`}
          summary={`${w.ssid ?? "—"} · ${w.enable ? "Aktif" : "Nonaktif"}`}
          onRefresh={() => onRefresh([`${IGD}.LANDevice.1.WLANConfiguration.${w.index}`])} refreshBusy={busy}
          onEdit={() => onEditWlan(w)} editDisabled={!managed} editTitle={editTitle}>
          <Row label="SSID"><span className="font-medium">{dash(w.ssid)}</span></Row>
          <Row label="Status"><TonePill tone={w.status === "Up" ? "up" : "idle"}>{w.status ?? "—"}</TonePill></Row>
          <Row label="Aktif">{yesNo(w.enable)}</Row>
          <Row label="Radio">{yesNo(w.radio_enabled)}</Row>
          <Row label="BSSID"><span className="font-mono-num">{dash(w.bssid)}</span></Row>
          <Row label="Standar">{dash(w.standard)}</Row>
          <Row label="Mode keamanan">{dash(w.beacon_type)}</Row>
          <Row label="Enkripsi">{dash(w.wpa_encryption)}</Row>
          <Row label="Lebar kanal">{dash(w.channel_width)}</Row>
          <Row label="Kanal">{w.auto_channel ? `otomatis (${dash(w.channel)})` : dash(w.channel)}</Row>
          <Row label="Negara">{dash(w.regulatory_domain)}</Row>
          <Row label="Daya pancar">{w.tx_power != null ? `${String(w.tx_power)} %` : "—"}</Row>
          <Row label="SSID disiarkan">{yesNo(w.ssid_broadcast)}</Row>
          <Row label="Perangkat terhubung">{dash(w.total_associations)}{w.max_devices != null ? ` dari maks ${String(w.max_devices)}` : ""}</Row>
          {(w.associated ?? []).map((a, i) => (
            <Row key={i} label={`Perangkat ${i + 1}`}>
              <span className="font-mono-num text-xs">{dash(a.mac)} · {dash(a.ip)}{a.signal != null ? ` · sinyal ${String(a.signal)}` : ""}</span>
            </Row>
          ))}
        </AccordionCard>
      ))}

      <AccordionCard icon={<ChartLine size={16} aria-hidden />} title="WLAN Counters"
        summary="Trafik per SSID"
        onRefresh={() => onRefresh([`${IGD}.LANDevice.1.WLANConfiguration`])} refreshBusy={busy}>
        {dev.wlan.map((w) => (
          <Row key={w.index} label={w.ssid ?? `WiFi ${w.index}`}>
            <span className="font-mono-num text-xs">
              ↓ {formatBytes(w.counters?.bytes_received)} · ↑ {formatBytes(w.counters?.bytes_sent)}
              {" "}· gagal PSK {dash(w.counters?.psk_failures)}
            </span>
          </Row>
        ))}
      </AccordionCard>

      <AccordionCard icon={<MagnifyingGlass size={16} aria-hidden />} title="Survei WiFi sekitar"
        summary={`${(dev.site_survey ?? []).length} jaringan terlihat`}
        onRefresh={() => onRefresh([`${IGD}.LANDevice.1.WiFi`])} refreshBusy={busy}>
        {(dev.site_survey ?? []).length === 0 ? (
          <p className="py-1 text-sm text-muted">Tidak ada hasil survei terbaca dari perangkat.</p>
        ) : (dev.site_survey ?? []).map((s, i) => (
          <Row key={i} label={dash(s.ssid)}>
            <span className="font-mono-num text-xs">kanal {dash(s.channel)} · sinyal {dash(s.signal)} · {dash(s.security)}</span>
          </Row>
        ))}
      </AccordionCard>

      <AccordionCard icon={<Users size={16} aria-hidden />} title="Hosts"
        summary={`${(dev.hosts ?? []).length} perangkat di LAN`}
        onRefresh={() => onRefresh([`${IGD}.LANDevice.1.Hosts`])} refreshBusy={busy}>
        {(dev.hosts ?? []).length === 0 ? (
          <p className="py-1 text-sm text-muted">Belum ada host terbaca.</p>
        ) : (dev.hosts ?? []).map((h, i) => (
          <Row key={i} label={h.hostname || dash(h.ip)}>
            <span className="font-mono-num text-xs">{dash(h.mac)} · {dash(h.ip)} · {dash(h.interface_type)}</span>
          </Row>
        ))}
      </AccordionCard>

      <AccordionCard icon={<ShieldCheck size={16} aria-hidden />} title="Security"
        summary={`SSH ${yesNo(dev.security?.ssh_enable)} · Telnet ${yesNo(dev.security?.telnet_access)}`}
        onRefresh={() => onRefresh([`${IGD}.UserInterface`])} refreshBusy={busy}
        onEdit={() => setDrawer("security")} editDisabled={!managed} editTitle={editTitle}>
        <Row label="SSH">{yesNo(dev.security?.ssh_enable)}</Row>
        <Row label="Telnet">{yesNo(dev.security?.telnet_access)}</Row>
        <Row label="Port Telnet">{dash(dev.security?.telnet_port)}</Row>
        <Row label="Telnet WAN aman">{yesNo(dev.security?.telnet_wan_security)}</Row>
        <Row label="Pengguna CLI"><span className="font-mono-num">{dash(dev.security?.cli_username)}</span></Row>
        {(dev.security?.web_users ?? []).map((u) => (
          <Row key={u.index} label={u.index === 1 ? "Akun web pengguna" : "Akun web admin"}>
            {yesNo(u.enable)} · <span className="font-mono-num">{dash(u.username)}</span>
          </Row>
        ))}
        <Row label="Filter MAC WiFi">{yesNo(dev.security?.mac_filter)}</Row>
      </AccordionCard>

      <AccordionCard icon={<PhoneCall size={16} aria-hidden />} title="Voice Lines"
        summary={`${(dev.voice ?? []).length} saluran`}
        onRefresh={() => onRefresh([`${IGD}.Services.VoiceService.1`])} refreshBusy={busy}>
        {(dev.voice ?? []).length === 0 ? (
          <p className="py-1 text-sm text-muted">Tidak ada layanan suara terbaca.</p>
        ) : (dev.voice ?? []).map((v) => (
          <div key={v.path} className="border-b border-subtle py-1.5 last:border-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-medium">Saluran {v.line_index}</span>
              <TonePill tone={v.status === "Up" ? "up" : "idle"}>{v.status ?? "—"}</TonePill>
              <span className="ml-auto">
                <Button size="sm" variant="quiet" disabled={!managed} title={editTitle}
                        onClick={() => setVoiceEdit(v)}>
                  <Pencil size={14} aria-hidden /> Ubah
                </Button>
              </span>
            </div>
            <Row label="Nomor direktori"><span className="font-mono-num">{dash(v.directory_number)}</span></Row>
            <Row label="Pengguna SIP"><span className="font-mono-num">{dash(v.sip_username)}</span></Row>
            <Row label="Server SIP"><span className="font-mono-num">{dash(v.sip_server)}{v.sip_port != null ? `:${String(v.sip_port)}` : ""}</span></Row>
          </div>
        ))}
      </AccordionCard>

      <AccordionCard icon={<Info size={16} aria-hidden />} title="Device Log"
        summary="Catatan perangkat"
        onRefresh={() => onRefresh([`${IGD}.DeviceInfo`])} refreshBusy={busy}>
        {g?.device_log ? (
          <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-sunken p-3 font-mono-num text-xs">{g.device_log}</pre>
        ) : (
          <p className="py-1 text-sm text-muted">Log perangkat kosong atau belum termuat.</p>
        )}
      </AccordionCard>

      {drawer === "general" && (
        <GeneralDrawer dev={dev} onClose={() => setDrawer(null)}
          onSubmit={(fields) => { onEdit("general", { fields }); setDrawer(null); }} />
      )}
      {drawer === "lan_dhcp" && (
        <LanDhcpDrawer dev={dev} onClose={() => setDrawer(null)}
          onSubmit={(fields) => { onEdit("lan_dhcp", { fields }); setDrawer(null); }} />
      )}
      {drawer === "security" && (
        <SecurityDrawer dev={dev} onClose={() => setDrawer(null)}
          onSubmit={(fields) => { onEdit("security", { fields }); setDrawer(null); }} />
      )}
      {portEdit && (
        <LanPortDrawer port={portEdit} onClose={() => setPortEdit(null)}
          onSubmit={(fields) => { onEdit("lan_port", { fields, index: portEdit.index }); setPortEdit(null); }} />
      )}
      {voiceEdit && (
        <VoiceDrawer voice={voiceEdit} onClose={() => setVoiceEdit(null)}
          onSubmit={(fields) => { onEdit("voice", { fields, base_path: voiceEdit.path }); setVoiceEdit(null); }} />
      )}
      {pfWan !== null && (
        <PortForwardDrawer wanBases={wanBases} initialWan={pfWan} onClose={() => setPfWan(null)}
          onSubmit={(wanPath, fields) => { onEdit("port_forward", { fields, base_path: wanPath }); setPfWan(null); }} />
      )}
    </div>
  );
}

function BoolField({ label, value, onChange }: { label: string; value: string; onChange: (v: string) => void }) {
  return (
    <Field label={label}>
      <select className={input} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="true">Aktif</option>
        <option value="false">Nonaktif</option>
      </select>
    </Field>
  );
}
const boolStr = (v: boolean | null | undefined) => (v ? "true" : "false");

function GeneralDrawer({ dev, onClose, onSubmit }: {
  dev: DevSummary; onClose: () => void; onSubmit: (f: Record<string, unknown>) => void;
}) {
  const [code, setCode] = useState(dev.general?.provisioning_code ?? "");
  const [led, setLed] = useState(boolStr(dev.general?.led_switch));
  return (
    <Drawer title="Ubah Umum via TR-069" onClose={onClose}
      onSubmit={() => {
        const fields: Record<string, unknown> = { led_switch: led === "true" };
        if (code.trim()) fields.provisioning_code = code.trim();
        onSubmit(fields);
      }}>
      <Field label="Kode provisioning">
        <input className={input} autoComplete="off" value={code} onChange={(e) => setCode(e.target.value)} />
      </Field>
      <BoolField label="Lampu LED" value={led} onChange={setLed} />
    </Drawer>
  );
}

function LanDhcpDrawer({ dev, onClose, onSubmit }: {
  dev: DevSummary; onClose: () => void; onSubmit: (f: Record<string, unknown>) => void;
}) {
  const [enable, setEnable] = useState(boolStr(dev.lan.dhcp_enable));
  const [ip, setIp] = useState(dev.lan.ip ?? "");
  const [subnet, setSubnet] = useState(dev.lan.subnet ?? "");
  const [start, setStart] = useState(dev.lan.dhcp_start ?? "");
  const [end, setEnd] = useState(dev.lan.dhcp_end ?? "");
  const [lease, setLease] = useState(dev.lan.lease_time != null ? String(dev.lan.lease_time) : "");
  const [dns, setDns] = useState(dev.lan.dns_servers ?? "");
  return (
    <Drawer title="Ubah LAN DHCP Server via TR-069" onClose={onClose}
      onSubmit={() => {
        const fields: Record<string, unknown> = { dhcp_enable: enable === "true" };
        if (ip.trim()) fields.lan_ip = ip.trim();
        if (subnet.trim()) fields.lan_subnet = subnet.trim();
        if (start.trim()) fields.dhcp_start = start.trim();
        if (end.trim()) fields.dhcp_end = end.trim();
        if (lease.trim()) fields.lease_time = Number(lease);
        if (dns.trim()) fields.dns_servers = dns.trim();
        onSubmit(fields);
      }}>
      <BoolField label="Server DHCP" value={enable} onChange={setEnable} />
      <Field label="IP LAN"><input className={input} autoComplete="off" value={ip} onChange={(e) => setIp(e.target.value)} /></Field>
      <Field label="Subnet"><input className={input} autoComplete="off" value={subnet} onChange={(e) => setSubnet(e.target.value)} /></Field>
      <Field label="Awal rentang DHCP"><input className={input} autoComplete="off" value={start} onChange={(e) => setStart(e.target.value)} /></Field>
      <Field label="Akhir rentang DHCP"><input className={input} autoComplete="off" value={end} onChange={(e) => setEnd(e.target.value)} /></Field>
      <Field label="Masa sewa (detik)"><input className={input} inputMode="numeric" value={lease} onChange={(e) => setLease(e.target.value)} /></Field>
      <Field label="DNS"><input className={input} autoComplete="off" value={dns} onChange={(e) => setDns(e.target.value)} /></Field>
    </Drawer>
  );
}

function SecurityDrawer({ dev, onClose, onSubmit }: {
  dev: DevSummary; onClose: () => void; onSubmit: (f: Record<string, unknown>) => void;
}) {
  const s = dev.security;
  const [ssh, setSsh] = useState(boolStr(s?.ssh_enable));
  const [telnet, setTelnet] = useState(boolStr(s?.telnet_access));
  const [telnetWan, setTelnetWan] = useState(boolStr(s?.telnet_wan_security));
  const [cliUser, setCliUser] = useState(s?.cli_username ?? "");
  const [cliPass, setCliPass] = useState("");
  const [webUserName, setWebUserName] = useState(s?.web_users?.[0]?.username ?? "");
  const [webUserPass, setWebUserPass] = useState("");
  const [webAdminName, setWebAdminName] = useState(s?.web_users?.[1]?.username ?? "");
  const [webAdminPass, setWebAdminPass] = useState("");
  return (
    <Drawer title="Ubah Security via TR-069" onClose={onClose}
      onSubmit={() => {
        const fields: Record<string, unknown> = {
          ssh_enable: ssh === "true", telnet_access: telnet === "true",
          telnet_wan_security: telnetWan === "true",
        };
        if (cliUser.trim()) fields.cli_username = cliUser.trim();
        if (cliPass) fields.cli_password = cliPass;
        if (webUserName.trim()) fields.web_user_name = webUserName.trim();
        if (webUserPass) fields.web_user_password = webUserPass;
        if (webAdminName.trim()) fields.web_admin_name = webAdminName.trim();
        if (webAdminPass) fields.web_admin_password = webAdminPass;
        onSubmit(fields);
      }}>
      <BoolField label="SSH" value={ssh} onChange={setSsh} />
      <BoolField label="Telnet" value={telnet} onChange={setTelnet} />
      <BoolField label="Telnet WAN aman" value={telnetWan} onChange={setTelnetWan} />
      <Field label="Pengguna CLI"><input className={input} autoComplete="off" value={cliUser} onChange={(e) => setCliUser(e.target.value)} /></Field>
      <Field label="Kata sandi CLI (kosongkan bila tetap)"><PasswordInput label="Kata sandi CLI" value={cliPass} onChange={setCliPass} /></Field>
      <Field label="Pengguna web"><input className={input} autoComplete="off" value={webUserName} onChange={(e) => setWebUserName(e.target.value)} /></Field>
      <Field label="Kata sandi web pengguna (kosongkan bila tetap)"><PasswordInput label="Kata sandi web pengguna" value={webUserPass} onChange={setWebUserPass} /></Field>
      <Field label="Admin web"><input className={input} autoComplete="off" value={webAdminName} onChange={(e) => setWebAdminName(e.target.value)} /></Field>
      <Field label="Kata sandi admin web (kosongkan bila tetap)"><PasswordInput label="Kata sandi admin web" value={webAdminPass} onChange={setWebAdminPass} /></Field>
    </Drawer>
  );
}

function LanPortDrawer({ port, onClose, onSubmit }: {
  port: NonNullable<DevSummary["lan_ports"]>[number]; onClose: () => void;
  onSubmit: (f: Record<string, unknown>) => void;
}) {
  const [enable, setEnable] = useState(boolStr(port.enable));
  const [rate, setRate] = useState(String(port.max_bit_rate ?? "Auto"));
  const [duplex, setDuplex] = useState(String(port.duplex_mode ?? "Auto"));
  const [l3, setL3] = useState(boolStr(port.l3_enable));
  const [flow, setFlow] = useState(boolStr(port.flow_control));
  return (
    <Drawer title={`Ubah port ${port.name ?? port.index} via TR-069`} onClose={onClose}
      onSubmit={() => onSubmit({
        enable: enable === "true", max_bit_rate: rate, duplex_mode: duplex,
        l3_enable: l3 === "true", flow_control: flow === "true",
      })}>
      <BoolField label="Port aktif" value={enable} onChange={setEnable} />
      <Field label="Mode kecepatan">
        <select className={input} value={rate} onChange={(e) => setRate(e.target.value)}>
          {["Auto", "10", "100", "1000"].map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      </Field>
      <Field label="Mode duplex">
        <select className={input} value={duplex} onChange={(e) => setDuplex(e.target.value)}>
          {["Auto", "Full", "Half"].map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      </Field>
      <BoolField label="L3 aktif" value={l3} onChange={setL3} />
      <BoolField label="Flow control" value={flow} onChange={setFlow} />
    </Drawer>
  );
}

function VoiceDrawer({ voice, onClose, onSubmit }: {
  voice: NonNullable<DevSummary["voice"]>[number]; onClose: () => void;
  onSubmit: (f: Record<string, unknown>) => void;
}) {
  const [enable, setEnable] = useState(boolStr(voice.enable));
  const [number, setNumber] = useState(voice.directory_number ?? "");
  const [user, setUser] = useState(voice.sip_username ?? "");
  const [pass, setPass] = useState("");
  return (
    <Drawer title={`Ubah saluran suara ${voice.line_index} via TR-069`} onClose={onClose}
      onSubmit={() => {
        const fields: Record<string, unknown> = { enable: enable === "true" };
        if (number.trim()) fields.directory_number = number.trim();
        if (user.trim()) fields.sip_username = user.trim();
        if (pass) fields.sip_password = pass;
        onSubmit(fields);
      }}>
      <BoolField label="Saluran aktif" value={enable} onChange={setEnable} />
      <Field label="Nomor direktori"><input className={input} autoComplete="off" value={number} onChange={(e) => setNumber(e.target.value)} /></Field>
      <Field label="Pengguna SIP"><input className={input} autoComplete="off" value={user} onChange={(e) => setUser(e.target.value)} /></Field>
      <Field label="Kata sandi SIP (kosongkan bila tetap)"><PasswordInput label="Kata sandi SIP" value={pass} onChange={setPass} /></Field>
    </Drawer>
  );
}

function PortForwardDrawer({ wanBases, initialWan, onClose, onSubmit }: {
  wanBases: { path: string; label: string }[]; initialWan: string;
  onClose: () => void; onSubmit: (wanPath: string, f: Record<string, unknown>) => void;
}) {
  const [wan, setWan] = useState(initialWan || wanBases[0]?.path || "");
  const [desc, setDesc] = useState("");
  const [ext, setExt] = useState("");
  const [intPort, setIntPort] = useState("");
  const [client, setClient] = useState("");
  const [proto, setProto] = useState("TCP");
  return (
    <Drawer title="Tambah port forward via TR-069" onClose={onClose}
      onSubmit={() => onSubmit(wan, {
        action: "add", enabled: true, description: desc.trim(),
        external_port: Number(ext), internal_port: Number(intPort),
        internal_client: client.trim(), protocol: proto,
      })}>
      <Field label="Koneksi WAN">
        <select className={input} value={wan} onChange={(e) => setWan(e.target.value)}>
          {wanBases.map((w) => <option key={w.path} value={w.path}>{w.label}</option>)}
        </select>
      </Field>
      <Field label="Keterangan"><input className={input} autoComplete="off" value={desc} onChange={(e) => setDesc(e.target.value)} /></Field>
      <Field label="Port eksternal"><input className={input} inputMode="numeric" value={ext} onChange={(e) => setExt(e.target.value)} /></Field>
      <Field label="IP internal"><input className={input} autoComplete="off" placeholder="192.168.100.5" value={client} onChange={(e) => setClient(e.target.value)} /></Field>
      <Field label="Port internal"><input className={input} inputMode="numeric" value={intPort} onChange={(e) => setIntPort(e.target.value)} /></Field>
      <Field label="Protokol">
        <select className={input} value={proto} onChange={(e) => setProto(e.target.value)}>
          {["TCP", "UDP", "TCP/UDP"].map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      </Field>
    </Drawer>
  );
}

function PppDrawer({ edit, onClose, onSubmit }: {
  edit: PppEdit; onClose: () => void; onSubmit: (fields: Record<string, unknown>) => void;
}) {
  const [username, setUsername] = useState(edit.username ?? "");
  const [password, setPassword] = useState("");
  const [vlan, setVlan] = useState(edit.vlan != null ? String(edit.vlan) : "");
  const [nat, setNat] = useState(edit.nat ? "true" : "false");
  return (
    <Drawer
      title="Ubah WAN PPPoE via TR-069"
      onClose={onClose}
      onSubmit={() => {
        const fields: Record<string, unknown> = {};
        if (username.trim()) fields.username = username.trim();
        if (password) fields.password = password;
        if (vlan.trim()) fields.vlan = Number(vlan);
        fields.nat = nat === "true";
        onSubmit(fields);
      }}
    >
      <Field label="Nama pengguna PPPoE">
        <input className={input} autoComplete="off" value={username} onChange={(e) => setUsername(e.target.value)} />
      </Field>
      <Field label="Kata sandi PPPoE (kosongkan bila tetap)">
        <PasswordInput label="Kata sandi PPPoE" value={password} onChange={setPassword} />
      </Field>
      <Field label="VLAN">
        <input className={input} inputMode="numeric" value={vlan} onChange={(e) => setVlan(e.target.value)} />
      </Field>
      <Field label="NAT">
        <select className={input} value={nat} onChange={(e) => setNat(e.target.value)}>
          <option value="true">Aktif</option>
          <option value="false">Nonaktif</option>
        </select>
      </Field>
    </Drawer>
  );
}

function WlanDrawer({ edit, onClose, onSubmit }: {
  edit: WlanEdit; onClose: () => void; onSubmit: (fields: Record<string, unknown>) => void;
}) {
  const [ssid, setSsid] = useState(edit.ssid ?? "");
  const [password, setPassword] = useState("");
  const [autoChannel, setAutoChannel] = useState(edit.auto_channel ? "true" : "false");
  const [channel, setChannel] = useState(edit.channel != null ? String(edit.channel) : "");
  const [broadcast, setBroadcast] = useState(edit.ssid_broadcast === false ? "false" : "true");
  const [enable, setEnable] = useState(edit.enable ? "true" : "false");
  const [radio, setRadio] = useState(edit.radio_enabled === false ? "false" : "true");
  const [beacon, setBeacon] = useState(edit.beacon_type ?? "WPAand11i");
  const [txPower, setTxPower] = useState(edit.tx_power != null ? String(edit.tx_power) : "100");
  const [maxDevices, setMaxDevices] = useState(edit.max_devices != null ? String(edit.max_devices) : "");
  const [country, setCountry] = useState(edit.regulatory_domain ?? "ID");
  const txOptions = (edit.tx_power_supported ?? "20,40,60,80,100").split(",").map((s) => s.trim()).filter(Boolean);
  return (
    <Drawer
      title={`Ubah WiFi ${edit.index} via TR-069`}
      onClose={onClose}
      onSubmit={() => {
        const fields: Record<string, unknown> = {};
        if (ssid.trim()) fields.ssid = ssid.trim();
        if (password) fields.password = password;
        fields.auto_channel = autoChannel === "true";
        if (autoChannel !== "true" && channel.trim()) fields.channel = Number(channel);
        fields.ssid_broadcast = broadcast === "true";
        fields.enable = enable === "true";
        fields.radio_enabled = radio === "true";
        fields.beacon_type = beacon;
        if (txPower.trim()) fields.tx_power = Number(txPower);
        if (maxDevices.trim()) fields.max_devices = Number(maxDevices);
        if (country.trim()) fields.regulatory_domain = country.trim();
        onSubmit(fields);
      }}
    >
      <Field label="SSID">
        <input className={input} autoComplete="off" value={ssid} onChange={(e) => setSsid(e.target.value)} />
      </Field>
      <Field label="Kata sandi WiFi (kosongkan bila tetap)">
        <PasswordInput label="Kata sandi WiFi" value={password} onChange={setPassword} />
      </Field>
      <Field label="Kanal otomatis">
        <select className={input} value={autoChannel} onChange={(e) => setAutoChannel(e.target.value)}>
          <option value="true">Ya</option>
          <option value="false">Tidak</option>
        </select>
      </Field>
      {autoChannel !== "true" && (
        <Field label="Kanal">
          <input className={input} inputMode="numeric" value={channel} onChange={(e) => setChannel(e.target.value)} />
        </Field>
      )}
      <Field label="SSID disiarkan">
        <select className={input} value={broadcast} onChange={(e) => setBroadcast(e.target.value)}>
          <option value="true">Ya</option>
          <option value="false">Tidak</option>
        </select>
      </Field>
      <Field label="WiFi aktif">
        <select className={input} value={enable} onChange={(e) => setEnable(e.target.value)}>
          <option value="true">Ya</option>
          <option value="false">Tidak</option>
        </select>
      </Field>
      <Field label="Radio aktif">
        <select className={input} value={radio} onChange={(e) => setRadio(e.target.value)}>
          <option value="true">Ya</option>
          <option value="false">Tidak</option>
        </select>
      </Field>
      <Field label="Mode keamanan">
        <select className={input} value={beacon} onChange={(e) => setBeacon(e.target.value)}>
          <option value="WPAand11i">WPA2/WPA (WPAand11i)</option>
          <option value="11i">WPA2 (11i)</option>
          <option value="WPA">WPA</option>
          <option value="None">Terbuka (None)</option>
        </select>
      </Field>
      <Field label="Daya pancar (%)">
        <select className={input} value={txPower} onChange={(e) => setTxPower(e.target.value)}>
          {txOptions.map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      </Field>
      <Field label="Maks perangkat">
        <input className={input} inputMode="numeric" value={maxDevices} onChange={(e) => setMaxDevices(e.target.value)} />
      </Field>
      <Field label="Negara (kode)">
        <input className={input} autoComplete="off" value={country} onChange={(e) => setCountry(e.target.value)} />
      </Field>
    </Drawer>
  );
}

/** Popup pemilih profil TR-069 (dibuka dari baris Profil TR-069),
 *  mengikuti bentuk popup ACS lama: Profil (Nonaktif atau profil ACS),
 *  VLAN Manajemen atau Ikut Internet (PPPoE), kotak info ACS URL dan
 *  Username profil terpilih, lalu Simpan mendorong konfigurasi ke ONU
 *  lewat CLI OLT sebagai job. */
export function Tr069ProfileModal({ d, onClose, onDone }: {
  d: OnuDetail; onClose: () => void; onDone: (jobId: number) => void;
}) {
  const toast = useToast();
  const [selected, setSelected] = useState<string | null>(null);
  const [vlanMode, setVlanMode] = useState<"management" | "internet" | null>(null);
  const tr069 = useQuery({
    queryKey: ["onu-tr069", d.id],
    queryFn: () => api<OnuTr069>(`/api/onus/${d.id}/tr069`),
  });
  const profiles = useQuery({
    queryKey: ["tr069-profiles"],
    queryFn: () => api<Tr069Profile[]>("/api/settings/tr069/profiles"),
  });
  const act = useMutation({
    mutationFn: (body: { profile_id: number | null; vlan_mode?: string }) =>
      api<{ job_id: number }>(`/api/onus/${d.id}/tr069/actions/push-profile`, {
        method: "POST", json: body,
      }),
    // Job berjalan di latar belakang (keputusan pemilik 2026-12-04):
    // popup langsung tertutup sesudah job dibuat, panel TR-069
    // menonton hasilnya, dan toast memberi tahu bila pengguna pergi.
    onSuccess: (r) => {
      toast.info(`Job profil TR-069 #${r.job_id} berjalan di latar belakang`);
      onDone(r.job_id);
      onClose();
    },
  });

  const t = tr069.data;
  const managed = t?.config_method === "tr069";
  const activeProfiles = (profiles.data ?? []).filter((p) => p.is_active);
  const currentValue = managed && t?.profile ? String(t.profile.id) : "disable";
  const value = selected ?? currentValue;
  const chosen = activeProfiles.find((p) => String(p.id) === value) ?? null;
  const mode = vlanMode ?? (chosen?.vlan_mode === "internet" ? "internet" : "management");
  const dirty = value !== currentValue
    || (value !== "disable" && mode !== (t?.profile?.vlan_mode === "internet" ? "internet" : "management"));

  return (
    <ModalShell
      title="Profil TR-069" icon={<Broadcast size={16} aria-hidden />}
      onClose={onClose} action="Simpan"
      busy={act.isPending} error={act.error?.message ?? null} dirty={dirty}
      disabled={!dirty || profiles.isPending || tr069.isPending}
      onSubmit={() => act.mutate(value === "disable"
        ? { profile_id: null }
        : { profile_id: Number(value), vlan_mode: mode })}
    >
      <ModalRow label="Profil">
        {profiles.isPending || tr069.isPending ? (
          <p className="text-sm text-muted" role="status">Memuat…</p>
        ) : (
          <Select value={value} onChange={setSelected} label="Profil" autoFocus>
            <option value="disable">Nonaktif</option>
            {activeProfiles.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </Select>
        )}
      </ModalRow>
      <ModalRow label="VLAN">
        <Radios name="tr069-vlan" value={mode} onChange={setVlanMode}
                options={[
                  { value: "management", label: "Manajemen", disabled: value === "disable" },
                  { value: "internet", label: "Ikut Internet (PPPoE)", disabled: value === "disable" },
                ]} />
      </ModalRow>
      <div className="rounded-sm border border-line bg-sunken px-3 py-2.5">
        <p className="text-sm"><span className="font-semibold text-ink">ACS URL:</span>{" "}
          <span className="font-mono-num text-muted">{chosen?.acs_url ?? "-"}</span></p>
        <p className="text-sm"><span className="font-semibold text-ink">Username:</span>{" "}
          <span className="font-mono-num text-muted">{chosen?.username ?? "-"}</span></p>
      </div>
      <Help>
        Pilih profil, lalu Simpan untuk mendorong konfigurasi TR-069 ke ONU
        lewat CLI OLT. Ubah profil di Settings, TR-069.
      </Help>
      {profiles.error && <p className="mt-2 text-xs text-down">{profiles.error.message}</p>}
      {tr069.error && <p className="mt-2 text-xs text-down">{tr069.error.message}</p>}
    </ModalShell>
  );
}
