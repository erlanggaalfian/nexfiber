import { HardDrives, MagnifyingGlass, Plus, Warning } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, Fragment, useEffect, useRef } from "react";
import { useForm } from "react-hook-form";
import { Link, Navigate, useNavigate } from "react-router";
import * as z from "zod";
import { masterName } from "../../lib/formSchemas";
import { Bar, PageTitle, StatusBadge, fmt1, fmtDateTime, fmtTemp, nf, vendorLabel } from "../../components/data";
import { CheckField, Drawer, Field, MobileCard, TableCard, cardActions, filterInput, focusFirstVisible, input, rowActions } from "../../components/crud";
import { ConfirmShell, PasswordInput } from "../../components/onu/modals/ModalShell";
import { OltSyncProgressRow } from "../../components/OltSyncProgress";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { SegmentedControl } from "../../components/ui/SegmentedControl";
import { api, qs, type Olt, type OltRow } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { shouldAutoFocus } from "../../lib/desktopFocus";

const inRange = (min: number, max: number) =>
  z.string().min(1, "Wajib diisi").refine(
    (v) => /^\d+$/.test(v) && Number(v) >= min && Number(v) <= max, `Angka ${min}-${max}`);
const schema = z.object({
  name: masterName(),
  // Regex saja tidak cukup: "999.1.1.1" lolos regex tapi ditolak backend (IPv4Address).
  host: z.string().min(1, "Wajib diisi").refine(
    (v) => /^(\d{1,3}\.){3}\d{1,3}$/.test(v) && v.split(".").every((o) => Number(o) <= 255),
    "Format IPv4 tidak valid"),
  model: masterName(50),
  cli_protocol: z.enum(["ssh", "telnet"]),
  cli_port: inRange(1, 65535),
  // Boleh kosong saat edit: nama pengguna tersimpan tidak ditampilkan
  // (backend memaskernya), kosong berarti tidak diubah. Saat buat,
  // kewajiban diisi diperiksa pada submit karena skema tidak tahu mode.
  cli_username: z.string().trim().max(100, "Maksimal 100 karakter"),
  cli_password: z.string().max(128, "Maksimal 128 karakter"),
  snmp_port: inRange(1, 65535),
  snmp_version: z.enum(["1", "2c"]),
  snmp_community: z.string().max(128, "Maksimal 128 karakter"),
  snmp_community_rw: z.string().max(128, "Maksimal 128 karakter"),
  max_onu_per_port: inRange(1, 256),
  location: z.string().max(255, "Maksimal 255 karakter"),
  is_active: z.boolean(),
});
type Form = z.infer<typeof schema>;

/** Kredensial tidak pernah dikirim balik, jadi field rahasia selalu mulai kosong (PRD 3.4.8). */
const defaults = (edit: OltRow | null): Form => ({
  name: edit?.name ?? "",
  host: edit?.host ?? "",
  model: edit?.model ?? "C320",
  cli_protocol: (edit?.cli_protocol === "telnet" ? "telnet" : "ssh") as "ssh" | "telnet",
  cli_port: String(edit?.cli_port ?? 22),
  cli_username: "",
  cli_password: "",
  snmp_port: String(edit?.snmp_port ?? 161),
  snmp_version: (edit?.snmp_version === "1" ? "1" : "2c") as "1" | "2c",
  snmp_community: "",
  snmp_community_rw: "",
  max_onu_per_port: String(edit?.max_onu_per_port ?? 128),
  location: edit?.location ?? "",
  is_active: edit?.is_active ?? true,
});

