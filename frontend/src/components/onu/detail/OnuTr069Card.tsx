/** Panel TR-069 Detail ONU: profil ACS, data device GenieACS, dan aksi
 *  job (pasang/lepas profil via CLI OLT; refresh/reboot/reset/ubah
 *  parameter via NBI). Tanpa optimistic update: hasil job tampil lewat
 *  JobTrace dan data dimuat ulang sesudah job selesai.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Children, cloneElement, isValidElement, useEffect, useId, useRef, useState } from "react";
import {
  ArrowClockwise, Broadcast, CaretDown, ChartLine, Globe, Info,
  MagnifyingGlass, PhoneCall, PlugsConnected, ShareNetwork,
  ShieldCheck, Users,
} from "@phosphor-icons/react";
import { Confirm, JobTrace, input } from "../../crud";
import { Help, ModalShell, PasswordInput, Radios, Row as ModalRow, Select } from "../modals/ModalShell";
import { ErrorState, Skeleton, fmtAgo, fmtDateTime, fmtUptime, formatBytes, ipv4ToNum, ipv4Valid } from "../../data";
import { Button } from "../../ui/button";
import { TonePill } from "../../ui/StatusBadge";
import { useToast } from "../../ui/Toast";
import {
  ApiError, api, type OnuDetail, type OnuTr069, type Tr069Profile,
} from "../../../lib/api";
import { useJob } from "../../../lib/jobs";
import { Section, dash } from "./shared";

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  /* Kolom label dan tipografi mengikuti DRow (140px, semibold 12px)
     supaya baris baca TR-069 segaris vertikal dengan baris Detail
     ONU lain di halaman yang sama; nilai token panjang tanpa spasi
     patah di tepi kartu lewat overflow-wrap anywhere. Di mobile label
     menumpuk di atas nilai seperti DRow dan ERow: kolom label 140px
     sebaris menyisakan nilai sempit yang patah berkali-kali (mis.
     Device ACS) dan ritme baris baca jadi beda dari baris sunting. */
  return (
    <div className="grid gap-y-0.5 py-2 sm:grid-cols-[140px_minmax(0,1fr)] sm:items-baseline sm:gap-x-[18px]">
      <span className="text-xs font-semibold leading-[19px] text-muted">{label}</span>
      <span className="min-w-0 text-sm leading-[19px] [overflow-wrap:anywhere]">{children}</span>
    </div>
  );
}

/** Nilai mono bersegmen (MAC, IP, sinyal): segmen utuh pola meta kartu
 *  mobile, pemisah menempel pada segmen berikutnya. Gabungan teks polos
 *  " · " menyisakan pemisah menggantung di ujung baris saat membungkus
 *  di mobile (tangkapan putaran 65, baris Perangkat terhubung). */
function Segs({ parts }: { parts: string[] }) {
  return (
    <span className="flex flex-wrap gap-x-1.5 font-mono-num">
      {parts.map((p, i) => (
        <span key={i} className="whitespace-nowrap">{i > 0 ? "· " : ""}{p}</span>
      ))}
    </span>
  );
}

const yesNo = (v: boolean | null | undefined) => (v == null ? "—" : v ? "Ya" : "Tidak");
/* Ukuran byte memakai formatBytes bersama di components/data. */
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

/** Label indeks antarmuka WAN "2.1" diturunkan dari path perangkat
 *  (WANConnectionDevice.2.WANIPConnection.1), bukan dari field index
 *  ringkasan: pohon ACS yang belum lengkap bisa memberi index kosong
 *  atau bukan angka, dan judul tidak boleh menampilkan undefined/NaN.
 *  Path tidak terbaca jatuh ke index numerik bila sah, selain itu
 *  judul tanpa nomor. */
const wanIndexLabel = (path: string | null | undefined, index: unknown): string | null => {
  const m = String(path ?? "").match(/WANConnectionDevice\.(\d+)\.WAN(?:PPP|IP)Connection\.(\d+)/);
  if (m) return `${m[1]}.${m[2]}`;
  const n = typeof index === "number" ? index : Number(index);
  return Number.isFinite(n) ? `${n}.1` : null;
};

/** Kartu akordeon panel TR-069: kepala bisa diklik untuk buka tutup,
 *  isi tampil dengan animasi tinggi halus. Ikon + judul + ringkasan
 *  satu baris di kepala; tombol muat ulang subtree dan Ubah di kanan. */
