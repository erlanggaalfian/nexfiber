/** Panel TR-069 Detail ONU: profil ACS, data device GenieACS, dan aksi
 *  job (pasang/lepas profil via CLI OLT; refresh/reboot/reset/ubah
 *  parameter via NBI). Tanpa optimistic update: hasil job tampil lewat
 *  JobTrace dan data dimuat ulang sesudah job selesai.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Broadcast } from "@phosphor-icons/react";
import { Confirm, Drawer, Field, JobTrace, input } from "../../crud";
import { Help, ModalShell, Radios, Row as ModalRow, Select } from "../modals/ModalShell";
import { fmtAgo } from "../../data";
import { Button } from "../../ui/button";
import { TonePill } from "../../ui/StatusBadge";
import {
  api, type OnuDetail, type OnuTr069, type Tr069Profile,
} from "../../../lib/api";
import { useJob } from "../../../lib/jobs";
import { Section } from "./shared";

type PppEdit = { path: string; username: string | null; vlan: unknown; nat: boolean | null };
type WlanEdit = {
  index: number; ssid: string | null; channel: unknown;
  auto_channel: boolean | null; ssid_broadcast: boolean | null; enable: boolean | null;
};

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 py-1">
      <span className="w-40 shrink-0 text-sm text-muted">{label}</span>
      <span className="min-w-0 text-sm">{children}</span>
    </div>
  );
}

export function OnuTr069Card({ d, embedded }: { d: OnuDetail; embedded?: boolean }) {
  const qc = useQueryClient();
  const [jobId, setJobId] = useState<number | null>(null);
  const [profileId, setProfileId] = useState<string>("");
  const [confirm, setConfirm] = useState<"factory-reset" | "delete-device" | "remove" | null>(null);
  const [pppEdit, setPppEdit] = useState<PppEdit | null>(null);
  const [wlanEdit, setWlanEdit] = useState<WlanEdit | null>(null);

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
              <Row label="Device ACS">
                <span className="font-mono-num">{dev.device_id}</span>
              </Row>
              <Row label="Model">
                {[dev.manufacturer, dev.model ?? dev.product_class].filter(Boolean).join(" ") || "—"}
                {dev.software_version && <span className="ml-2 text-muted">SW {dev.software_version}</span>}
              </Row>
              <Row label="Inform terakhir">{fmtAgo(dev.last_inform)}</Row>
              {dev.optical_power != null && (
                <Row label="Daya optik ACS"><span className="font-mono-num">{String(dev.optical_power)} dBm</span></Row>
              )}
              <Row label="LAN">
                <span className="font-mono-num">{dev.lan.ip ?? "—"}</span>
                {dev.lan.dhcp_enable != null && (
                  <span className="ml-2 text-muted">
                    DHCP {dev.lan.dhcp_enable ? `aktif ${dev.lan.dhcp_start ?? ""}–${dev.lan.dhcp_end ?? ""}` : "nonaktif"}
                  </span>
                )}
              </Row>

              {dev.ppp.map((p) => (
                <div key={p.path} className="mt-2 rounded-sm bg-sunken px-3 py-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">WAN PPPoE{p.name ? ` · ${p.name}` : ""}</span>
                    <TonePill tone={p.connection_status === "Connected" ? "up" : "idle"}>
                      {p.connection_status ?? "Tidak diketahui"}
                    </TonePill>
                    <span className="ml-auto">
                      <Button size="sm" disabled={t?.config_method !== "tr069"}
                              title={t?.config_method !== "tr069" ? "Pasang profil TR-069 dari aplikasi dulu" : undefined}
                              onClick={() => setPppEdit({ path: p.path, username: p.username, vlan: p.vlan, nat: p.nat })}>
                        Ubah
                      </Button>
                    </span>
                  </div>
                  <p className="font-mono-num mt-1 text-sm text-muted">
                    {p.username ?? "—"} · IP {p.external_ip ?? "—"} · VLAN {p.vlan != null ? String(p.vlan) : "—"}
                  </p>
                </div>
              ))}
              {dev.ip.map((p) => (
                <div key={p.path} className="mt-2 rounded-sm bg-sunken px-3 py-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">WAN IP{p.name ? ` · ${p.name}` : ""}</span>
                    <TonePill tone={p.connection_status === "Connected" ? "up" : "idle"}>
                      {p.connection_status ?? "Tidak diketahui"}
                    </TonePill>
                  </div>
                  <p className="font-mono-num mt-1 text-sm text-muted">
                    {p.connection_type ?? "—"} · {p.addressing_type ?? "—"} · IP {p.external_ip ?? "—"} · VLAN {p.vlan != null ? String(p.vlan) : "—"}
                  </p>
                </div>
              ))}
              {dev.wlan.map((w) => (
                <div key={w.index} className="mt-2 rounded-sm bg-sunken px-3 py-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">WiFi {w.index} · {w.ssid ?? "—"}</span>
                    <TonePill tone={w.enable ? "up" : "idle"}>{w.enable ? "Aktif" : "Nonaktif"}</TonePill>
                    <span className="ml-auto">
                      <Button size="sm" disabled={t?.config_method !== "tr069"}
                              title={t?.config_method !== "tr069" ? "Pasang profil TR-069 dari aplikasi dulu" : undefined}
                              onClick={() => setWlanEdit(w)}>Ubah</Button>
                    </span>
                  </div>
                  <p className="font-mono-num mt-1 text-sm text-muted">
                    Kanal {w.auto_channel ? "otomatis" : w.channel != null ? String(w.channel) : "—"}
                    {w.standard ? ` · ${w.standard}` : ""}
                    {w.ssid_broadcast === false ? " · SSID disembunyikan" : ""}
                  </p>
                </div>
              ))}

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
        <input className={input} type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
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
        onSubmit(fields);
      }}
    >
      <Field label="SSID">
        <input className={input} autoComplete="off" value={ssid} onChange={(e) => setSsid(e.target.value)} />
      </Field>
      <Field label="Kata sandi WiFi (kosongkan bila tetap)">
        <input className={input} type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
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
    </Drawer>
  );
}

/** Popup pemilih profil TR-069 (dibuka dari baris Profil TR-069),
 *  mengikuti bentuk popup SmartOLT: Profil (Nonaktif atau profil ACS),
 *  VLAN Manajemen atau Ikut Internet (PPPoE), kotak info ACS URL dan
 *  Username profil terpilih, lalu Simpan mendorong konfigurasi ke ONU
 *  lewat CLI OLT sebagai job. */