function OltDrawer({ edit, onClose }: { edit: OltRow | null; onClose: () => void }) {
  const { me } = useAuth();
  const qc = useQueryClient();
  const { register, handleSubmit, getValues, watch, setValue, setError, formState } = useForm<Form>({
    resolver: zodResolver(schema),
    mode: "onTouched",
    defaultValues: defaults(edit),
  });
  // Port CLI mengikuti protokol HANYA bila port saat ini masih bernilai
  // default protokol sebelumnya (22 SSH / 23 Telnet). Mengubah protokol
  // setelah operator mengisi port non-standar (mis. SSH di 2222) tidak boleh
  // menimpa angka itu. Heuristik ini tidak bisa membedakan "port 22 yang
  // diisi manual saat SSH" dari default — tapi dalam kasus itu menimpa ke 23
  // saat pindah ke Telnet adalah perilaku yang memang diharapkan.
  const protocol = watch("cli_protocol");
  const prevProtocol = useRef(protocol);
  useEffect(() => {
    if (prevProtocol.current !== protocol) {
      const currentPort = getValues("cli_port");
      const prevDefault = prevProtocol.current === "ssh" ? "22" : "23";
      if (currentPort === prevDefault) {
        setValue("cli_port", protocol === "ssh" ? "22" : "23", { shouldDirty: true });
      }
      prevProtocol.current = protocol;
    }
  }, [protocol]); // eslint-disable-line react-hooks/exhaustive-deps

  const body = (f: Form) => {
    const out: Record<string, unknown> = {
      name: f.name, host: f.host, cli_protocol: f.cli_protocol,
      cli_port: Number(f.cli_port), snmp_port: Number(f.snmp_port), snmp_version: f.snmp_version,
      max_onu_per_port: Number(f.max_onu_per_port),
      location: f.location || null,
    };
    // Nama pengguna CLI hanya dikirim bila diisi: daftar OLT kini
    // memaskernya, jadi nilai daftar tidak boleh menjadi isian awal.
    if (f.cli_username.trim()) out.cli_username = f.cli_username.trim();
    // Model menentukan driver per model dan bisa dikoreksi saat
    // edit (backend memvalidasi pasangan vendor/model seperti
    // buat, lalu sinkron ulang dengan driver yang benar).
    out.model = f.model;
    // Rahasia hanya dikirim bila diisi; kosong saat edit = kredensial lama dipertahankan.
    for (const k of ["cli_password", "snmp_community", "snmp_community_rw"] as const) {
      if (f[k]) out[k] = f[k];
    }
    // Aktif hanya dikirim saat edit (OLT baru selalu aktif); menonaktifkan menghentikan
    // sinkron, mengaktifkan kembali memulai ulang rantai sinkron di backend.
    if (edit) out.is_active = f.is_active;
    return out;
  };

  const save = useMutation({
    mutationFn: (f: Form) =>
      edit
        ? api<Olt>(`/api/olts/${edit.id}`, { method: "PATCH", json: body(f) })
        : api<Olt>("/api/olts", { method: "POST", json: body(f) }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["olts"] });
      onClose();
    },
  });

  const test = useMutation({
    mutationFn: () => {
      const f = getValues();
      return api<{ success: boolean; message: string }>("/api/olts/test", {
        method: "POST",
        json: { host: f.host, snmp_community: f.snmp_community, snmp_port: Number(f.snmp_port), snmp_version: f.snmp_version },
      });
    },
  });

  // Community SNMP: otomatis dibaca dari konfigurasi perangkat lewat
  // CLI (SSH/Telnet) atau diisi manual. Otomatis adalah bawaan saat
  // buat OLT; manual tetap tersedia bila CLI tidak terjangkau atau
  // community perangkat terenkripsi.
  const [communityMode, setCommunityMode] = useState<"auto" | "manual">(edit ? "manual" : "auto");
  const [probeNote, setProbeNote] = useState<string | null>(null);
  const probe = useMutation({
    mutationFn: () => {
      const f = getValues();
      return api<{ community: string; community_rw: string | null; created: boolean; verified: boolean; verified_rw: boolean | null }>("/api/olts/probe-snmp-community", {
        method: "POST",
        json: {
          host: f.host, vendor: "zte", model: f.model,
          cli_protocol: f.cli_protocol, cli_port: Number(f.cli_port),
          cli_username: f.cli_username, cli_password: f.cli_password,
          snmp_port: Number(f.snmp_port), snmp_version: f.snmp_version,
        },
      });
    },
    onSuccess: (r) => {
      setValue("snmp_community", r.community, { shouldValidate: true, shouldDirty: true });
      if (r.community_rw) {
        setValue("snmp_community_rw", r.community_rw, { shouldValidate: true, shouldDirty: true });
      }
      setProbeNote(r.created
        ? (r.verified
          ? "Community belum ada di perangkat, dibuat otomatis dan SNMP menjawab."
          : "Community dibuat otomatis di perangkat, tetapi SNMP belum menjawab; periksa ACL SNMP perangkat.")
        : (!r.verified
          ? "Community terbaca dari perangkat, tetapi SNMP belum menjawab; periksa ACL SNMP perangkat."
          : (r.community_rw
            ? (r.verified_rw === false
              ? "Community baca terbaca dan SNMP menjawab; community tulis terbaca tetapi belum terverifikasi menjawab."
              : "Community baca dan tulis terbaca dari perangkat dan SNMP menjawab untuk keduanya.")
            : "Community baca terbaca dari perangkat dan SNMP menjawab.")));
    },
  });

  /* Isian galat manual (setError) tidak punya ref RHF untuk isian
     kata sandi kustom, jadi fokus RHF tidak sampai ke sana: fokuskan
     isian pertama di dalam pembungkus yang ditandai galat oleh Field
     (data-field-invalid), urutan DOM sama dengan urutan isian. */
  const focusFirstInvalid = () => {
    requestAnimationFrame(() => {
      document.querySelector<HTMLElement>('[data-field-invalid="true"] input, [data-field-invalid="true"] select')?.focus();
    });
  };

  return (
    <Drawer
      title={edit ? `Ubah ${edit.name}` : "Tambah OLT"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={edit ? !formState.isDirty : false}
      onSubmit={handleSubmit(async (f) => {
        // Secret wajib saat create (backend min 1), opsional saat edit
        // (kosong = kredensial lama dipertahankan) — Zod tidak tahu mode edit.
        if (!edit && !f.cli_username.trim()) {
          setError("cli_username", { message: "Wajib diisi" }); focusFirstInvalid(); return;
        }
        if (!edit && !f.cli_password) {
          setError("cli_password", { message: "Wajib diisi" }); focusFirstInvalid(); return;
        }
        if (!edit && communityMode === "auto" && !f.snmp_community) {
          // Simpan dalam mode otomatis: deteksi dulu dari perangkat,
          // gagal deteksi menghentikan simpan dengan sebabnya tampil
          // di panel community (operator bisa beralih manual).
          try {
            const r = await probe.mutateAsync();
            f = { ...f, snmp_community: r.community, snmp_community_rw: r.community_rw ?? f.snmp_community_rw };
          } catch {
            return;
          }
        }
        if (!edit && !f.snmp_community) {
          setError("snmp_community", { message: "Wajib diisi" }); focusFirstInvalid(); return;
        }
        save.mutate(f);
      })}
      busy={save.isPending || probe.isPending}
      error={save.error?.message}
    >
      <Field label="Nama" required error={formState.errors.name?.message}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" placeholder="Contoh: WNG" {...register("name")} />
      </Field>
      <Field label="Lokasi" error={formState.errors.location?.message}>
        <input className={input} autoComplete="off" placeholder="Contoh: Wonogiri" {...register("location")} />
      </Field>
      {edit && (
        <CheckField label="Aktif (sinkron berjalan)">
          <input type="checkbox" className="size-4 shrink-0 accent-brand" {...register("is_active")} />
        </CheckField>
      )}
      <Field label="Alamat IP" required error={formState.errors.host?.message}>
        <input className={`${input} font-mono-num`} autoComplete="off" placeholder="Contoh: 192.168.1.2" {...register("host")} />
      </Field>
      {/* Enam isian berpasangan dua kolom: Port CLI tidak lagi sendirian
          separuh lebar dengan sel kosong di sebelahnya. */}
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        <Field label="Tipe OLT" required error={formState.errors.model?.message}
               hint={edit ? "Tipe tidak bisa diubah sesudah OLT dibuat." : undefined}>
          {/* Pilihan, bukan ketik bebas: model menentukan driver di
              backend, salah ketik ("c300") menolak OLT sebagai belum
              didukung. C300 dan C320 satu driver (perintah dan OID
              sama). Model tidak diubah sesudah OLT dibuat. */}
          <select className={input} {...register("model")}>
            <option value="C320">ZTE C320</option>
            <option value="C300">ZTE C300</option>
          </select>
        </Field>
        <Field label="Maks ONU per port" required error={formState.errors.max_onu_per_port?.message}>
          <input className={`${input} font-mono-num`} type="number" min={1} max={256} {...register("max_onu_per_port")} />
        </Field>
        <Field label="Protokol CLI">
          <select className={input} {...register("cli_protocol")}>
            <option value="ssh">SSH</option>
            <option value="telnet">Telnet</option>
          </select>
        </Field>
        <Field label="Port CLI" required error={formState.errors.cli_port?.message}>
          <input className={`${input} font-mono-num`} type="number" min={1} max={65535} {...register("cli_port")} />
        </Field>
        <Field label="Port SNMP" required error={formState.errors.snmp_port?.message}>
          <input className={`${input} font-mono-num`} type="number" min={1} max={65535} {...register("snmp_port")} />
        </Field>
        <Field label="Versi SNMP">
          <select className={input} {...register("snmp_version")}>
            <option value="2c">v2c</option>
            <option value="1">v1</option>
          </select>
        </Field>
      </div>
      {watch("cli_protocol") === "telnet" && (
        <p className="mb-3 flex items-start gap-1.5 text-xs text-warn" role="status">
          <Warning size={13} aria-hidden className="mt-0.5 shrink-0" />
          <span>Telnet mengirim kredensial CLI tanpa enkripsi (plaintext). Pakai hanya
          di jaringan lokal tepercaya; bila memungkinkan, pakai SSH.</span>
        </p>
      )}
      <Field label={edit ? "Nama pengguna CLI (kosong = tidak diubah)" : "Nama pengguna CLI"} required={!edit} error={formState.errors.cli_username?.message}>
        <input className={input} autoComplete="off" placeholder={edit ? "Tersimpan, tidak ditampilkan" : "Contoh: admin"} {...register("cli_username")} />
      </Field>
      {/* shouldDirty wajib pada setValue kata sandi: tanpa itu RHF tidak
          menandai form kotor, Simpan tetap mati dan guard buang perubahan
          tidak menyala walau kata sandi baru sudah diketik. */}
      <Field label={edit ? "Kata sandi CLI (kosong = tidak diubah)" : "Kata sandi CLI"}
             required={!edit} error={formState.errors.cli_password?.message}>
        <PasswordInput label="Kata sandi CLI" value={watch("cli_password") ?? ""}
                       onChange={(v) => setValue("cli_password", v, { shouldValidate: true, shouldDirty: true })} />
      </Field>
      <div className="mb-3.5">
        <p className="mb-1.5 text-sm font-semibold text-ink">Community SNMP</p>
        <SegmentedControl
          label="Cara mengisi community SNMP"
          value={communityMode}
          onChange={(m) => { setCommunityMode(m); setProbeNote(null); }}
          options={[
            { value: "auto", label: "Otomatis dari perangkat" },
            { value: "manual", label: "Isi manual" },
          ]}
        />
        {communityMode === "auto" && (
          <div className="mt-2">
            <p className="text-sm text-muted">
              Community dibaca dari konfigurasi perangkat lewat CLI {watch("cli_protocol") === "telnet" ? "Telnet" : "SSH"}; bila belum ada, dibuat otomatis di perangkat.
              {edit
                ? " Isi kata sandi CLI di atas lalu tekan Deteksi untuk membaca ulang; Simpan tidak mendeteksi ulang."
                : " Deteksi berjalan saat Simpan, atau sekarang:"}
            </p>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              {/* Terhalang, bukan mati diam: klik dengan isian kurang
                  menandai isian yang kurang sebagai galat dan
                  memindahkan fokus ke isian pertama yang kurang
                  (pola Baca dari OLT Speed Profile); petunjuk di
                  bawah tetap tampil sebelum klik pertama. */}
              <Button blocked={!watch("host") || !watch("cli_username") || !watch("cli_password")}
                      disabled={probe.isPending} busy={probe.isPending}
                      onClick={() => {
                        const f = getValues();
                        const missing = [
                          !f.host.trim() ? "host" : null,
                          !f.cli_username.trim() ? "cli_username" : null,
                          !f.cli_password ? "cli_password" : null,
                        ].filter((k): k is "host" | "cli_username" | "cli_password" => k !== null);
                        if (missing.length > 0) {
                          missing.forEach((k) => setError(k, { message: "Wajib diisi untuk deteksi" }));
                          focusFirstInvalid();
                          return;
                        }
                        probe.mutate();
                      }}>
                {probe.isPending ? "Mendeteksi…" : "Deteksi dari perangkat"}
              </Button>
              {probeNote && <span className="text-sm text-up" role="status">{probeNote}</span>}
            </div>
            {/* Tombol Deteksi terhalang tanpa sebab terbaca macet:
                sebutkan isian yang masih kurang, sama seperti
                petunjuk Cek koneksi di bawah. */}
            {!probe.isPending && (!watch("host") || !watch("cli_username") || !watch("cli_password")) && (
              <p className="mt-2 text-xs text-muted">Isi alamat IP, nama pengguna, dan kata sandi CLI untuk mendeteksi.</p>
            )}
            {probe.isError && (
              <p className="mt-2 text-sm text-down" role="alert">{probe.error.message} Periksa alamat IP dan kredensial CLI, atau beralih ke Isi manual.</p>
            )}
          </div>
        )}
      </div>
      {/* Mode otomatis: isian ini menampung hasil deteksi, bukan isian
          wajib manual. Bintang wajib dan label "(hasil deteksi)"
          mengikuti mode supaya operator tidak disuruh mengisi manual
          padahal deteksi berjalan saat Simpan (tangkapan putaran 58).
          Sesudah deteksi operator tetap boleh mengoreksi nilainya. */}
      <Field label={edit ? "Community SNMP (baca) (kosong = tetap)" : communityMode === "auto" ? "Community SNMP (baca) (hasil deteksi)" : "Community SNMP (baca)"}
             required={!edit && communityMode === "manual"} error={formState.errors.snmp_community?.message}>
        <PasswordInput label="Community SNMP (baca)" value={watch("snmp_community") ?? ""}
                       placeholder={communityMode === "auto" ? (edit ? "Terisi sesudah Deteksi" : "Terisi saat Simpan atau Deteksi") : undefined}
                       onChange={(v) => setValue("snmp_community", v, { shouldValidate: true, shouldDirty: true })} />
      </Field>
      <Field label={edit ? "Community SNMP (tulis) (kosong = tetap)" : "Community SNMP (tulis)"}
             error={formState.errors.snmp_community_rw?.message}>
        <PasswordInput label="Community SNMP (tulis)" value={watch("snmp_community_rw") ?? ""}
                       placeholder={communityMode === "auto" ? (edit ? "Terisi sesudah Deteksi" : "Terisi saat Simpan atau Deteksi") : undefined}
                       onChange={(v) => setValue("snmp_community_rw", v, { shouldValidate: true, shouldDirty: true })} />
      </Field>
      {/* Pemilik utama hanya ditampilkan sebagai teks statis, bukan field yang
          bisa diedit. Akses OLT per user diatur Superadmin di
          Settings > User Management (checklist OLT), satu tempat untuk olt_access. */}
      <div className="mb-3.5">
        {/* Label mengikuti gaya label Field (13px semibold tinta, jarak
            6px ke nilai), sama dengan label isian lain di dialog ini. */}
        <p className="mb-1.5 text-sm font-semibold text-ink">Pemilik utama</p>
        <p className="text-sm text-ink">{edit ? edit.owner_name : me.full_name}</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {/* Terhalang, bukan mati diam: klik tanpa community menandai
            isian community dengan sebabnya (pola Deteksi di atas). */}
        <Button blocked={!watch("snmp_community")} disabled={test.isPending} busy={test.isPending}
                onClick={() => {
                  if (!getValues("snmp_community")) {
                    setError("snmp_community", { message: communityMode === "auto" ? "Deteksi community dulu untuk cek koneksi." : "Isi community SNMP (baca) untuk cek koneksi." });
                    focusFirstInvalid();
                    return;
                  }
                  test.mutate();
                }}>
          {test.isPending ? "Mengecek…" : "Cek koneksi"}
        </Button>
        {!watch("snmp_community") && (
          <span className="text-muted">{communityMode === "auto" ? "Deteksi community dulu untuk cek koneksi" : "Isi community SNMP (baca) untuk cek koneksi"}</span>
        )}
        {test.data && (
          <span className={test.data.success ? "text-up" : "text-down"} role={test.data.success ? "status" : "alert"}>{test.data.message}</span>
        )}
        {test.isError && <span className="text-down" role="alert">{test.error.message}</span>}
      </div>
    </Drawer>
  );
}