function AccordionCard({ icon, title, summary, defaultOpen, onRefresh, refreshBusy, children }: {
  icon: React.ReactNode; title: string; summary?: string;
  defaultOpen?: boolean;
  onRefresh?: () => void; refreshBusy?: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(!!defaultOpen);
  const panelId = useId();
  const headId = useId();
  return (
    <div data-tr069-card className="overflow-hidden rounded-xl border border-line bg-surface">
      <div className="flex items-center gap-2 pr-2">
        <button type="button" id={headId} data-card-title={title} onClick={() => setOpen(!open)} aria-expanded={open} aria-controls={panelId}
                className="flex min-w-0 flex-1 items-center gap-3 px-4 py-3.5 text-left sm:px-5">
          <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-brand-soft text-brand-text">
            {icon}
          </span>
          <span className="min-w-0">
            {/* Mobile: judul dan ringkasan membungkus dua baris, tidak
                terpotong elipsis satu baris: title tidak terjangkau
                sentuhan dan judul seperti "Wireless LAN 5 ..." kehilangan
                nama SSID-nya (tangkapan putaran 65). Desktop tetap
                truncate satu baris ber-title. */}
            <span className="block text-sm font-semibold break-words text-ink max-sm:line-clamp-2 sm:truncate" title={title}>{title}</span>
            {summary && <span className="block text-xs break-words text-muted max-sm:line-clamp-2 sm:truncate" title={summary}>{summary}</span>}
          </span>
          <CaretDown size={16} aria-hidden
                     className={`ml-auto shrink-0 text-muted transition-transform duration-300 ${open ? "rotate-180" : ""}`} />
        </button>
        {onRefresh && (
          <Button size="sm" variant="quiet" busy={refreshBusy} title="Muat ulang dari perangkat"
                  className="min-w-11"
                  onClick={onRefresh} aria-label={`Muat ulang ${title}`}>
            <ArrowClockwise size={14} aria-hidden />
          </Button>
        )}
      </div>
      {/* Panel adalah region bernama kepala kartunya (pola akordeon):
          navigasi region pembaca layar menemukan isi kartu ini
          dengan nama kartunya, bukan wilayah tanpa nama. */}
      {/* Panel tertutup tetap terpasang untuk animasi tinggi, jadi
          inert wajib: tanpa itu isian dan tombol kartu tertutup
          tetap bisa difokus keyboard dan terbaca pembaca layar
          padahal tidak terlihat. */}
      <div id={panelId} role="region" aria-labelledby={headId} className="grid transition-[grid-template-rows] duration-300 ease-out"
           ref={(el) => { if (el) el.inert = !open; }}
           style={{ gridTemplateRows: open ? "1fr" : "0fr" }}>
        <div className="min-h-0 overflow-hidden">
          <div className="border-t border-subtle px-4 py-3.5 sm:px-5">{children}</div>
        </div>
      </div>
    </div>
  );
}

/** Waktu auto-refresh TR-069 terakhir per ONU (di luar komponen):
 *  panel yang dipasang ulang (pindah tab, buka tutup) tidak memicu
 *  job refresh baru selama refresh terakhir belum 5 menit. */
const lastAutoRefreshAt = new Map<number, number>();
const AUTO_REFRESH_MS = 5 * 60_000;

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
  const [confirm, setConfirm] = useState<"factory-reset" | "delete-device" | null>(null);
  const [mappingDelete, setMappingDelete] = useState<string | null>(null);

  const tr069 = useQuery({
    queryKey: ["onu-tr069", d.id],
    queryFn: () => api<OnuTr069>(`/api/onus/${d.id}/tr069`),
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
  // Sibuk mengikuti job yang berjalan, bukan hanya fase pembuatan
  // job: mutasi selesai begitu job_id diterima, jadi tanpa ini
  // tombol hidup lagi selagi job masih berjalan dan operator bisa
  // mengantre job kedua.
  // Status job gagal dibaca tidak boleh membuat seluruh panel
  // sibuk selamanya: JobTrace menampilkan galatnya dan tombol
  // hidup lagi untuk coba ulang (pola diagRunning Detail ONU).
  const busy = act.isPending || (jobId !== null && !job.isError && !jobDone);

  // Panel dibuka memuat ulang semua subtree utama dari perangkat:
  // pohon ACS bersifat malas (parameter baru ada sesudah
  // refreshObject), jadi tanpa ini kartu tampil setengah kosong.
  // Penjaganya berbasis waktu per ONU (lastAutoRefreshAt), bukan
  // per pemasangan panel: pasang ulang dalam 5 menit tidak
  // mengantre job refresh baru. Job selesai memicu muat ulang data
  // panel.
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const autoRefresh = useMutation({
    mutationFn: (paths: string[]) =>
      api<{ job_id: number }>(`/api/onus/${d.id}/tr069/actions/refresh`, {
        method: "POST", json: { paths },
      }),
    onSuccess: (r) => { setRefreshError(null); setJobId(r.job_id); },
    // Job refresh lain masih berjalan (409) bukan galat untuk
    // ditampilkan: data tetap dimuat job yang sedang berjalan itu.
    // Galat lain ditampilkan sebagai catatan di panel.
    onError: (e) => {
      if (e instanceof ApiError && e.status === 409) return;
      setRefreshError(e instanceof Error ? e.message : "Galat tidak dikenal");
    },
  });
  useEffect(() => {
    const dev = tr069.data?.device;
    if (!dev || tr069.data?.config_method !== "tr069") return;
    if (Date.now() - (lastAutoRefreshAt.get(d.id) ?? 0) <= AUTO_REFRESH_MS) return;
    lastAutoRefreshAt.set(d.id, Date.now());
    autoRefresh.mutate([
      "InternetGatewayDevice.DeviceInfo",
      "InternetGatewayDevice.LANDevice.1",
      "InternetGatewayDevice.WANDevice.1",
      "InternetGatewayDevice.UserInterface",
      // Subtree keamanan mengikuti vendor: X_FH_ACL hanya ada di
      // FiberHome, X_HW_Security hanya di Huawei.
      ...(dev.fh_acl != null
        ? ["InternetGatewayDevice.X_FH_ACL"]
        : ["InternetGatewayDevice.X_HW_Security"]),
      "InternetGatewayDevice.Services.VoiceService.1",
    ]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tr069.data]);

  const t = tr069.data;
  const dev = t?.device ?? null;

  const body = (
    <>
      {tr069.isPending ? (
        <Skeleton rows={3} text="Memuat data TR-069…" />
      ) : tr069.isError ? (
        <ErrorState message={`Gagal memuat data TR-069: ${tr069.error.message}`} onRetry={() => tr069.refetch()} retryBusy={tr069.isFetching} />
      ) : (
        <>
          <Row label="Metode konfigurasi">
            <TonePill tone={t?.config_method === "tr069" ? "brand" : "idle"}>
              {t?.config_method === "tr069" ? "TR-069" : "OMCI"}
            </TonePill>
            {t?.profile && <span className="ml-2 text-muted">Profil {t.profile.name}</span>}
          </Row>
          {t?.acs_error && <p className="py-1 text-sm text-down">GenieACS: {t.acs_error}</p>}
          {refreshError && (
            <p className="py-1 text-sm text-down" role="alert">
              Muat ulang data TR-069 dari perangkat gagal: {refreshError}
            </p>
          )}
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
              busy={busy}
              onRefresh={(paths) => act.mutate({ kind: "refresh", body: { paths } })}
              onApply={(section, payload) => act.mutate({ kind: "set-params", body: { section, ...payload } })}
              onDeleteMapping={(path) => setMappingDelete(path)}
            />
            {/* Mobile: grid dua kolom selebar panel seperti Aksi
                perangkat, tombol tidak membungkus dengan lebar timpang;
                desktop sebaris membungkus. Sebab tombol mati disebut
                paragraf terlihat di atas panel dan ikut di aria-label
                (pola UserManagement) supaya pembaca layar mendapat
                sebab yang sama, bukan hanya title hover. */}
            <div className="mt-3 grid grid-cols-2 gap-2 sm:flex sm:flex-wrap">
              <Button size="sm" className="w-full sm:w-auto" busy={busy} disabled={t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Pasang profil TR-069 dari aplikasi dulu" : undefined}
                      aria-label={t?.config_method !== "tr069" ? "Refresh interfaces: pasang profil TR-069 dari aplikasi dulu" : undefined}
                      onClick={() => act.mutate({ kind: "refresh", body: {} })}>
                Refresh interfaces
              </Button>
              <Button size="sm" className="w-full sm:w-auto" busy={busy} disabled={t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Pasang profil TR-069 dari aplikasi dulu" : undefined}
                      aria-label={t?.config_method !== "tr069" ? "Reboot via TR-069: pasang profil TR-069 dari aplikasi dulu" : undefined}
                      onClick={() => act.mutate({ kind: "reboot", body: {} })}>
                Reboot via TR-069
              </Button>
              <Button size="sm" className="w-full sm:w-auto" variant="danger" disabled={busy || t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Pasang profil TR-069 dari aplikasi dulu" : undefined}
                      aria-label={t?.config_method !== "tr069" ? "Reset pabrik: pasang profil TR-069 dari aplikasi dulu" : undefined}
                      onClick={() => setConfirm("factory-reset")}>
                Reset pabrik
              </Button>
              <Button size="sm" className="w-full sm:w-auto" variant="danger" disabled={busy || t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Pasang profil TR-069 dari aplikasi dulu" : undefined}
                      aria-label={t?.config_method !== "tr069" ? "Hapus dari ACS: pasang profil TR-069 dari aplikasi dulu" : undefined}
                      onClick={() => setConfirm("delete-device")}>
                Hapus dari ACS
              </Button>
            </div>
            </>
          )}
          {act.error && <p className="mt-2 text-sm text-down" role="alert">{act.error.message}</p>}
          <JobTrace jobId={jobId} />
        </>
      )}

      {confirm === "factory-reset" && (
        <Confirm
          title="Reset pabrik via TR-069?"
          body="ONU kembali ke setelan pabrik dan konfigurasi pelanggan hilang sampai diprovisikan ulang."
          action="Reset pabrik"
          busy={busy}
          onConfirm={() => { act.mutate({ kind: "factory-reset", body: {} }); setConfirm(null); }}
          onClose={() => setConfirm(null)}
        />
      )}
      {confirm === "delete-device" && (
        <Confirm
          title="Hapus device dari GenieACS?"
          body="Record ACS (termasuk data WiFi/WAN lama) dihapus. ONU mendaftar ulang saat inform berikutnya bila profil TR-069 masih terpasang."
          action="Hapus dari ACS"
          busy={busy}
          onConfirm={() => { act.mutate({ kind: "delete-device", body: {} }); setConfirm(null); }}
          onClose={() => setConfirm(null)}
        />
      )}
      {mappingDelete && (
        <Confirm
          title="Hapus port forward ini?"
          body="Aturan port forward dihapus dari ONU lewat TR-069."
          action="Hapus port forward"
          busy={busy}
          onConfirm={() => {
            act.mutate({ kind: "set-params", body: { section: "port_forward", fields: { action: "delete", path: mappingDelete } } });
            setMappingDelete(null);
            // Baris aturan hilang sesudah job selesai: fokus ke
            // kepala kartu Port Forward yang selalu aktif. Tombol
            // Tambah tidak bisa jadi sasaran: ia mati selama job
            // berjalan dan selama isian tambah belum lengkap,
            // jadi fokus ke sana selalu gagal.
            requestAnimationFrame(() => document.querySelector<HTMLElement>('button[data-card-title="Port Forward"]')?.focus());
          }}
          onClose={() => setMappingDelete(null)}
        />
      )}
    </>
  );

  // Tertanam di kartu Status: panel hanya tampil sesudah tombol TR-069
  // diklik (perintah pemilik 2026-12-04), bukan kartu tersendiri.
  if (embedded) {
    return (
      <div id="tr069" className="mt-3 rounded-xl border border-line bg-sunken/50 p-4">
        <div className="mb-2">
          <span className="text-sm font-semibold text-ink">TR-069</span>
        </div>
        {body}
      </div>
    );
  }
  return (
    <Section label="TR-069" card id="tr069">
      {body}
    </Section>
  );
}

type DevSummary = NonNullable<OnuTr069["device"]>;
type ApplyFn = (section: string, body: Record<string, unknown>) => void;

const IGD = "InternetGatewayDevice";
const PATHS = {
  general: `${IGD}.DeviceInfo`,
  wan: `${IGD}.WANDevice.1`,
  lan: `${IGD}.LANDevice.1`,
  lanPorts: `${IGD}.LANDevice.1.LANEthernetInterfaceConfig`,
  lanDhcp: `${IGD}.LANDevice.1.LANHostConfigManagement`,
  wlan: (i: number) => `${IGD}.LANDevice.1.WLANConfiguration.${i}`,
  security: `${IGD}.UserInterface`,
  voice: `${IGD}.Services.VoiceService.1`,
  log: `${IGD}.DeviceInfo.DeviceLog`,
};

const boolStr = (v: boolean | null | undefined) => (v ? "true" : "false");
const str = (v: unknown) => (v == null ? "" : String(v));

/** Form inline per kartu: nilai awal dari data perangkat, berubah
 *  berarti kotor dan tombol Terapkan/Batal muncul (keputusan pemilik
 *  2026-12-04: tanpa popup ubah, langsung sunting di kartu). */
function useCardForm(initial: Record<string, string>) {
  const signature = JSON.stringify(initial);
  const [values, setValues] = useState(initial);
  const [base, setBase] = useState(initial);
  useEffect(() => {
    const parsed = JSON.parse(signature) as Record<string, string>;
    setValues(parsed);
    setBase(parsed);
  }, [signature]);
  const dirty = Object.keys(base).some((k) => values[k] !== base[k]);
  const changed = () =>
    Object.fromEntries(Object.entries(values).filter(([k, v]) => v !== base[k]));
  return {
    values, dirty, changed,
    set: (k: string, v: string) => setValues((s) => ({ ...s, [k]: v })),
    reset: () => setValues(base),
  };
}

function ApplyBar({ dirty, busy, disabled, onApply, onCancel, label }: {
  dirty: boolean; busy: boolean; disabled: boolean;
  onApply: () => void; onCancel: () => void;
  /* Nama kartu/baris pemilik perubahan: banyak ApplyBar bisa tampil
     bersamaan, jadi Terapkan dan Batal harus menyebut sasarannya. */
  label: string;
}) {
  /* Bilah ini lepas dari DOM begitu perubahan batal atau selesai
     diterapkan, membawa tombol yang sedang terfokus: tanpa
     pemulihan, fokus keyboard jatuh ke body dan operator harus
     menab ulang dari awal halaman. Kepala kartu pemiliknya
     dicatat selagi bilah tampil; fokus dipulihkan ke sana hanya
     bila fokus memang hilang (body), bukan mencuri fokus yang
     sudah berpindah ke kontrol lain selama job berjalan. */
  const rootRef = useRef<HTMLDivElement>(null);
  const headRef = useRef<HTMLElement | null>(null);
  const wasDirty = useRef(false);
  useEffect(() => {
    if (dirty) {
      wasDirty.current = true;
      headRef.current = rootRef.current?.closest("[data-tr069-card]")
        ?.querySelector<HTMLElement>("button[aria-expanded]") ?? null;
    } else if (wasDirty.current) {
      wasDirty.current = false;
      if (document.activeElement === document.body) headRef.current?.focus();
    }
  }, [dirty]);
  if (!dirty) return null;
  return (
    <div ref={rootRef} className="mt-3 flex flex-wrap items-center justify-end gap-2 border-t border-subtle pt-3">
      <span className="mr-auto text-xs font-medium text-warn" role="status">Ada perubahan belum diterapkan</span>
      <Button size="sm" variant="secondary" disabled={busy} aria-label={`Batal perubahan ${label}`} onClick={onCancel}>Batal</Button>
      <Button size="sm" variant="primary" busy={busy} disabled={disabled} aria-label={`Terapkan perubahan ${label}`} onClick={onApply}>
        Terapkan
      </Button>
    </div>
  );
}

function ERow({ label, error, children }: { label: string; error?: string; children: React.ReactNode }) {
  /* Mobile: label di atas isian supaya isian selebar kartu dan tidak
     terpotong; desktop label dan isian sebaris seperti baris baca.
     Label terikat ke kontrol lewat htmlFor/id (pola Field/Row):
     klik label memfokuskan isian dan pembaca layar menyebut nama
     isian dari label yang terlihat. Grup radio memakai labelId
     sebagai aria-labelledby. Galat menempel ke isiannya lewat
     aria-invalid + aria-describedby seperti Field settings, bukan
     daftar galat lepas di bawah form. */
  const id = useId();
  const labelId = `${id}-label`;
  const errorId = `${id}-error`;
  const kids = Children.map(children, (c) =>
    isValidElement(c)
      ? cloneElement(c as React.ReactElement<{ id?: string; labelId?: string; ariaInvalid?: boolean; ariaDescribedBy?: string }>, {
          id, labelId,
          ...(error ? { ariaInvalid: true, ariaDescribedBy: errorId } : {}),
        })
      : c);
  return (
    <div className="flex flex-col gap-1.5 py-2 sm:flex-row sm:items-center sm:gap-x-[18px]">
      {/* Label isian memakai gaya label baris baca (Row/DRow: semibold
          12px muted, kolom 140px): dalam satu kartu akordeon baris
          baca dan baris sunting bergantian, dua gaya label yang beda
          membuat kolom label terlihat tidak segaris keluarga. */}
      <label id={labelId} htmlFor={id} className="text-xs font-semibold leading-[19px] text-muted sm:w-[140px] sm:shrink-0">{label}</label>
      <span className="min-w-0 flex-1">
        {kids}
        {error && <span id={errorId} className="mt-1.5 block text-xs text-down" role="alert">{error}</span>}
      </span>
    </div>
  );
}

function EText({ value, onChange, disabled, mono, type, id, placeholder, ariaInvalid, ariaDescribedBy }: {
  value: string; onChange: (v: string) => void; disabled: boolean;
  mono?: boolean; type?: string; id?: string; placeholder?: string;
  ariaInvalid?: boolean; ariaDescribedBy?: string;
}) {
  return (
    <input id={id} className={`${input} max-w-md ${mono ? "font-mono-num" : ""}`} autoComplete="off"
           type={type ?? "text"} value={value} disabled={disabled} placeholder={placeholder}
           aria-invalid={ariaInvalid || undefined} aria-describedby={ariaDescribedBy}
           onChange={(e) => onChange(e.target.value)} />
  );
}

function ESelect({ value, onChange, disabled, options, id, ariaInvalid, ariaDescribedBy }: {
  value: string; onChange: (v: string) => void; disabled: boolean;
  options: { value: string; label: string }[]; id?: string;
  ariaInvalid?: boolean; ariaDescribedBy?: string;
}) {
  return (
    <select id={id} className={`${input} max-w-md`} value={value} disabled={disabled}
            aria-invalid={ariaInvalid || undefined} aria-describedby={ariaDescribedBy}
            onChange={(e) => onChange(e.target.value)}>
      {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  );
}

function EBool({ value, onChange, disabled, onLabel = "Aktif", offLabel = "Nonaktif", id, ariaInvalid, ariaDescribedBy }: {
  value: string; onChange: (v: string) => void; disabled: boolean;
  onLabel?: string; offLabel?: string; id?: string;
  ariaInvalid?: boolean; ariaDescribedBy?: string;
}) {
  return (
    <ESelect id={id} value={value} onChange={onChange} disabled={disabled} ariaInvalid={ariaInvalid} ariaDescribedBy={ariaDescribedBy}
             options={[{ value: "true", label: onLabel }, { value: "false", label: offLabel }]} />
  );
}

function ERadios({ name, value, onChange, disabled, onLabel = "Aktif", offLabel = "Nonaktif", id, labelId, ariaInvalid, ariaDescribedBy }: {
  name: string; value: string; onChange: (v: string) => void; disabled: boolean;
  onLabel?: string; offLabel?: string; id?: string; labelId?: string;
  ariaInvalid?: boolean; ariaDescribedBy?: string;
}) {
  const opt = (v: string, label: string) => (
    <label key={v} className={`inline-flex min-h-11 items-center gap-1.5 rounded-sm px-1.5 text-sm transition-colors duration-150 ease-out motion-reduce:transition-none ${disabled ? "cursor-not-allowed text-muted" : "cursor-pointer text-ink hover:bg-sunken"}`}>
      <input type="radio" name={name} value={v} checked={value === v} disabled={disabled}
             onChange={() => onChange(v)} className="size-4 accent-[var(--brand)]" />
      {label}
    </label>
  );
  return <div id={id} role="radiogroup" aria-labelledby={labelId} aria-invalid={ariaInvalid || undefined} aria-describedby={ariaDescribedBy} className="flex flex-wrap items-center gap-x-5 gap-y-1 py-1.5">{opt("true", onLabel)}{opt("false", offLabel)}</div>;
}

function EPassword({ label, value, onChange, disabled, id }: {
  label: string; value: string; onChange: (v: string) => void; disabled: boolean; id?: string;
}) {
  return (
    <span className="block max-w-md">
      <PasswordInput id={id} label={label} value={value} onChange={onChange} disabled={disabled} />
    </span>
  );
}

function GeneralCard({ dev, managed, busy, onRefresh, onApply }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
}) {
  const g: NonNullable<DevSummary["general"]> = dev.general ?? ({} as NonNullable<DevSummary["general"]>);
  const form = useCardForm({
    provisioning_code: str(g.provisioning_code),
    led_switch: boolStr(g.led_switch),
  });
  const dis = !managed || busy;
  // Ringkasan kepala kartu: model di depan. Nama produsen panjang
  // ("Huawei Technologies Co., Ltd (OUI: 00259E)") memakan seluruh
  // baris ringkasan mobile sehingga modelnya terpotong titik-titik
  // (tangkapan putaran 48). Produsen utuh tetap tampil di isi kartu.
  const summary = [dev.model, dev.manufacturer].filter(Boolean).join(" · ");
  return (
    <AccordionCard icon={<Info size={16} aria-hidden />} title="Umum" defaultOpen
      summary={summary}
      onRefresh={onRefresh} refreshBusy={busy}>
      <Row label="Produsen">{dash(g.manufacturer)}{g.manufacturer_oui ? ` (OUI: ${String(g.manufacturer_oui)})` : ""}</Row>
      <Row label="Model">{dash(dev.model)}</Row>
      <Row label="Versi perangkat lunak"><span className="font-mono-num">{dash(dev.software_version)}</span></Row>
      <Row label="Versi perangkat keras"><span className="font-mono-num">{dash(g.hardware_version)}</span></Row>
      <ERow label="Kode provisioning">
        <EText value={form.values.provisioning_code} disabled={dis}
               onChange={(v) => form.set("provisioning_code", v)} />
      </ERow>
      <Row label="Model data">{dash(g.data_model)}</Row>
      <Row label="Nomor seri GPON"><span className="font-mono-num">{dash(g.gpon_serial)}</span></Row>
      <Row label="Nomor seri TR-069"><span className="font-mono-num">{dash(dev.serial_number)}</span></Row>
      <Row label="Device ACS"><span className="font-mono-num">{dash(dev.device_id)}</span></Row>
      <Row label="Penggunaan CPU">{g.cpu_usage == null ? "—" : `${String(g.cpu_usage)} %`}</Row>
      <Row label="RAM total">{fmtRam(g.ram_total_kb)}</Row>
      <Row label="RAM bebas">{fmtRam(g.ram_free_kb)}</Row>
      <Row label="Uptime">{fmtUptime(g.uptime)}</Row>
      <ERow label="Lampu LED">
        <EBool value={form.values.led_switch} disabled={dis} onLabel="Nyala" offLabel="Mati"
               onChange={(v) => form.set("led_switch", v)} />
      </ERow>
      {/* Waktu persis terlihat seperti tabel perangkat Settings
          TR-069, relatifnya menyusul: relatif saja menghilangkan
          jam inform terakhir ONU yang berhenti inform. */}
      <Row label="Inform terakhir">{dev.last_inform ? <><span className="font-mono-num">{fmtDateTime(dev.last_inform)}</span> <span className="text-muted">({fmtAgo(dev.last_inform)})</span></> : "—"}</Row>
      <Row label="Daya optik ACS">{dev.optical_power == null ? "—" : `${String(dev.optical_power)} dBm`}</Row>
      <ApplyBar label="Umum" dirty={form.dirty} busy={busy} disabled={dis} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          if ("provisioning_code" in c && c.provisioning_code.trim()) fields.provisioning_code = c.provisioning_code.trim();
          if ("led_switch" in c) fields.led_switch = c.led_switch === "true";
          if (Object.keys(fields).length) onApply("general", { fields });
        }} />
    </AccordionCard>
  );
}

function PppCard({ ppp, managed, busy, onRefresh, onApply }: {
  ppp: NonNullable<DevSummary["ppp"]>[number]; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
}) {
  const form = useCardForm({
    username: str(ppp.username),
    password: str(ppp.password),
    service_name: str(ppp.service_name),
    vlan: str(ppp.vlan),
    nat: boolStr(ppp.nat),
  });
  const dis = !managed || busy;
  const idx = wanIndexLabel(ppp.path, ppp.index);
  return (
    <AccordionCard icon={<Globe size={16} aria-hidden />}
      title={`PPP Interface${idx ? ` ${idx}` : ""} · ${ppp.name ?? "PPPoE"}`}
      summary={`${ppp.connection_status ?? "—"} · ${ppp.external_ip ?? "—"}`}
      onRefresh={onRefresh} refreshBusy={busy}>
      <Row label="Status"><TonePill tone={ppp.connection_status === "Connected" ? "up" : "idle"}>{ppp.connection_status ?? "Tidak diketahui"}</TonePill></Row>
      <Row label="Nama koneksi">{dash(ppp.name)}</Row>
      <Row label="Tipe koneksi">{dash(ppp.connection_type)}</Row>
      <ERow label="Nama pengguna">
        <EText mono value={form.values.username} disabled={dis}
               onChange={(v) => form.set("username", v)} />
      </ERow>
      <ERow label="Kata sandi">
        <EPassword label="Kata sandi PPPoE" value={form.values.password} disabled={dis}
                   onChange={(v) => form.set("password", v)} />
      </ERow>
      <ERow label="Nama layanan PPPoE">
        <EText mono value={form.values.service_name} disabled={dis}
               onChange={(v) => form.set("service_name", v)} />
      </ERow>
      <Row label="IP eksternal"><span className="font-mono-num">{dash(ppp.external_ip)}</span></Row>
      <Row label="MAC"><span className="font-mono-num">{dash(ppp.mac)}</span></Row>
      <ERow label="VLAN">
        <EText mono type="number" value={form.values.vlan} disabled={dis}
               onChange={(v) => form.set("vlan", v)} />
      </ERow>
      <ERow label="NAT">
        <EBool value={form.values.nat} disabled={dis} onChange={(v) => form.set("nat", v)} />
      </ERow>
      <Row label="MRU">{dash(ppp.mru)}{ppp.max_mru != null ? ` (maks ${String(ppp.max_mru)})` : ""}</Row>
      <Row label="Pemicu koneksi">{dash(ppp.trigger)}</Row>
      <Row label="Uptime koneksi">{fmtUptime(ppp.uptime)}</Row>
      <ApplyBar label={`PPP Interface${idx ? ` ${idx}` : ""} · ${ppp.name ?? "PPPoE"}`} dirty={form.dirty} busy={busy} disabled={dis} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          if ("username" in c) fields.username = c.username;
          if ("password" in c && c.password) fields.password = c.password;
          if ("service_name" in c) fields.svc_name = c.service_name;
          if ("vlan" in c) fields.vlan = Number(c.vlan);
          if ("nat" in c) fields.nat = c.nat === "true";
          if (Object.keys(fields).length) onApply("ppp", { fields, base_path: ppp.path });
        }} />
    </AccordionCard>
  );
}

function IpCard({ ip, managed, busy, onRefresh, onApply }: {
  ip: NonNullable<DevSummary["ip"]>[number]; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
}) {
  const form = useCardForm({
    addressing_type: str(ip.addressing_type) || "DHCP",
    external_ip: str(ip.external_ip),
    subnet_mask: str(ip.subnet_mask),
    gateway: str(ip.gateway),
    dns: str(ip.dns),
    vlan: str(ip.vlan),
    nat: boolStr(ip.nat),
  });
  const dis = !managed || busy;
  const isStatic = form.values.addressing_type === "Static";
  const idx = wanIndexLabel(ip.path, ip.index);
  return (
    <AccordionCard icon={<Globe size={16} aria-hidden />}
      title={`IP Interface${idx ? ` ${idx}` : ""} · ${ip.name ?? "WAN IP"}`}
      summary={`${ip.connection_status ?? "—"} · ${ip.external_ip ?? "—"}`}
      onRefresh={onRefresh} refreshBusy={busy}>
      <Row label="Status"><TonePill tone={ip.connection_status === "Connected" ? "up" : "idle"}>{ip.connection_status ?? "Tidak diketahui"}</TonePill></Row>
      <Row label="Tipe koneksi">{dash(ip.connection_type)}</Row>
      <ERow label="Pengalamatan">
        <ESelect value={form.values.addressing_type} disabled={dis}
                 onChange={(v) => form.set("addressing_type", v)}
                 options={[{ value: "DHCP", label: "DHCP" }, { value: "Static", label: "Statis" }]} />
      </ERow>
      <ERow label="IP eksternal">
        <EText mono value={form.values.external_ip} disabled={dis || !isStatic}
               onChange={(v) => form.set("external_ip", v)} />
      </ERow>
      <ERow label="Subnet mask">
        <EText mono value={form.values.subnet_mask} disabled={dis || !isStatic}
               onChange={(v) => form.set("subnet_mask", v)} />
      </ERow>
      <ERow label="Gateway">
        <EText mono value={form.values.gateway} disabled={dis || !isStatic}
               onChange={(v) => form.set("gateway", v)} />
      </ERow>
      <ERow label="DNS">
        <EText mono value={form.values.dns} disabled={dis}
               onChange={(v) => form.set("dns", v)} />
      </ERow>
      <Row label="MAC"><span className="font-mono-num">{dash(ip.mac)}</span></Row>
      <ERow label="VLAN">
        <EText mono type="number" value={form.values.vlan} disabled={dis}
               onChange={(v) => form.set("vlan", v)} />
      </ERow>
      <ERow label="NAT">
        <EBool value={form.values.nat} disabled={dis} onChange={(v) => form.set("nat", v)} />
      </ERow>
      <ApplyBar label={`IP Interface${idx ? ` ${idx}` : ""} · ${ip.name ?? "WAN IP"}`} dirty={form.dirty} busy={busy} disabled={dis} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          if ("addressing_type" in c) fields.addressing_type = c.addressing_type;
          if (isStatic) {
            if ("external_ip" in c) fields.external_ip = c.external_ip;
            if ("subnet_mask" in c) fields.subnet_mask = c.subnet_mask;
            if ("gateway" in c) fields.gateway = c.gateway;
          }
          if ("dns" in c) fields.dns = c.dns;
          if ("vlan" in c) fields.vlan = Number(c.vlan);
          if ("nat" in c) fields.nat = c.nat === "true";
          if (Object.keys(fields).length) onApply("ip", { fields, base_path: ip.path });
        }} />
    </AccordionCard>
  );
}