export function Tr069ProfileModal({ d, onClose, onDone }: {
  d: OnuDetail; onClose: () => void; onDone: () => void;
}) {
  const qc = useQueryClient();
  const [selected, setSelected] = useState<string | null>(null);
  const [vlanMode, setVlanMode] = useState<"management" | "internet" | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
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
    onSuccess: (r) => setJobId(r.job_id),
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

  const t = tr069.data;
  const managed = t?.config_method === "tr069";
  const activeProfiles = (profiles.data ?? []).filter((p) => p.is_active);
  const currentValue = managed && t?.profile ? String(t.profile.id) : "disable";
  const value = selected ?? currentValue;
  const chosen = activeProfiles.find((p) => String(p.id) === value) ?? null;
  const mode = vlanMode ?? (chosen?.vlan_mode === "internet" ? "internet" : "management");
  const dirty = value !== currentValue
    || (value !== "disable" && mode !== (t?.profile?.vlan_mode === "internet" ? "internet" : "management"));

  if (jobId !== null) {
    return (
      <ModalShell title={`Job profil TR-069 #${jobId}`} icon={<Broadcast size={16} aria-hidden />}
                  onClose={() => { onDone(); onClose(); }} closeLabel="Tutup">
        <JobTrace jobId={jobId} />
      </ModalShell>
    );
  }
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