/** Hapus: diblok bila masih ada ONU kecuali nama OLT diketik ulang (PRD 3.4.8). */
function DeleteDialog({ olt, onClose }: { olt: OltRow; onClose: () => void }) {
  const qc = useQueryClient();
  const [typed, setTyped] = useState("");
  const needsName = olt.onu_count > 0;
  const del = useMutation({
    mutationFn: () =>
      api<void>(`/api/olts/${olt.id}${qs({ confirm_name: needsName ? typed : undefined })}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["olts"] });
      onClose();
      /* Baris terhapus membawa tombol Hapusnya: fokus ke Tambah OLT. */
      requestAnimationFrame(() => focusFirstVisible("[data-add-olt]"));
    },
  });
  return (
    <ConfirmShell
      title={`Hapus ${olt.name}?`}
      body={needsName
        ? `${nf.format(olt.onu_count)} ONU ikut dinonaktifkan di aplikasi; perangkat tidak disentuh.`
        : "OLT dihapus dari aplikasi; perangkat tidak disentuh."}
      action="Hapus" dirty={needsName && typed !== ""}
      onConfirm={() => del.mutate()}
      onClose={onClose}
      error={del.isError ? del.error.message : undefined}
      busy={del.isPending}
      disabled={needsName && typed !== olt.name}
      disabledReason={needsName && typed !== olt.name ? `Ketik persis "${olt.name}" untuk mengaktifkan tombol Hapus.` : undefined}
    >
      {needsName && (
        <div className="mt-3">
          {/* Tombol Hapus mati sampai nama sama persis: sebabnya
              dinyatakan di isian, bukan dibiarkan operator menebak
              kenapa tombolnya tidak bisa diklik. */}
          <Field label="Ketik nama OLT" required
                 hint={typed === "" ? `Ketik persis "${olt.name}" untuk mengaktifkan tombol Hapus.` : undefined}
                 error={typed !== "" && typed !== olt.name ? "Nama belum sama persis dengan nama OLT." : undefined}>
            <input
              className={`${input} font-mono-num`}
              autoFocus={shouldAutoFocus()}
              autoComplete="off"
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
            />
          </Field>
        </div>
      )}
    </ConfirmShell>
  );
}

export function OltManagement() {
  const { me } = useAuth();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [q, setQ] = useState("");
  // Kotak cari controlled + debounce 300ms seperti Configured:
  // pencarian menyaring di server, tiap ketikan tanpa debounce
  // adalah satu permintaan API.
  const [searchText, setSearchText] = useState(q);
  useEffect(() => { setSearchText(q); }, [q]);
  useEffect(() => {
    if (searchText === q) return;
    const t = setTimeout(() => setQ(searchText), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchText]);
  const [drawer, setDrawer] = useState<{ edit: OltRow | null } | null>(null);
  const [remove, setRemove] = useState<OltRow | null>(null);
  const isSuper = me.role === "superadmin";
  const allowed = me.role !== "user";
  const olts = useQuery({
    queryKey: ["olts", "rows", q.trim()],
    queryFn: () => api<OltRow[]>(`/api/olts/rows${qs({ search: q.trim() })}`),
    enabled: allowed,
  });
  // Cek koneksi per baris = job ke worker (DESIGN 13: aksi ke OLT tidak pernah sinkron).
  // Target baris yang diklik disimpan supaya label tombolnya saja yang berubah
  // menjadi "Mengecek…" — tombol baris lain tetap mati selama mutasi bersama
  // berjalan (mencegah dua job bersamaan), tapi tidak lagi mati tanpa penjelasan.
  const [recheckTarget, setRecheckTarget] = useState<number | null>(null);
  const recheck = useMutation({
    mutationFn: (olt: OltRow) => api<{ job_id: number }>(`/api/olts/${olt.id}/test`, { method: "POST" }),
    onSuccess: () => { setRecheckTarget(null); qc.invalidateQueries({ queryKey: ["olts"] }); },
    onError: () => setRecheckTarget(null),
  });
  const recheckLabel = (o: OltRow) =>
    recheckTarget === o.id && recheck.isPending ? "Mengecek…" : "Cek koneksi";
  // Lebar persen total 100 seperti tabel lain (audit 2026-12-03): layout
  // auto membuat kolom renggang mengikuti isi terpanjang. Pemilik hanya
  // untuk superadmin, jadi lebar Nama OLT menyesuaikan.
  const columns = [
    { label: "Nama OLT", className: isSuper ? "w-[8%]" : "w-[10%]" },
    { label: "Alamat IP", className: isSuper ? "w-[10%] text-right" : "w-[11%] text-right" },
    { label: "Tipe", className: isSuper ? "hidden w-[9%] xl:table-cell" : "hidden w-[10%] xl:table-cell" },
    ...(isSuper ? [{ label: "Pemilik", className: "w-[9%]" }] : []),
    /* Status 11/12%: kepala "STATUS KONEKSI" satu baris (9% lama
       membungkusnya dua baris, tangkapan 1840); ruangnya dari Aksi. */
    { label: "Status koneksi", className: isSuper ? "w-[11%] text-center whitespace-nowrap" : "w-[12%] text-center whitespace-nowrap" },
    /* ONU online 14/16%: bar + "1883/2056" + "24 LOS" butuh ±168px;
       hitungan 4 digit pada 13% lama meluber keluar sel fixed-layout
       (probe putaran 63). Satu persen diambil dari Aksi; segmen LOS
       tetap bisa turun baris (flex-wrap di sel) pada lebar lg sempit
       alih-alih terpotong. */
    { label: "ONU online", className: isSuper ? "w-[14%] text-right" : "w-[16%] text-right" },
    { label: "Suhu", className: isSuper ? "hidden w-[6%] text-right xl:table-cell" : "hidden w-[7%] text-right xl:table-cell" },
    // Sinkron 12/13%: tanggal "04 Des 26, 13:56" nowrap butuh ±155px;
    // 10% lama membungkusnya jadi dua baris (tangkapan 1350).
    { label: "Sinkron terakhir", className: isSuper ? "w-[12%] text-right" : "w-[13%] text-right" },
    // Aksi 21% menampung tiga tombol teks sebaris (Ubah, Cek koneksi,
    // Hapus, sekitar 210px termasuk bantalan sel pada tangkapan
    // putaran 63); satu persennya pindah ke ONU online. Tipe dan Suhu
    // tampil mulai xl; di bawah itu ruangnya untuk bar ONU online dan
    // Aksi, nilainya tetap ada di kartu di bawah lg dan di Detail OLT.
    { label: "Aksi", className: "w-[21%] text-right" },
  ];
  const connected = (olts.data ?? []).filter((o) => o.status === "online").length;

  // Daftar OLT terpaginasi 20 per halaman seperti daftar settings
  // lain; hitungan terdaftar/terhubung di judul tetap dari daftar
  // penuh hasil pencarian, bukan dari halaman ini.
  const PAGE_SIZE = 20;
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [q]);
  const allRows = olts.data ?? [];
  const pages = Math.max(1, Math.ceil(allRows.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = allRows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

  // Peran User tidak punya halaman ini (PRD 3.7); backend juga menolak 403.
  if (!allowed) return <Navigate to="/" replace />;

  const addButton = (
    <Button variant="fiber" data-add-olt onClick={() => setDrawer({ edit: null })}><Plus size={14} aria-hidden /> Tambah OLT</Button>
  );
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. Pencarian aktif bukan
   * keadaan kosong sungguhan: teks kosong menyatakan tidak ada yang
   * cocok dan tombol judul tetap tampil. */
  const searching = q.trim() !== "";
  const isEmpty = olts.isSuccess && (olts.data ?? []).length === 0 && !searching;

  return (
    <>
      <PageTitle title="OLT Management" icon={<HardDrives size={16} aria-hidden />}>
        {!isEmpty && addButton}
      </PageTitle>
      <p className="mb-4 text-sm text-secondary">
        {olts.isSuccess
          ? searching
            ? `${(olts.data ?? []).length} OLT cocok dengan pencarian.`
            : `${nf.format((olts.data ?? []).length)} OLT terdaftar · ${nf.format(connected)} terhubung · ${nf.format((olts.data ?? []).length - connected)} tidak terhubung`
          : "OLT yang terhubung ke aplikasi, beserta status koneksi dan sinkronisasi terakhir."}
      </p>

      <div className="mb-5 flex flex-wrap gap-3">
        <span className="relative w-full sm:w-72">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input
            type="search"
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
            placeholder="Cari nama, IP, tipe…"
            aria-label="Cari nama, IP, tipe"
            className={`${filterInput} w-full pl-9`}
          />
        </span>
      </div>

      <TableCard
        caption="Daftar OLT"
        card={(o: OltRow) => (
          <MobileCard key={o.id} onClick={() => navigate(`/olt/${o.id}`)} ariaLabel={`Detail OLT ${o.name}`}>
            {/* Kartu sentuhan tidak punya hover: teks terpotong titik-titik
                tidak bisa dipulihkan, jadi nama dan galat membungkus
                dua baris alih-alih truncate satu baris. */}
            <div className="flex items-start justify-between gap-2">
              <span className="min-w-0 font-semibold break-words text-ink">{o.name}</span>
              <StatusBadge status={o.status} withLabel />
            </div>
            <p className="mt-1.5 font-mono-num text-xs break-all text-muted">{o.host} · {vendorLabel(o.vendor)} {o.model}</p>
            {/* Segmen meta utuh pola kartu SpeedProfile/VPN/PON: flex
                wrap dengan pemisah menempel pada segmen berikutnya,
                bungkus baris hanya jatuh di antara segmen. Bentuk
                inline {" "} lama satu-satunya yang menyimpang dari
                pola bersama itu (putaran 58). */}
            <p className="mt-1 flex flex-wrap gap-x-1.5 font-mono-num text-xs text-muted">
              {o.status !== "online"
                ? <><span className="whitespace-nowrap">—/{nf.format(o.onu_count)}</span><span className="whitespace-nowrap">· status belum diketahui</span><span className="whitespace-nowrap">· {fmtDateTime(o.last_sync_at)}</span></>
                : <><span className="whitespace-nowrap">{nf.format(o.onu_online)}/{nf.format(o.onu_count)} online</span>{o.onu_los > 0 ? <span className="whitespace-nowrap">· {nf.format(o.onu_los)} LOS</span> : null}{o.temperature_c !== null ? <span className="whitespace-nowrap">· {fmtTemp(o.temperature_c)}</span> : null}<span className="whitespace-nowrap">· {fmtDateTime(o.last_sync_at)}</span></>}
            </p>
            {o.last_error && <p className="mt-1 text-xs break-words text-muted">{o.last_error}</p>}
            <div className={cardActions} onClick={(e) => e.stopPropagation()}>
              <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah ${o.name}`} onClick={() => setDrawer({ edit: o })}>Ubah</Button>
              <Button size="sm" variant="secondary" className="w-full" aria-label={`Cek koneksi ${o.name}`} onClick={() => { setRecheckTarget(o.id); recheck.mutate(o); }} disabled={recheck.isPending} busy={recheck.isPending && recheckTarget === o.id}>{recheckLabel(o)}</Button>
              <Button size="sm" variant="danger" className="col-span-2 w-full" aria-label={`Hapus ${o.name}`} onClick={() => setRemove(o)}>Hapus</Button>
            </div>
          </MobileCard>
        )}
        query={{ ...olts, data: pageRows }}
        columns={columns}
        empty={searching ? "Tidak ada OLT yang cocok dengan pencarian." : "Belum ada OLT."}
        emptyIcon={searching ? <MagnifyingGlass size={22} aria-hidden /> : <HardDrives size={22} aria-hidden />}
        emptyAction={searching
          ? <Button size="sm" onClick={() => { setQ(""); requestAnimationFrame(() => focusFirstVisible('main input[type="search"]')); }}>Hapus pencarian</Button>
          : addButton}
        loadingText="Memuat OLT…"
        row={(o: OltRow) => (
          <Fragment key={o.id}>
          <tr className="cursor-pointer" data-kb-row onClick={() => navigate(`/olt/${o.id}`)}>
            <td className="font-semibold break-words">
              {/* Area klik diperluas ke bantalan sel (-my/py) seperti tautan
                  nama di tabel TR-069: teks 18px saja terlalu kecil untuk
                  target klik/fokus, baris tidak ikut meninggi. */}
              <Link to={`/olt/${o.id}`} className="-my-2.5 inline-flex items-center py-2.5 text-brand-text hover:underline" onClick={(e) => e.stopPropagation()}>{o.name}</Link>
            </td>
            <td className="font-mono-num text-right">{o.host}</td>
            <td className="hidden xl:table-cell">{vendorLabel(o.vendor)} {o.model}</td>
            {isSuper && <td>{o.owner_name}</td>}
            <td className="text-center">
              <StatusBadge status={o.status} withLabel />
              {o.last_error && <span className="mx-auto mt-1 block max-w-56 truncate text-xs text-muted" title={o.last_error}>{o.last_error}</span>}
            </td>
            <td className="text-right">
              {o.status !== "online" ? (
                <span className="font-mono-num text-muted">—/{nf.format(o.onu_count)}</span>
              ) : (
                /* flex-wrap: pada lebar lg sempit segmen LOS turun ke
                   baris kedua rata kanan, bukan meluber keluar sel
                   fixed-layout (probe putaran 63: "1883/2056 24 LOS"
                   terpotong). Judul sel menyebut persennya, angka yang
                   tidak muat disebut di sel tanpa memadatkannya. */
                <span className="flex flex-wrap items-center justify-end gap-x-2 gap-y-0.5 font-mono-num"
                      title={`${nf.format(o.onu_online)} dari ${nf.format(o.onu_count)} ONU online${o.onu_count > 0 ? ` (${fmt1((o.onu_online / o.onu_count) * 100)}%)` : ""}${o.onu_los > 0 ? ` · ${nf.format(o.onu_los)} LOS` : ""}`}>
                  <Bar pct={o.onu_count > 0 ? (o.onu_online / o.onu_count) * 100 : 0} tone="bg-signal-good" className="w-9 shrink-0" />
                  <span className="whitespace-nowrap">{nf.format(o.onu_online)}/{nf.format(o.onu_count)}</span>
                  {/* Persen online hanya di title sel: salinannya sr-only
                      supaya pembaca layar mendengarnya tanpa menambah
                      angka terlihat di sel yang sempit. */}
                  {o.onu_count > 0 && <span className="sr-only">{fmt1((o.onu_online / o.onu_count) * 100)}% online</span>}
                  {o.onu_los > 0 ? <span className="shrink-0 font-semibold whitespace-nowrap text-down">{nf.format(o.onu_los)} LOS</span> : null}
                </span>
              )}
            </td>
            <td className="hidden font-mono-num text-right xl:table-cell">{fmtTemp(o.temperature_c)}</td>
            <td className="font-mono-num whitespace-nowrap text-right">{fmtDateTime(o.last_sync_at)}</td>
            <td className="text-right">
              {/* Tanpa tautan "Detail OLT" terpisah: nama OLT dan klik
                  baris sudah membuka detail yang sama. */}
              <div className={rowActions} onClick={(e) => e.stopPropagation()}>
                <Button size="sm" variant="quiet" aria-label={`Ubah ${o.name}`} onClick={() => setDrawer({ edit: o })}>Ubah</Button>
                <Button size="sm" variant="quiet" aria-label={`Cek koneksi ${o.name}`} onClick={() => { setRecheckTarget(o.id); recheck.mutate(o); }} disabled={recheck.isPending} busy={recheck.isPending && recheckTarget === o.id}>
                  {recheckLabel(o)}
                </Button>
                <Button size="sm" variant="dangerQuiet" aria-label={`Hapus ${o.name}`} onClick={() => setRemove(o)}>Hapus</Button>
              </div>
            </td>
          </tr>
          {/* Progres sinkron otomatis: baris ini hilang sendiri kalau tidak ada yang jalan. */}
          <OltSyncProgressRow oltId={o.id} colSpan={columns.length} />
          </Fragment>
        )}
      />

      {pages > 1 && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={allRows.length} unit="OLT">
          <Pagination page={safePage} pages={pages} onPage={setPage} label="Paginasi daftar OLT" />
        </PageFooter>
      )}

      {recheck.isError && (
        <p className="mt-3 text-sm text-down" role="alert">Cek koneksi gagal: {recheck.error.message}</p>
      )}
      {drawer && <OltDrawer edit={drawer.edit} onClose={() => setDrawer(null)} />}
      {remove && <DeleteDialog olt={remove} onClose={() => setRemove(null)} />}
    </>
  );
}