function LanDhcpCard({ dev, managed, busy, onRefresh, onApply }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
}) {
  const lan = dev.lan ?? {};
  const form = useCardForm({
    dhcp_enable: boolStr(lan.dhcp_enable),
    lan_ip: str(lan.ip),
    lan_subnet: str(lan.subnet),
    dhcp_start: str(lan.dhcp_start),
    dhcp_end: str(lan.dhcp_end),
    lease_time: str(lan.lease_time),
    dns_servers: str(lan.dns_servers),
    domain_name: str(lan.domain_name),
  });
  const dis = !managed || busy;
  return (
    <AccordionCard icon={<PlugsConnected size={16} aria-hidden />} title="LAN DHCP Server"
      summary={`${lan.dhcp_enable ? "Aktif" : "Nonaktif"} · ${lan.ip ?? "—"}`}
      onRefresh={onRefresh} refreshBusy={busy}>
      <ERow label="Server DHCP">
        <EBool value={form.values.dhcp_enable} disabled={dis} onChange={(v) => form.set("dhcp_enable", v)} />
      </ERow>
      <ERow label="IP LAN"><EText mono value={form.values.lan_ip} disabled={dis} onChange={(v) => form.set("lan_ip", v)} /></ERow>
      <ERow label="Subnet LAN"><EText mono value={form.values.lan_subnet} disabled={dis} onChange={(v) => form.set("lan_subnet", v)} /></ERow>
      <ERow label="Awal rentang"><EText mono value={form.values.dhcp_start} disabled={dis} onChange={(v) => form.set("dhcp_start", v)} /></ERow>
      <ERow label="Akhir rentang"><EText mono value={form.values.dhcp_end} disabled={dis} onChange={(v) => form.set("dhcp_end", v)} /></ERow>
      <ERow label="Masa sewa (detik)"><EText mono type="number" value={form.values.lease_time} disabled={dis} onChange={(v) => form.set("lease_time", v)} /></ERow>
      <ERow label="Server DNS"><EText mono value={form.values.dns_servers} disabled={dis} onChange={(v) => form.set("dns_servers", v)} /></ERow>
      <ERow label="Nama domain"><EText value={form.values.domain_name} disabled={dis} onChange={(v) => form.set("domain_name", v)} /></ERow>
      <Row label="Gateway LAN"><span className="font-mono-num">{dash(lan.ip_routers)}</span></Row>
      <ApplyBar label="LAN DHCP Server" dirty={form.dirty} busy={busy} disabled={dis} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(c)) {
            fields[k] = k === "dhcp_enable" ? v === "true" : k === "lease_time" ? Number(v) : v;
          }
          if (Object.keys(fields).length) onApply("lan_dhcp", { fields });
        }} />
    </AccordionCard>
  );
}

function LanPortRow({ port, managed, busy, onApply }: {
  port: NonNullable<DevSummary["lan_ports"]>[number];
  managed: boolean; busy: boolean; onApply: ApplyFn;
}) {
  const form = useCardForm({
    enable: boolStr(port.enable),
    max_bit_rate: str(port.max_bit_rate) || "Auto",
    duplex_mode: str(port.duplex_mode) || "Auto",
    l3_enable: boolStr(port.l3_enable),
    flow_control: boolStr(port.flow_control),
  });
  const dis = !managed || busy;
  return (
    <div className="border-b border-subtle py-2 last:border-0">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="font-mono-num text-sm font-semibold text-ink">{dash(port.name)}</span>
        <TonePill tone={port.status === "Up" ? "up" : "idle"}>{dash(port.status)}</TonePill>
        <span className="font-mono-num text-xs text-muted">
          {fmtSpeed(port.speed)} · {fmtDuplex(port.duplex)} · MAC {dash(port.mac)}
        </span>
      </div>
      <div className="mt-1.5 grid gap-x-4 sm:grid-cols-2">
        <ERow label="Port aktif"><EBool value={form.values.enable} disabled={dis} onChange={(v) => form.set("enable", v)} /></ERow>
        <ERow label="Kecepatan maks">
          <ESelect value={form.values.max_bit_rate} disabled={dis} onChange={(v) => form.set("max_bit_rate", v)}
                   options={["Auto", "10", "100", "1000"].map((v) => ({ value: v, label: v === "Auto" ? "Otomatis" : `${v} Mbps` }))} />
        </ERow>
        <ERow label="Mode duplex">
          <ESelect value={form.values.duplex_mode} disabled={dis} onChange={(v) => form.set("duplex_mode", v)}
                   options={["Auto", "Full", "Half"].map((v) => ({ value: v, label: v === "Auto" ? "Otomatis" : v }))} />
        </ERow>
        <ERow label="L3"><EBool value={form.values.l3_enable} disabled={dis} onChange={(v) => form.set("l3_enable", v)} /></ERow>
        <ERow label="Flow control"><EBool value={form.values.flow_control} disabled={dis} onChange={(v) => form.set("flow_control", v)} /></ERow>
      </div>
      <ApplyBar label={`port LAN ${dash(port.name)}`} dirty={form.dirty} busy={busy} disabled={dis} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(c)) {
            fields[k] = ["enable", "l3_enable", "flow_control"].includes(k) ? v === "true" : v;
          }
          if (Object.keys(fields).length) onApply("lan_port", { fields, index: Number(port.index) });
        }} />
    </div>
  );
}

function WlanCard({ wlan, managed, busy, onRefresh, onApply }: {
  wlan: NonNullable<DevSummary["wlan"]>[number]; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
}) {
  const txOptions = str(wlan.tx_power_supported).split(",").map((s) => s.trim()).filter(Boolean);
  const form = useCardForm({
    ssid: str(wlan.ssid),
    password: str(wlan.password),
    enable: boolStr(wlan.enable),
    radio_enabled: boolStr(wlan.radio_enabled),
    beacon_type: str(wlan.beacon_type) || "WPAand11i",
    security: str(wlan.wpa_encryption) || "TKIPandAESEncryption",
    auto_channel: boolStr(wlan.auto_channel),
    channel: str(wlan.channel),
    regulatory_domain: str(wlan.regulatory_domain),
    tx_power: str(wlan.tx_power) || "100",
    ssid_broadcast: boolStr(wlan.ssid_broadcast),
    max_devices: str(wlan.max_devices),
    mac_filter: boolStr(wlan.mac_filter),
    wmm: boolStr(wlan.wmm),
  });
  const dis = !managed || busy;
  const autoCh = form.values.auto_channel === "true";
  return (
    <AccordionCard icon={<Broadcast size={16} aria-hidden />}
      title={`Wireless LAN ${wlan.index}${wlan.rf_band ? ` · ${String(wlan.rf_band)}` : ""}`}
      summary={`${wlan.ssid ?? "—"} · ${wlan.enable ? "Aktif" : "Nonaktif"}`}
      onRefresh={onRefresh} refreshBusy={busy}>
      <ERow label="SSID"><EText value={form.values.ssid} disabled={dis} onChange={(v) => form.set("ssid", v)} /></ERow>
      <ERow label="Kata sandi WiFi">
        <EPassword label="Kata sandi WiFi" value={form.values.password} disabled={dis}
                   onChange={(v) => form.set("password", v)} />
      </ERow>
      <Row label="Status"><TonePill tone={wlan.status === "Up" ? "up" : "idle"}>{dash(wlan.status)}</TonePill></Row>
      <ERow label="Aktif"><EBool value={form.values.enable} disabled={dis} onChange={(v) => form.set("enable", v)} /></ERow>
      <ERow label="Radio"><EBool value={form.values.radio_enabled} disabled={dis} onChange={(v) => form.set("radio_enabled", v)} /></ERow>
      <Row label="BSSID"><span className="font-mono-num">{dash(wlan.bssid)}</span></Row>
      <Row label="Standar">{dash(wlan.standard)}</Row>
      <ERow label="Mode keamanan">
        <ESelect value={form.values.beacon_type} disabled={dis} onChange={(v) => form.set("beacon_type", v)}
                 options={[
                   { value: "WPAand11i", label: "WPA/WPA2" },
                   { value: "11i", label: "WPA2" },
                   { value: "WPA", label: "WPA" },
                   { value: "Basic", label: "WEP" },
                   { value: "None", label: "Terbuka" },
                 ]} />
      </ERow>
      <ERow label="Enkripsi">
        <ESelect value={form.values.security} disabled={dis} onChange={(v) => form.set("security", v)}
                 options={[
                   { value: "TKIPandAESEncryption", label: "TKIP + AES" },
                   { value: "AESEncryption", label: "AES" },
                   { value: "TKIPEncryption", label: "TKIP" },
                 ]} />
      </ERow>
      <Row label="Lebar kanal">{dash(wlan.channel_width)}</Row>
      <ERow label="Kanal otomatis"><EBool value={form.values.auto_channel} disabled={dis} onChange={(v) => form.set("auto_channel", v)} /></ERow>
      <ERow label="Kanal">
        <EText mono type="number" value={form.values.channel} disabled={dis || autoCh}
               onChange={(v) => form.set("channel", v)} />
      </ERow>
      <ERow label="Negara"><EText mono value={form.values.regulatory_domain} disabled={dis} onChange={(v) => form.set("regulatory_domain", v)} /></ERow>
      <ERow label="Daya pancar">
        <ESelect value={form.values.tx_power} disabled={dis} onChange={(v) => form.set("tx_power", v)}
                 options={(txOptions.length ? txOptions : ["100"]).map((v) => ({ value: v, label: `${v} %` }))} />
      </ERow>
      <ERow label="SSID disiarkan"><EBool value={form.values.ssid_broadcast} disabled={dis} onLabel="Ya" offLabel="Tidak" onChange={(v) => form.set("ssid_broadcast", v)} /></ERow>
      <ERow label="Maks perangkat"><EText mono type="number" value={form.values.max_devices} disabled={dis} onChange={(v) => form.set("max_devices", v)} /></ERow>
      <ERow label="Filter MAC"><EBool value={form.values.mac_filter} disabled={dis} onChange={(v) => form.set("mac_filter", v)} /></ERow>
      <ERow label="WMM"><EBool value={form.values.wmm} disabled={dis} onChange={(v) => form.set("wmm", v)} /></ERow>
      <Row label="Perangkat terhubung">
        {`${String(wlan.total_associations ?? (wlan.associated?.length ?? 0))} dari maks ${dash(wlan.max_devices)}`}
      </Row>
      {(wlan.associated ?? []).map((a, i) => (
        <Row key={i} label={`Perangkat ${i + 1}`}>
          <Segs parts={[dash(a.mac), dash(a.ip), ...(a.signal != null ? [`sinyal ${String(a.signal)}`] : [])]} />
        </Row>
      ))}
      <ApplyBar label={`Wireless LAN ${wlan.index}${wlan.ssid ? ` · ${wlan.ssid}` : ""}`} dirty={form.dirty} busy={busy} disabled={dis} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(c)) {
            if (["enable", "radio_enabled", "auto_channel", "ssid_broadcast", "mac_filter", "wmm"].includes(k)) fields[k] = v === "true";
            else if (["channel", "tx_power", "max_devices"].includes(k)) fields[k] = Number(v);
            else if (k === "password") { if (v) fields.password = v; }
            else fields[k] = v;
          }
          if (Object.keys(fields).length) onApply("wlan", { fields, wlan_index: Number(wlan.index) });
        }} />
    </AccordionCard>
  );
}

function FhSecurityCard({ dev, managed, busy, onRefresh, onApply }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
}) {
  const acl = dev.fh_acl ?? { enable: null, mode: null, remote_access: null, rules: [] };
  const rules = acl.rules ?? [];
  const master = useCardForm({
    acl_enable: boolStr(acl.enable),
    remote_access: boolStr(acl.remote_access),
  });
  const [editing, setEditing] = useState<null | { index: number | null }>(null);
  const [form, setForm] = useState({
    enable: "true", start_ip: "", end_ip: "", protocol: "ALL", interface: "WAN",
  });
  const [confirmDelete, setConfirmDelete] = useState<number | null>(null);
  const dis = !managed || busy;
  const focusFormFirst = () => {
    requestAnimationFrame(() => {
      document.querySelector<HTMLElement>("[data-fh-rule-form] input")?.focus();
    });
  };
  const openAdd = () => {
    setForm({ enable: "true", start_ip: "", end_ip: "", protocol: "ALL", interface: "WAN" });
    setEditing({ index: null });
    focusFormFirst();
  };
  const openEdit = (r: (typeof rules)[number]) => {
    setForm({
      enable: r.enable ? "true" : "false",
      start_ip: r.start_ip ?? "", end_ip: r.end_ip ?? "",
      protocol: r.protocol ?? "ALL", interface: r.interface ?? "WAN",
    });
    setEditing({ index: r.index });
    focusFormFirst();
  };
  /* Form inline dan konfirmasi hapus sebaris menukar tombol yang
     sedang terfokus: tanpa pemindahan fokus eksplisit, fokus jatuh
     ke body tiap kali form dibuka, ditutup, atau konfirmasi
     berganti. Buka form memfokuskan isian pertamanya, tutup
     mengembalikan ke tombol pemicunya, konfirmasi memfokuskan
     Batal (pilihan aman), dan sesudah hapus ke Tambah aturan. */
  const focusRuleButton = (label: string) => {
    requestAnimationFrame(() => {
      // Aksi aturan dirender dua kali (tabel desktop dan kartu
      // mobile, satu tersembunyi CSS): fokuskan yang terlihat.
      const candidates = document.querySelectorAll<HTMLElement>(`button[aria-label="${label}"]`);
      const visible = [...candidates].find((el) => el.offsetParent !== null) ?? candidates[0];
      visible?.focus();
    });
  };
  const closeEditing = () => {
    const idx = editing?.index;
    setEditing(null);
    if (idx === null || idx === undefined) focusRuleButton("Tambah aturan ACL");
    else focusRuleButton(`Ubah aturan ${idx}`);
  };
  const sourceLabel = (r: (typeof rules)[number]) => {
    if (!r.start_ip && !r.end_ip) return "--";
    if (r.start_ip && r.end_ip && r.start_ip !== r.end_ip) return `${r.start_ip} – ${r.end_ip}`;
    return r.start_ip || r.end_ip;
  };
  // Rentang IP sumber divalidasi di klien (bentuk IPv4 dan awal tidak
  // melewati akhir): galat tampil di form, bukan sesudah job ACS gagal.
  const startIp = form.start_ip.trim();
  const endIp = form.end_ip.trim();
  const startError = startIp !== "" && !ipv4Valid(startIp)
    ? "IP sumber awal harus bentuk IPv4 yang sah, atau kosong untuk semua IP." : undefined;
  const endError = endIp !== "" && !ipv4Valid(endIp)
    ? "IP sumber akhir harus bentuk IPv4 yang sah, atau kosong untuk semua IP."
    : startIp !== "" && endIp !== "" && ipv4ToNum(startIp) > ipv4ToNum(endIp)
      ? "IP sumber awal tidak boleh lebih besar dari IP sumber akhir." : undefined;
  const formError = startError ?? endError ?? null;
  /* Satu daftar aksi aturan, dua rupa: sel tabel desktop dan kartu
     mobile memakai tombol yang sama (Ubah quiet, Hapus dangerQuiet
     seperti tabel lain), konfirmasi hapus sebaris di tempatnya. */
  const ruleActions = (r: (typeof rules)[number]) => (
    <span className="flex flex-wrap justify-end gap-1.5">
      {confirmDelete === r.index ? (
        <>
          <Button size="sm" variant="danger" busy={busy} disabled={dis}
                  aria-label={`Yakin hapus aturan ${r.index}`}
                  onClick={() => { setConfirmDelete(null); onApply("security_fh", { fields: { action: "delete", index: r.index } }); focusRuleButton("Tambah aturan ACL"); }}>
            Yakin hapus
          </Button>
          <Button size="sm" variant="secondary" disabled={dis} autoFocus aria-label={`Batal hapus aturan ${r.index}`} onClick={() => { setConfirmDelete(null); focusRuleButton(`Hapus aturan ${r.index}`); }}>
            Batal
          </Button>
        </>
      ) : (
        <>
          <Button size="sm" variant="quiet" disabled={dis || editing !== null} aria-label={`Ubah aturan ${r.index}`} onClick={() => openEdit(r)}>
            Ubah
          </Button>
          <Button size="sm" variant="dangerQuiet" disabled={dis || editing !== null} aria-label={`Hapus aturan ${r.index}`} onClick={() => setConfirmDelete(r.index)}>
            Hapus
          </Button>
        </>
      )}
    </span>
  );
  return (
    <AccordionCard icon={<ShieldCheck size={16} aria-hidden />} title="Security"
      summary={`ACL ${acl.enable ? "aktif" : acl.enable === false ? "nonaktif" : "belum terbaca"} · ${rules.length} aturan`}
      onRefresh={onRefresh} refreshBusy={busy}>
      <ERow label="ACL aktif (saklar utama)">
        <ERadios name="fh-acl-master" value={master.values.acl_enable} disabled={dis}
                 onChange={(v) => master.set("acl_enable", v)} />
      </ERow>
      {acl.remote_access !== null && (
        <ERow label="Akses web dari WAN">
          <ERadios name="fh-remote-access" value={master.values.remote_access} disabled={dis}
                   onChange={(v) => master.set("remote_access", v)} />
        </ERow>
      )}
      <ApplyBar label="saklar utama Security" dirty={master.dirty} busy={busy} disabled={dis} onCancel={master.reset}
        onApply={() => {
          const c = master.changed();
          const fields: Record<string, unknown> = { action: "set_master" };
          if ("acl_enable" in c) fields.acl_enable = c.acl_enable === "true";
          if ("remote_access" in c) fields.remote_access = c.remote_access === "true";
          onApply("security_fh", { fields });
        }} />
      <div className="mt-2 flex items-center justify-between gap-2 border-t border-subtle pt-3">
        <p className="text-sm font-semibold text-ink">Pengaturan ACL (Akses WAN)</p>
        <Button size="sm" variant="secondary" disabled={dis || editing !== null} aria-label="Tambah aturan ACL" onClick={openAdd}>
          + Tambah aturan
        </Button>
      </div>
      {rules.length === 0 && (
        <p className="py-2 text-sm text-muted">Belum ada aturan ACL. Tanpa aturan aktif, akses remote dari WAN tertutup.</p>
      )}
      {rules.length > 0 && (
        <>
          {/* Tabel desktop memakai .tbl terpusat (kepala uppercase,
              hairline, hover baris) seperti tabel lain; mobile kartu
              per aturan supaya panel tidak bergulir menyamping. */}
          <div className="hidden overflow-x-auto sm:block">
            <table className="tbl">
              <caption className="sr-only">Daftar aturan ACL FiberHome</caption>
              <thead>
                <tr>
                  <th scope="col">ID</th>
                  <th scope="col">Aktif</th>
                  <th scope="col">IP sumber</th>
                  <th scope="col">Protokol</th>
                  <th scope="col">Antarmuka</th>
                  <th scope="col" className="text-right"><span className="sr-only">Aksi</span></th>
                </tr>
              </thead>
              <tbody>
                {rules.map((r) => (
                  <tr key={r.index}>
                    <td className="font-mono-num">{r.index}</td>
                    <td><TonePill tone={r.enable ? "up" : "idle"}>{r.enable ? "YA" : "TIDAK"}</TonePill></td>
                    <td className="font-mono-num">{sourceLabel(r)}</td>
                    <td>{r.protocol}</td>
                    <td>{r.interface}</td>
                    <td className="text-right">{ruleActions(r)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="grid gap-3 sm:hidden">
            {rules.map((r) => (
              <article key={r.index} className="min-w-0 rounded-lg bg-sunken/20 p-4">
                <div className="flex min-w-0 items-center justify-between gap-2">
                  <p className="font-semibold text-ink">Aturan <span className="font-mono-num">{r.index}</span></p>
                  <TonePill tone={r.enable ? "up" : "idle"}>{r.enable ? "YA" : "TIDAK"}</TonePill>
                </div>
                <p className="mt-1 font-mono-num text-xs break-words text-muted">IP sumber {sourceLabel(r)}</p>
                <p className="mt-0.5 text-xs text-muted">{r.protocol} · {r.interface}</p>
                <div className="mt-2">{ruleActions(r)}</div>
              </article>
            ))}
          </div>
        </>
      )}
      {editing !== null && (
        <div data-fh-rule-form className="mt-3 rounded-md border border-subtle bg-sunken/60 px-3 py-1">
          <p className="pt-2 text-sm font-semibold text-ink">
            {editing.index === null ? "Tambah aturan" : `Ubah aturan ${editing.index}`}
          </p>
          <ERow label="Aktif">
            <ERadios name="fh-acl-rule-enable" value={form.enable} disabled={dis}
                     onLabel="YA" offLabel="TIDAK"
                     onChange={(v) => setForm((s) => ({ ...s, enable: v }))} />
          </ERow>
          <ERow label="IP sumber awal" error={startError}>
            <EText mono value={form.start_ip} disabled={dis} placeholder="kosong = semua IP"
                   onChange={(v) => setForm((s) => ({ ...s, start_ip: v }))} />
          </ERow>
          <ERow label="IP sumber akhir" error={endError}>
            <EText mono value={form.end_ip} disabled={dis} placeholder="kosong = semua IP"
                   onChange={(v) => setForm((s) => ({ ...s, end_ip: v }))} />
          </ERow>
          <ERow label="Protokol">
            <ESelect value={form.protocol} disabled={dis}
                     onChange={(v) => setForm((s) => ({ ...s, protocol: v }))}
                     options={["ALL", "TCP", "UDP", "ICMP"].map((v) => ({ value: v, label: v }))} />
          </ERow>
          <ERow label="Antarmuka">
            <ESelect value={form.interface} disabled={dis}
                     onChange={(v) => setForm((s) => ({ ...s, interface: v }))}
                     options={[{ value: "WAN", label: "WAN" }, { value: "LAN", label: "LAN" }]} />
          </ERow>
          <div className="flex flex-wrap items-center justify-end gap-2 border-t border-subtle py-3">
            <Button size="sm" variant="secondary" disabled={busy}
                    aria-label={editing.index === null ? "Batal tambah aturan" : `Batal ubah aturan ${editing.index}`}
                    onClick={closeEditing}>
              Batal
            </Button>
            <Button size="sm" variant="primary" busy={busy} disabled={dis || formError !== null}
                    aria-label={editing.index === null ? "Simpan aturan baru" : `Simpan aturan ${editing.index}`}
                    onClick={() => {
                      onApply("security_fh", {
                        fields: {
                          action: editing.index === null ? "add" : "update",
                          ...(editing.index === null ? {} : { index: editing.index }),
                          enable: form.enable === "true",
                          start_ip: form.start_ip.trim(),
                          end_ip: form.end_ip.trim(),
                          protocol: form.protocol,
                          interface: form.interface,
                        },
                      });
                      closeEditing();
                    }}>
              Simpan
            </Button>
          </div>
        </div>
      )}
      <p className="pt-2 text-xs text-muted">
        Aturan ALL dari WAN dengan IP kosong membuka akses remote (web dan layanan lain) dari semua IP WAN.
        Isi rentang IP sumber untuk membatasi siapa yang boleh masuk.
      </p>
    </AccordionCard>
  );
}

function SecurityCard({ dev, managed, busy, onRefresh, onApply }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
}) {
  const s: NonNullable<DevSummary["security"]> = dev.security ?? ({} as NonNullable<DevSummary["security"]>);
  const webUser = (s.web_users ?? []).find((u) => Number(u.index) === 1);
  const webAdmin = (s.web_users ?? []).find((u) => Number(u.index) === 2);
  const wlan0 = (dev.wlan ?? [])[0];
  const form = useCardForm({
    ftp_wan: boolStr(s.ftp_wan),
    ftp_lan: boolStr(s.ftp_lan),
    http_wan: boolStr(s.http_wan),
    http_lan: boolStr(s.http_lan),
    ssh_wan: boolStr(s.ssh_wan),
    ssh_lan: boolStr(s.ssh_lan),
    samba_wan: boolStr(s.samba_wan),
    samba_lan: boolStr(s.samba_lan),
    telnet_wan: boolStr(s.telnet_wan),
    telnet_lan: boolStr(s.telnet_lan),
    icmp_echo: boolStr(s.icmp_echo),
    ssh_enable: boolStr(s.ssh_enable),
    telnet_access: boolStr(s.telnet_access),
    cli_username: str(s.cli_username),
    cli_password: "",
    web_user_enable: boolStr(webUser?.enable),
    web_user_name: str(webUser?.username),
    web_user_password: "",
    web_admin_enable: boolStr(webAdmin?.enable),
    web_admin_name: str(webAdmin?.username),
    web_admin_password: "",
    mac_filter: boolStr(wlan0?.mac_filter ?? s.mac_filter),
  });
  const dis = !managed || busy;
  const R = (label: string, key: string, onLabel?: string, offLabel?: string) => (
    <ERow label={label}>
      <ERadios name={`sec-${key}`} value={form.values[key]} disabled={dis}
               onLabel={onLabel} offLabel={offLabel}
               onChange={(v) => form.set(key, v)} />
    </ERow>
  );
  return (
    <AccordionCard icon={<ShieldCheck size={16} aria-hidden />} title="Security"
      summary={`SSH ${yesNo(s.ssh_enable)} · Telnet ${yesNo(s.telnet_access)}`}
      onRefresh={onRefresh} refreshBusy={busy}>
      {R("Akses FTP dari WAN", "ftp_wan")}
      {R("Akses FTP dari LAN", "ftp_lan")}
      {R("Akses antarmuka web dari WAN", "http_wan")}
      {R("Akses antarmuka web dari LAN", "http_lan")}
      {R("Akses SSH dari WAN", "ssh_wan")}
      {R("Akses SSH dari LAN", "ssh_lan")}
      {R("Akses Samba dari WAN", "samba_wan")}
      {R("Akses Samba dari LAN", "samba_lan")}
      {R("Akses Telnet dari WAN", "telnet_wan")}
      {R("Akses Telnet dari LAN", "telnet_lan")}
      {R("Balasan ICMP Echo WAN", "icmp_echo", "Izinkan", "Blokir")}
      {R("Layanan SSH", "ssh_enable")}
      {R("Layanan Telnet", "telnet_access")}
      <ERow label="Pengguna CLI"><EText mono value={form.values.cli_username} disabled={dis} onChange={(v) => form.set("cli_username", v)} /></ERow>
      <ERow label="Kata sandi CLI">
        <EPassword label="Kata sandi CLI" value={form.values.cli_password} disabled={dis}
                   onChange={(v) => form.set("cli_password", v)} />
      </ERow>
      {R("Akun web pengguna", "web_user_enable")}
      <ERow label="Nama web pengguna"><EText value={form.values.web_user_name} disabled={dis} onChange={(v) => form.set("web_user_name", v)} /></ERow>
      <ERow label="Kata sandi web pengguna">
        <EPassword label="Kata sandi web pengguna" value={form.values.web_user_password} disabled={dis}
                   onChange={(v) => form.set("web_user_password", v)} />
      </ERow>
      {R("Akun web admin", "web_admin_enable")}
      <ERow label="Nama web admin"><EText value={form.values.web_admin_name} disabled={dis} onChange={(v) => form.set("web_admin_name", v)} /></ERow>
      <ERow label="Kata sandi web admin">
        <EPassword label="Kata sandi web admin" value={form.values.web_admin_password} disabled={dis}
                   onChange={(v) => form.set("web_admin_password", v)} />
      </ERow>
      {R("Filter MAC WiFi", "mac_filter")}
      <p className="pt-1 text-xs text-muted">Kata sandi kosong berarti tidak diubah.</p>
      <ApplyBar label="Security" dirty={form.dirty} busy={busy} disabled={dis} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(c)) {
            if (k === "mac_filter") continue;
            if (k.endsWith("_password")) { if (v) fields[k] = v; }
            else if (k === "cli_username" || k.endsWith("_name")) fields[k] = v;
            else fields[k] = v === "true";
          }
          if (Object.keys(fields).length) onApply("security", { fields });
          if ("mac_filter" in c && wlan0) {
            onApply("wlan", { wlan_index: wlan0.index, fields: { mac_filter: c.mac_filter === "true" } });
          }
        }} />
    </AccordionCard>
  );
}

function VoiceCard({ dev, managed, busy, onRefresh, onApply }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
}) {
  const lines = dev.voice ?? [];
  return (
    <AccordionCard icon={<PhoneCall size={16} aria-hidden />} title="Voice Lines"
      summary={`${lines.length} saluran`} onRefresh={onRefresh} refreshBusy={busy}>
      {lines.length === 0 && <p className="text-sm text-muted">Tidak ada saluran suara terbaca dari perangkat.</p>}
      {lines.map((v, i) => (
        <VoiceLine key={i} voice={v} managed={managed} busy={busy} onApply={onApply} />
      ))}
    </AccordionCard>
  );
}

function VoiceLine({ voice, managed, busy, onApply }: {
  voice: NonNullable<DevSummary["voice"]>[number];
  managed: boolean; busy: boolean; onApply: ApplyFn;
}) {
  const form = useCardForm({
    enable: boolStr(voice.enable),
    directory_number: str(voice.directory_number),
    sip_username: str(voice.sip_username),
    sip_password: "",
  });
  const dis = !managed || busy;
  return (
    <div className="border-b border-subtle py-2 last:border-0">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="text-sm font-semibold text-ink">Saluran {String(voice.line_index ?? "")}</span>
        <TonePill tone={voice.status === "Up" || voice.status === "Registered" ? "up" : "idle"}>{dash(voice.status)}</TonePill>
        <span className="text-xs text-muted">
          Server SIP {dash(voice.sip_server)}{voice.sip_port != null ? `:${String(voice.sip_port)}` : ""}
        </span>
      </div>
      <ERow label="Saluran aktif"><EBool value={form.values.enable} disabled={dis} onChange={(v) => form.set("enable", v)} /></ERow>
      <ERow label="Nomor direktori"><EText mono value={form.values.directory_number} disabled={dis} onChange={(v) => form.set("directory_number", v)} /></ERow>
      <ERow label="Pengguna SIP"><EText mono value={form.values.sip_username} disabled={dis} onChange={(v) => form.set("sip_username", v)} /></ERow>
      <ERow label="Kata sandi SIP">
        <EPassword label="Kata sandi SIP" value={form.values.sip_password} disabled={dis}
                   onChange={(v) => form.set("sip_password", v)} />
      </ERow>
      <ApplyBar label={`saluran suara ${String(voice.line_index ?? "")}`} dirty={form.dirty} busy={busy} disabled={dis} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(c)) {
            if (k === "sip_password") { if (v) fields[k] = v; }
            else if (k === "enable") fields[k] = v === "true";
            else fields[k] = v;
          }
          if (Object.keys(fields).length) {
            onApply("voice", { fields, index: Number(voice.line_index ?? 1) });
          }
        }} />
    </div>
  );
}

function PortForwardCard({ dev, managed, busy, onRefresh, onApply, onDeleteMapping }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn; onDeleteMapping: (path: string) => void;
}) {
  const wanBases = [
    ...(dev.ppp ?? []).map((p) => {
      const lbl = wanIndexLabel(p.path, p.index);
      return { path: p.path, label: `PPP${lbl ? ` ${lbl}` : ""} · ${p.name ?? "PPPoE"}` };
    }),
    ...(dev.ip ?? []).map((p) => {
      const lbl = wanIndexLabel(p.path, p.index);
      return { path: p.path, label: `IP${lbl ? ` ${lbl}` : ""} · ${p.name ?? "WAN IP"}` };
    }),
  ];
  const mappings = [
    ...(dev.ppp ?? []).flatMap((p) => (p.port_mappings ?? []).map((m) => ({ ...m, wan: p.name ?? "PPPoE" }))),
    ...(dev.ip ?? []).flatMap((p) => (p.port_mappings ?? []).map((m) => ({ ...m, wan: p.name ?? "WAN IP" }))),
  ];
  const [form, setForm] = useState({
    wan_path: "", description: "", external_port: "", internal_client: "",
    internal_port: "", protocol: "TCP",
  });
  const dis = !managed || busy;
  const wanPath = form.wan_path || wanBases[0]?.path || "";
  // Port dan IP internal divalidasi di klien: nilai di luar rentang
  // atau bukan IPv4 disebut di form, bukan gagal sesudah job ACS.
  const portValid = (v: string) => /^\d+$/.test(v.trim()) && Number(v) >= 1 && Number(v) <= 65535;
  const fieldErrors = {
    external_port: form.external_port.trim() !== "" && !portValid(form.external_port)
      ? "Port eksternal harus angka 1 sampai 65535." : undefined,
    internal_client: form.internal_client.trim() !== "" && !ipv4Valid(form.internal_client.trim())
      ? "IP internal harus bentuk IPv4 yang sah." : undefined,
    internal_port: form.internal_port.trim() !== "" && !portValid(form.internal_port)
      ? "Port internal harus angka 1 sampai 65535." : undefined,
  };
  const addReady = !!wanPath && !!form.external_port && !!form.internal_client && !!form.internal_port
    && !fieldErrors.external_port && !fieldErrors.internal_client && !fieldErrors.internal_port;
  return (
    <AccordionCard icon={<ShareNetwork size={16} aria-hidden />} title="Port Forward"
      summary={`${mappings.length} aturan`} onRefresh={onRefresh} refreshBusy={busy}>
      {mappings.length === 0 && <p className="text-sm text-muted">Belum ada aturan port forward di perangkat.</p>}
      {mappings.map((m) => (
        <div key={m.path} className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-subtle py-2 last:border-0">
          <span className="font-mono-num text-sm font-semibold text-ink">
            {dash(m.protocol)} {dash(m.external_port)} → {dash(m.internal_client)}:{dash(m.internal_port)}
          </span>
          <TonePill tone={m.enabled ? "up" : "idle"}>{m.enabled ? "Aktif" : "Nonaktif"}</TonePill>
          <span className="text-xs text-muted">{m.wan}{m.description ? ` · ${String(m.description)}` : ""}</span>
          <span className="ml-auto">
            <Button size="sm" variant="dangerQuiet" disabled={dis}
                    aria-label={`Hapus port forward ${dash(m.protocol)} ${dash(m.external_port)} ke ${dash(m.internal_client)}:${dash(m.internal_port)}`}
                    onClick={() => onDeleteMapping(m.path)}>
              Hapus
            </Button>
          </span>
        </div>
      ))}
      <div className="mt-3 border-t border-subtle pt-3">
        <p className="mb-1 text-xs font-semibold text-muted">Tambah aturan</p>
        <ERow label="Koneksi WAN">
          <ESelect value={wanPath} disabled={dis}
                   onChange={(v) => setForm((s) => ({ ...s, wan_path: v }))}
                   options={wanBases.map((w) => ({ value: w.path, label: w.label }))} />
        </ERow>
        <ERow label="Keterangan"><EText value={form.description} disabled={dis} onChange={(v) => setForm((s) => ({ ...s, description: v }))} /></ERow>
        <ERow label="Port eksternal" error={fieldErrors.external_port}><EText mono type="number" value={form.external_port} disabled={dis} onChange={(v) => setForm((s) => ({ ...s, external_port: v }))} /></ERow>
        <ERow label="IP internal" error={fieldErrors.internal_client}><EText mono value={form.internal_client} disabled={dis} onChange={(v) => setForm((s) => ({ ...s, internal_client: v }))} /></ERow>
        <ERow label="Port internal" error={fieldErrors.internal_port}><EText mono type="number" value={form.internal_port} disabled={dis} onChange={(v) => setForm((s) => ({ ...s, internal_port: v }))} /></ERow>
        <ERow label="Protokol">
          <ESelect value={form.protocol} disabled={dis} onChange={(v) => setForm((s) => ({ ...s, protocol: v }))}
                   options={["TCP", "UDP", "TCP/UDP"].map((v) => ({ value: v, label: v }))} />
        </ERow>
        {/* Galat tidak sah menempel ke isiannya lewat ERow; isian
            wajib yang belum lengkap disebut ringkas di sini. */}
        {!addReady && !dis && !fieldErrors.external_port && !fieldErrors.internal_client && !fieldErrors.internal_port && (
          <p className="mt-2 text-xs text-muted">Isi port eksternal, IP internal, dan port internal untuk menambah aturan.</p>
        )}
        <div className="mt-2 flex justify-end">
          <Button id="tr069-pf-add" size="sm" variant="primary" className="w-full sm:w-auto" busy={busy} disabled={dis || !addReady}
                  onClick={() => onApply("port_forward", {
                    fields: {
                      action: "add", wan_path: wanPath,
                      description: form.description,
                      external_port: Number(form.external_port),
                      internal_client: form.internal_client,
                      internal_port: Number(form.internal_port),
                      protocol: form.protocol,
                    },
                  })}>
            Tambah port forward
          </Button>
        </div>
      </div>
    </AccordionCard>
  );
}

function Tr069Sections({ dev, managed, busy, onRefresh, onApply, onDeleteMapping }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: (paths: string[]) => void;
  onApply: ApplyFn;
  onDeleteMapping: (path: string) => void;
}) {
  const g: NonNullable<DevSummary["general"]> = dev.general ?? ({} as NonNullable<DevSummary["general"]>);
  const ports = dev.lan_ports ?? [];
  const connectedPorts = ports.filter((p) => p.status === "Up").length;
  const hosts = dev.hosts ?? [];
  const survey = dev.site_survey ?? [];
  return (
    <div className="mt-3 flex flex-col gap-2.5">
      <GeneralCard dev={dev} managed={managed} busy={busy}
                   onRefresh={() => onRefresh([PATHS.general])} onApply={onApply} />
      {(dev.ppp ?? []).map((p) => (
        <PppCard key={p.path} ppp={p} managed={managed} busy={busy}
                 onRefresh={() => onRefresh([PATHS.wan])} onApply={onApply} />
      ))}
      <PortForwardCard dev={dev} managed={managed} busy={busy}
                       onRefresh={() => onRefresh([PATHS.wan])} onApply={onApply}
                       onDeleteMapping={onDeleteMapping} />
      {(dev.ip ?? []).map((p) => (
        <IpCard key={p.path} ip={p} managed={managed} busy={busy}
                onRefresh={() => onRefresh([PATHS.wan])} onApply={onApply} />
      ))}
      <LanDhcpCard dev={dev} managed={managed} busy={busy}
                   onRefresh={() => onRefresh([PATHS.lanDhcp])} onApply={onApply} />
      <AccordionCard icon={<PlugsConnected size={16} aria-hidden />} title="LAN Ports"
        summary={`${connectedPorts} dari ${ports.length} port terhubung`}
        onRefresh={() => onRefresh([PATHS.lanPorts])} refreshBusy={busy}>
        {ports.length === 0 && <p className="text-sm text-muted">Port LAN belum terbaca dari perangkat.</p>}
        {ports.map((p) => (
          <LanPortRow key={String(p.index)} port={p} managed={managed} busy={busy} onApply={onApply} />
        ))}
      </AccordionCard>
      <AccordionCard icon={<ChartLine size={16} aria-hidden />} title="LAN Counters"
        summary="Trafik per port LAN" onRefresh={() => onRefresh([PATHS.lanPorts])} refreshBusy={busy}>
        {ports.length === 0 && <p className="text-sm text-muted">Belum ada counter terbaca.</p>}
        {ports.map((p) => (
          <Row key={String(p.index)} label={dash(p.name)}>
            <span className="font-mono-num">
              ↓ {formatBytes(p.counters?.bytes_received)} · ↑ {formatBytes(p.counters?.bytes_sent)}
              {` · paket ${dash(p.counters?.packets_received)}/${dash(p.counters?.packets_sent)}`}
              {` · galat ${dash(p.counters?.errors_received)}/${dash(p.counters?.errors_sent)}`}
            </span>
          </Row>
        ))}
      </AccordionCard>
      {(dev.wlan ?? []).map((w) => (
        <WlanCard key={String(w.index)} wlan={w} managed={managed} busy={busy}
                  onRefresh={() => onRefresh([PATHS.wlan(Number(w.index))])} onApply={onApply} />
      ))}
      <AccordionCard icon={<ChartLine size={16} aria-hidden />} title="WLAN Counters"
        summary="Trafik per SSID" onRefresh={() => onRefresh([PATHS.lan])} refreshBusy={busy}>
        {(dev.wlan ?? []).length === 0 && <p className="text-sm text-muted">Belum ada counter terbaca.</p>}
        {(dev.wlan ?? []).map((w) => (
          <Row key={String(w.index)} label={`SSID ${String(w.index)} · ${dash(w.ssid)}`}>
            <span className="font-mono-num">
              ↓ {formatBytes(w.counters?.bytes_received)} · ↑ {formatBytes(w.counters?.bytes_sent)}
              {` · gagal PSK ${dash(w.counters?.psk_failures)}`}
            </span>
          </Row>
        ))}
      </AccordionCard>
      <AccordionCard icon={<MagnifyingGlass size={16} aria-hidden />} title="Survei WiFi sekitar"
        summary={`${survey.length} jaringan terlihat`} onRefresh={() => onRefresh([PATHS.lan])} refreshBusy={busy}>
        {survey.length === 0 && <p className="text-sm text-muted">Tidak ada hasil survei terbaca dari perangkat.</p>}
        {survey.map((s, i) => (
          <Row key={i} label={dash(s.ssid)}>
            <Segs parts={[`kanal ${dash(s.channel)}`, `sinyal ${dash(s.signal)}`, dash(s.security), dash(s.bssid)]} />
          </Row>
        ))}
      </AccordionCard>
      <AccordionCard icon={<Users size={16} aria-hidden />} title="Hosts"
        summary={`${hosts.length} perangkat di LAN`} onRefresh={() => onRefresh([PATHS.lan])} refreshBusy={busy}>
        {hosts.length === 0 && <p className="text-sm text-muted">Belum ada host terbaca dari perangkat.</p>}
        {hosts.map((h, i) => (
          <Row key={i} label={dash(h.hostname) !== "—" ? dash(h.hostname) : dash(h.ip)}>
            <Segs parts={[dash(h.mac), dash(h.ip), dash(h.interface_type)]} />
          </Row>
        ))}
      </AccordionCard>
      {dev.fh_acl != null ? (
        <FhSecurityCard dev={dev} managed={managed} busy={busy}
                        onRefresh={() => onRefresh([`${IGD}.X_FH_ACL`, PATHS.security])} onApply={onApply} />
      ) : (
        <SecurityCard dev={dev} managed={managed} busy={busy}
                      onRefresh={() => onRefresh([PATHS.security, `${IGD}.X_HW_Security`])} onApply={onApply} />
      )}
      <VoiceCard dev={dev} managed={managed} busy={busy}
                 onRefresh={() => onRefresh([PATHS.voice])} onApply={onApply} />
      <AccordionCard icon={<Info size={16} aria-hidden />} title="Device Log"
        summary="Catatan perangkat" onRefresh={() => onRefresh([PATHS.log])} refreshBusy={busy}>
        {g.device_log ? (
          <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-lg bg-sunken p-3 font-mono-num text-xs text-ink [overflow-wrap:anywhere]">
            {String(g.device_log)}
          </pre>
        ) : (
          <p className="text-sm text-muted">Log perangkat kosong atau belum terbaca.</p>
        )}
      </AccordionCard>
    </div>
  );
}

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
    // Simpan kedua selagi pemasangan sebelumnya masih berjalan menjawab
    // 409 berisi job aktif: tonton job itu dan tutup popup, jangan
    // tampilkan galat mentah "masih pending/running" ke pengguna.
    onError: (e) => {
      if (e instanceof ApiError && e.status === 409 && e.activeJobId) {
        toast.info("Pemasangan profil TR-069 sedang berjalan. Hasilnya diberitahukan di sini, periksa kembali pilihan profil sesudah selesai.");
        onDone(e.activeJobId);
        onClose();
      }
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
      busy={act.isPending}
      error={act.error && !(act.error instanceof ApiError && act.error.status === 409 && act.error.activeJobId) ? act.error.message : null}
      dirty={dirty}
      disabled={!dirty || profiles.isPending || tr069.isPending || profiles.isError || tr069.isError}
      onSubmit={() => act.mutate(value === "disable"
        ? { profile_id: null }
        : { profile_id: Number(value), vlan_mode: mode })}
    >
      <ModalRow label="Profil">
        {profiles.isPending || tr069.isPending ? (
          <p className="text-sm text-muted" role="status">Memuat…</p>
        ) : profiles.isError || tr069.isError ? (
          /* Galat menggantikan select: select berisi Nonaktif saja
             terbaca seperti tidak ada profil, padahal daftarnya
             gagal dimuat. */
          <span className="flex flex-wrap items-center gap-2">
            <span className="text-sm text-down" role="alert">
              {(profiles.error ?? tr069.error)?.message ?? "Daftar profil gagal dimuat."}
            </span>
            <Button size="sm" variant="secondary" aria-label="Coba lagi memuat panel TR-069" onClick={() => { profiles.refetch(); tr069.refetch(); }} busy={profiles.isFetching || tr069.isFetching}>Coba lagi</Button>
          </span>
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
          <span className="font-mono-num break-all text-muted">{chosen?.acs_url ?? "—"}</span></p>
        <p className="text-sm"><span className="font-semibold text-ink">Username:</span>{" "}
          <span className="font-mono-num break-all text-muted">{chosen?.username ?? "—"}</span></p>
      </div>
      <Help>
        Pilih profil, lalu Simpan untuk mendorong konfigurasi TR-069 ke ONU
        lewat CLI OLT. Ubah profil di Settings, TR-069.
      </Help>
    </ModalShell>
  );
}
