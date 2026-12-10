import { HardDrives, MagnifyingGlass, Plus } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, Fragment, useEffect, useRef } from "react";
import { useForm, type Resolver } from "react-hook-form";
import { Link, Navigate, useNavigate } from "react-router";
import * as z from "zod";
import { masterName } from "../../lib/formSchemas";
import { Bar, NoticeBanner, PageTitle, PairedTime, TempValue, dashSr, fmt1, fmtAgo, fmtDateTime, nf, orDashSr, pluralUnit, vendorLabel } from "../../components/data";
/* Status koneksi OLT memakai kapsul ui/StatusBadge yang sama dengan
   Daftar OLT Dashboard: bentuk teks polos data.tsx lama membuat status
   OLT yang sama terbaca dua bahasa antarhalaman (putaran 138). */
import { ActivePill, StatusBadge } from "../../components/ui/StatusBadge";
import { CheckField, Drawer, Field, MetaSegments, MobileCard, MobileCardHead, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, checkboxClass, focusFirstVisible, formGrid2, input, monoInput, wrapCenterRow, monoNowrap, toolbarRowCenter, monoRight, mutedText, mutedTextXs, strongBreak, titleSm, errorText, hoverTransition } from "../../components/crud";
import { ConfirmShell, Help, PasswordInput } from "../../components/onu/modals/ModalShell";
import { OltSyncProgressRow } from "../../components/OltSyncProgress";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { SegmentedControl } from "../../components/ui/SegmentedControl";
import { api, qs, type Olt, type OltRow } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { shouldAutoFocus } from "../../lib/desktopFocus";

const inRange = (min: number, max: number) =>
  z.string().min(1, "Required").refine(
    (v) => /^\d+$/.test(v) && Number(v) >= min && Number(v) <= max, `Enter a number from ${min} to ${max}`);
/* Host OLT cerminan normalize_ipv4 backend: oktet kanonis tanpa nol
   di depan (IPv4Address menolaknya), bukan 0.0.0.0, dan bukan
   multicast/reserved (oktet pertama 224 ke atas). Cek lama hanya
   menilai tiap oktet <= 255 sehingga 0.0.0.0, 224.0.0.5, dan
   192.168.001.1 lolos lalu ditolak 422 umum (putaran 266). */
const isOltHost = (v: string) => {
  const parts = v.split(".");
  return parts.length === 4
    && parts.every((o) => /^(0|[1-9]\d{0,2})$/.test(o) && Number(o) <= 255)
    && v !== "0.0.0.0" && Number(parts[0]) < 224;
};
/* Host warisan bukan IPv4 (kolom INET bisa memuat IPv6 lama)
   diterima persis selama tidak berubah: edit nama saja pada
   OLT seperti itu lama terkunci validasi host padahal backend
   hanya menilai host bila dikirim (putaran 272). */
const schema = z.object({
  name: masterName(),
  host: z.string().min(1, "Required").refine(isOltHost, "Enter a valid unicast IPv4 address"),
  model: masterName(50),
  cli_protocol: z.enum(["ssh", "telnet"]),
  cli_port: inRange(1, 65535),
  // Boleh kosong saat edit: username tersimpan tidak ditampilkan
  // (backend memaskernya), kosong berarti tidak diubah. Saat buat,
  // kewajiban diisi diperiksa pada submit karena skema tidak tahu mode.
  // Spasi di tengah ditolak backend (_cli_username): token ber-spasi
  // tersimpan lalu setiap login CLI gagal menyesatkan (putaran 266).
  /* Batas 100 dinilai pada nilai mentah seperti max_length
     skema backend: trim().max(100) lama meloloskan nilai 101+
     karakter ber-spasi tepi menjadi 422 umum (putaran 274,
     pola masterName). Kontrol dinilai mentah (clean_name),
     spasi tengah dinilai sesudah strip (_cli_username). */
  cli_username: z.string().max(100, "Maximum 100 characters")
    .refine((v) => !/[\u0000-\u001f\u007f]/.test(v), "CLI username must not contain control characters")
    .trim()
    .refine((v) => !/\s/.test(v), "CLI username must not contain spaces"),
  /* Batas backend: password CLI 1024, community 255 sesudah
     strip. Batas 128 lama menolak kredensial sah yang backend
     terima, termasuk community hasil deteksi di atas 128
     karakter (putaran 270). Password spasi-saja ditolak
     backend sebagai kosong di kedua mode; community dinilai
     clean_community (tanpa kontrol, spasi tepi dibuang
     backend sehingga nilai ber-spasi tepi tersimpan berbeda
     dari ketikan, spasi di tengah tetap sah). */
  cli_password: z.string().max(1024, "Maximum 1024 characters")
    .refine((v) => v === "" || v.trim() !== "", "Must not be only spaces"),
  snmp_port: inRange(1, 65535),
  snmp_version: z.enum(["1", "2c"]),
  snmp_community: z.string().max(255, "Maximum 255 characters")
    .refine((v) => v === "" || (v.trim() !== "" && v === v.trim() && !/[\u0000-\u001f\u007f]/.test(v)),
      "Must not contain control characters or leading/trailing spaces"),
  snmp_community_rw: z.string().max(255, "Maximum 255 characters")
    .refine((v) => v === "" || (v.trim() !== "" && v === v.trim() && !/[\u0000-\u001f\u007f]/.test(v)),
      "Must not contain control characters or leading/trailing spaces"),
  max_onu_per_port: inRange(1, 256),
  /* Location dikirim ter-trim: spasi-saja lama tersimpan
     sebagai nilai tak terlihat (putaran 272). */
  location: z.string().max(255, "Maximum 255 characters")
    .refine((v) => !/[\u0000-\u001f\u007f]/.test(v), "Must not contain control characters or line breaks")
    .trim(),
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
  const legacyHost = edit && !isOltHost(edit.host) ? edit.host : null;
  const { register, handleSubmit, getValues, watch, setValue, setError, trigger, formState } = useForm<Form>({
    /* Host warisan persis lolos gerbang IPv4 selama tidak
       berubah; mengubahnya tetap wajib IPv4 sah
       (putaran 272). */
    resolver: (async (values, context, options) => {
      const result = await zodResolver(schema)(values, context, options);
      if (legacyHost && values.host === legacyHost && result.errors.host) {
        const { host: _hostError, ...rest } = result.errors;
        return { values: result.values, errors: rest };
      }
      return result;
    }) as Resolver<Form>,
    mode: "onTouched",
    defaultValues: defaults(edit),
  });
  const vendorBlock = edit && edit.vendor !== "zte"
    ? `Vendor ${edit.vendor} is not supported by the connection test or community detection yet.`
    : undefined;
  const watchedName = watch("name");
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

  /* Pasangan host + port CLI unik di antara OLT aktif (indeks
     uq_olt_host_cliport): duplikat lama terkirim menjadi
     konflik umum sesudah kirim. Daftar OLT terlihat cukup
     untuk menahannya di isian IP; duplikat milik tenant lain
     di luar daftar terlihat tetap dijaga backend dengan pesan
     spesifiknya (putaran 270). */
  const oltList = useQuery({
    queryKey: ["olts"],
    queryFn: () => api<Olt[]>("/api/olts"),
  });
  const watchedHost = watch("host");
  const watchedCliPort = watch("cli_port");
  const hostPortBlock = oltList.isSuccess && isOltHost(watchedHost)
    && /^\d+$/.test(watchedCliPort)
    && (oltList.data ?? []).some((o) => o.id !== edit?.id
      && o.host === watchedHost && o.cli_port === Number(watchedCliPort))
    ? "An OLT with this IP address and CLI port already exists. Change the IP address or CLI port."
    : undefined;

  const nameDup = oltList.isSuccess && watchedName.trim() !== ""
    ? (oltList.data ?? []).find((o) => o.id !== edit?.id && o.name === watchedName.trim())
    : undefined;
  const body = (f: Form) => {
    const out: Record<string, unknown> = {
      name: f.name, cli_protocol: f.cli_protocol,
      cli_port: Number(f.cli_port), snmp_port: Number(f.snmp_port), snmp_version: f.snmp_version,
      max_onu_per_port: Number(f.max_onu_per_port),
      location: f.location || null,
    };
    /* Host warisan tak berubah tidak dikirim: backend hanya
       menilai host bila dikirim (putaran 272). */
    if (!(legacyHost && f.host === legacyHost)) out.host = f.host;
    // Username CLI hanya dikirim bila diisi: daftar OLT kini
    // memaskernya, jadi nilai daftar tidak boleh menjadi isian awal.
    if (f.cli_username.trim()) out.cli_username = f.cli_username.trim();
    // Model menentukan driver per model dan bisa dikoreksi saat
    // edit (backend memvalidasi pasangan vendor/model seperti
    // buat, lalu sinkron ulang dengan driver yang benar).
    // Vendor bukan ZTE: model tak berubah tidak dikirim supaya
    // pasangan vendor/model warisan tidak dinilai ulang menjadi
    // 501 pada simpan field lain (putaran 272).
    if (!(edit && edit.vendor !== "zte" && f.model === edit.model)) out.model = f.model;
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
        json: { host: f.host, vendor: edit?.vendor ?? "zte", model: f.model, snmp_community: f.snmp_community, snmp_port: Number(f.snmp_port), snmp_version: f.snmp_version },
      });
    },
  });

  // Community SNMP: otomatis dibaca dari konfigurasi device lewat
  // CLI (SSH/Telnet) atau diisi manual. Otomatis adalah bawaan saat
  // buat OLT; manual tetap tersedia bila CLI tidak terjangkau atau
  // community device terenkripsi.
  const [communityMode, setCommunityMode] = useState<"auto" | "manual">(edit ? "manual" : "auto");
  /* Nada catatan mengikuti hasil verifikasi: SNMP yang belum
     menjawab adalah peringatan yang menuntut pemeriksaan ACL,
     bukan keberhasilan hijau (putaran 126). */
  const [probeNote, setProbeNote] = useState<{ text: string; warn: boolean } | null>(null);
  const probe = useMutation({
    mutationFn: () => {
      const f = getValues();
      return api<{ community: string; community_rw: string | null; created: boolean; verified: boolean; verified_rw: boolean | null }>("/api/olts/probe-snmp-community", {
        method: "POST",
        json: {
          host: f.host, vendor: edit?.vendor ?? "zte", model: f.model,
          cli_protocol: f.cli_protocol, cli_port: Number(f.cli_port),
          cli_username: f.cli_username, cli_password: f.cli_password,
          snmp_port: Number(f.snmp_port), snmp_version: f.snmp_version,
        },
      });
    },
    onSuccess: (r) => {
      /* Hasil deteksi baru membatalkan hasil cek koneksi lama:
         community yang dicek sudah berganti. */
      test.reset();
      setValue("snmp_community", r.community, { shouldValidate: true, shouldDirty: true });
      if (r.community_rw) {
        setValue("snmp_community_rw", r.community_rw, { shouldValidate: true, shouldDirty: true });
      }
      setProbeNote({
        warn: !r.verified || r.verified_rw === false,
        text: r.created
          ? (r.verified
            ? "No community existed on the device, so one was created automatically and SNMP is responding."
            : "A community was created automatically on the device, but SNMP is not responding yet; check the device SNMP ACL.")
          : (!r.verified
            ? "The community was read from the device, but SNMP is not responding yet; check the device SNMP ACL."
            : (r.community_rw
              ? (r.verified_rw === false
                ? "The read community was read and SNMP is responding; the write community was read but has not been verified as responding yet."
                : "The read and write communities were read from the device and SNMP is responding for both.")
              : "The read community was read from the device and SNMP is responding.")),
      });
    },
  });

  /* Galat simpan dan hasil cek/deteksi lama dibersihkan saat
     isian yang dinilainya berubah: hasil "SNMP menjawab" untuk
     alamat atau kredensial lama tidak boleh tetap tampil sesudah
     operator mengganti alamatnya, dan galat simpan di kaki drawer
     tidak menilai nilai yang baru dikoreksi (putaran 128). */
  const saveRef = useRef(save);
  saveRef.current = save;
  const testRef = useRef(test);
  testRef.current = test;
  const probeRef = useRef(probe);
  probeRef.current = probe;
  useEffect(() => {
    const sub = watch((_v, { name }) => {
      if (saveRef.current.isError) saveRef.current.reset();
      if (name === "host" || name === "snmp_community" || name === "snmp_port" || name === "snmp_version") {
        testRef.current.reset();
      }
      if (name === "host" || name === "model" || name === "cli_protocol" || name === "cli_port"
        || name === "cli_username" || name === "cli_password" || name === "snmp_port" || name === "snmp_version") {
        probeRef.current.reset();
        setProbeNote(null);
      }
    });
    return () => sub.unsubscribe();
  }, [watch]);

  /* Isian galat manual (setError) tidak punya ref RHF untuk isian
     password kustom, jadi fokus RHF tidak sampai ke sana: fokuskan
     isian pertama di dalam pembungkus yang ditandai galat oleh Field
     (data-field-invalid), urutan DOM sama dengan urutan isian. */
  const focusFirstInvalid = () => {
    requestAnimationFrame(() => {
      document.querySelector<HTMLElement>('[data-field-invalid="true"] input, [data-field-invalid="true"] select')?.focus();
    });
  };

  return (
    <Drawer
      title={edit ? `Edit ${edit.name}` : "Add OLT"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={(edit ? !formState.isDirty : false) || !!hostPortBlock}
      disabledReason={hostPortBlock}
      onSubmit={handleSubmit(async (f) => {
        // Secret wajib saat create (backend min 1), opsional saat edit
        // (kosong = kredensial lama dipertahankan) — Zod tidak tahu mode edit.
        if (!edit && !f.cli_username.trim()) {
          setError("cli_username", { message: "Required" }); focusFirstInvalid(); return;
        }
        if (!edit && !f.cli_password) {
          setError("cli_password", { message: "Required" }); focusFirstInvalid(); return;
        }
        if (!edit && communityMode === "auto" && !f.snmp_community) {
          // Simpan dalam mode otomatis: deteksi dulu dari device,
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
          setError("snmp_community", { message: "Required" }); focusFirstInvalid(); return;
        }
        save.mutate(f);
      })}
      busy={save.isPending || probe.isPending}
      error={save.error?.message}
    >
      <Field label="Name" required error={formState.errors.name?.message}
             hint={nameDup ? `Another OLT already uses this name (${nameDup.host}). Names can repeat; the host tells them apart.` : undefined}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} placeholder="Example: WNG" {...register("name")} />
      </Field>
      <Field label="Location" error={formState.errors.location?.message}>
        <input className={input} autoComplete="off" placeholder="Example: Wonogiri" {...register("location")} />
      </Field>
      <Field label="IP Address" required error={formState.errors.host?.message ?? hostPortBlock}
             hint={legacyHost && watchedHost === legacyHost ? "This saved host is not an IPv4 address. It stays unchanged unless you replace it with a valid IPv4 address." : undefined}>
        <input className={monoInput} autoComplete="off" spellCheck={false} inputMode="decimal" placeholder="Example: 192.168.1.2" {...register("host")} />
      </Field>
      {/* Enam isian berpasangan dua kolom: Port CLI tidak lagi sendirian
          separuh lebar dengan sel kosong di sebelahnya. */}
      <div className={formGrid2}>
        <Field label="OLT Type" required error={formState.errors.model?.message}
               hint={vendorBlock ?? (edit ? "Changing the type resyncs the OLT with the new model driver." : undefined)}>
          {/* Pilihan, bukan ketik bebas: model menentukan driver di
              backend, salah ketik ("c300") menolak OLT sebagai belum
              didukung. Model bisa dikoreksi saat edit dan backend
              memvalidasinya, jadi petunjuknya menyatakan akibatnya,
              bukan menyatakan terkunci (putaran 124). */}
          <select className={input} disabled={!!vendorBlock} {...register("model")}>
            {/* Model tersimpan di luar dua pilihan (baris lama
                sebelum kanonisasi backend, mis. "ZXA10 C320")
                tetap tampil sebagai opsi cadangan: tanpa ini
                select mengaku ZTE C320 padahal model lama itu
                yang terkirim saat simpan (putaran 258). */}
            {watch("model") && !["C320", "C300"].includes(watch("model")) && (
              <option value={watch("model")}>{watch("model")} (saved)</option>
            )}
            <option value="C320">ZTE C320</option>
            <option value="C300">ZTE C300</option>
          </select>
        </Field>
        <Field label="Max ONUs per Port" required error={formState.errors.max_onu_per_port?.message}>
          <input className={monoInput} type="number" min={1} max={256} inputMode="numeric" {...register("max_onu_per_port")} />
        </Field>
        <Field label="CLI Protocol">
          <select className={input} {...register("cli_protocol")}>
            <option value="ssh">SSH</option>
            <option value="telnet">Telnet</option>
          </select>
        </Field>
        <Field label="CLI Port" required error={formState.errors.cli_port?.message}>
          <input className={monoInput} type="number" min={1} max={65535} inputMode="numeric" {...register("cli_port")} />
        </Field>
        <Field label="SNMP Port" required error={formState.errors.snmp_port?.message}>
          <input className={monoInput} type="number" min={1} max={65535} inputMode="numeric" {...register("snmp_port")} />
        </Field>
        <Field label="SNMP Version">
          <select className={input} {...register("snmp_version")}>
            <option value="2c">v2c</option>
            <option value="1">v1</option>
          </select>
        </Field>
      </div>
      {watch("cli_protocol") === "telnet" && (
        /* Help warn bersama (ModalShell), bukan salinan tangan pola
           ikon + teks peringatan yang sama. */
        <div className="mb-3.5">
          <Help warn>Telnet sends CLI credentials without encryption (plaintext). Use it only
          on a trusted local network; use SSH when possible.</Help>
        </div>
      )}
      <Field label={edit ? "CLI Username (leave empty to keep unchanged)" : "CLI Username"} required={!edit} error={formState.errors.cli_username?.message}>
        {/* Mono seperti isian username Users: ID masuk CLI
            adalah kode, sans lama membuatnya terbaca kata
            (putaran 152). */}
        <input className={monoInput} autoComplete="off" spellCheck={false} placeholder={edit ? "Saved, not shown" : "Example: admin"} {...register("cli_username")} />
      </Field>
      {/* shouldDirty wajib pada setValue password: tanpa itu RHF tidak
          menandai form kotor, Simpan tetap mati dan guard buang perubahan
          tidak menyala walau password baru sudah diketik. */}
      <Field label={edit ? "CLI Password (leave empty to keep unchanged)" : "CLI Password"}
             required={!edit} error={formState.errors.cli_password?.message}>
        <PasswordInput label="CLI Password" value={watch("cli_password") ?? ""}
                       onChange={(v) => setValue("cli_password", v, { shouldValidate: true, shouldDirty: true })} />
      </Field>
      <div className="mb-3.5">
        <p className={`mb-1.5 ${titleSm}`}>SNMP Community</p>
        <SegmentedControl
          label="How to enter the SNMP community"
          value={communityMode}
          onChange={(m) => { setCommunityMode(m); setProbeNote(null); probe.reset(); }}
          /* Label segmen pendek: "Otomatis dari device" nowrap
             meluber dari separuh segmen di ponsel kecil; penjelasan
             lengkapnya paragraf di bawah kontrol ini. */
          options={[
            { value: "auto", label: "Automatic" },
            { value: "manual", label: "Manual" },
          ]}
        />
        {communityMode === "auto" && (
          /* mt-1.5: penjelasan di bawah kontrolnya setoken nota
             di bawah kontrol putaran 173/174; mt-2 lama lolos
             sapuan putaran 174 karena marginnya di pembungkus
             dan text-sm di anaknya (putaran 176). */
          <div className="mt-1.5">
            <p className={mutedText}>
              The community is read from the device configuration over the {watch("cli_protocol") === "telnet" ? "Telnet" : "SSH"} CLI; if none exists yet, one is created automatically on the device.
              {edit
                ? " Enter the CLI password above, then press Detect to read it again; Save does not detect again."
                : " Detection runs when you Save, or now:"}
            </p>
            <div className={`mt-2 ${wrapCenterRow}`}>
              {/* Terhalang, bukan mati diam: klik dengan isian kurang
                  menandai isian yang kurang sebagai galat dan
                  memindahkan fokus ke isian pertama yang kurang
                  (pola Baca dari OLT Speed Profile); petunjuk di
                  bawah tetap tampil sebelum klik pertama. */}
              <Button blocked={!!vendorBlock || !isOltHost(watch("host")) || !watch("cli_username") || !watch("cli_password")}
                      aria-describedby={!probe.isPending && (!watch("host") || !watch("cli_username") || !watch("cli_password")) ? "olt-probe-hint" : undefined}
                      disabled={probe.isPending} busy={probe.isPending}
                      onClick={async () => {
                        const f = getValues();
                        if (vendorBlock) { setProbeNote({ text: vendorBlock, warn: true }); return; }
                        if (!isOltHost(f.host)) { setError("host", { message: "Detection needs a valid IPv4 address; this saved host is not IPv4." }); focusFirstInvalid(); return; }
                        const missing = [
                          !f.host.trim() ? "host" : null,
                          !f.cli_username.trim() ? "cli_username" : null,
                          /* Password spasi-saja lolos min_length
                             skema probe lalu gagal login CLI
                             dengan sebab menyesatkan (putaran 270). */
                          !f.cli_password.trim() ? "cli_password" : null,
                        ].filter((k): k is "host" | "cli_username" | "cli_password" => k !== null);
                        if (missing.length > 0) {
                          missing.forEach((k) => setError(k, { message: "Required for detection" }));
                          focusFirstInvalid();
                          return;
                        }
                        /* Nilai terisi tetapi tidak sah (host bukan
                           unicast, port di luar rentang, username
                           ber-spasi) dinilai skema dulu: deteksi lama
                           mengirimnya apa adanya menjadi galat 422
                           umum yang tidak menunjuk isiannya
                           (putaran 266). */
                        if (!(await trigger(["host", "cli_port", "snmp_port", "cli_username", "model"]))) {
                          focusFirstInvalid();
                          return;
                        }
                        probe.mutate();
                      }}>
                {probe.isPending ? "Detecting…" : "Detect from device"}
              </Button>
              {probeNote && <span className={`text-sm ${probeNote.warn ? "font-semibold text-warn" : "text-up"}`} role={probeNote.warn ? "alert" : "status"}>{probeNote.text}</span>}
            </div>
            {/* Tombol Deteksi terhalang tanpa sebab terbaca macet:
                sebutkan isian yang masih kurang, sama seperti
                petunjuk Cek koneksi di bawah. */}
            {/* Petunjuk sebab tombol terhalang: mt-1.5 setoken
                petunjuk Field (putaran 173). */}
            {!probe.isPending && (!watch("host") || !watch("cli_username") || !watch("cli_password")) && (
              /* Ber-id dan ditunjuk tombol Deteksi (putaran 204,
                 pola petunjuk port forward putaran 203): paragraf
                 lepas tidak terhubung ke tombol yang mati
                 karenanya bagi pembaca layar. */
              <p id="olt-probe-hint" className={`mt-1.5 ${mutedTextXs}`}>Enter the IP address, CLI username, and CLI password to detect.</p>
            )}
            {/* Galat Deteksi di bawah tombolnya: mt-1.5 setoken
                petunjuk sebab terhalang tepat di atasnya
                (putaran 174). */}
            {probe.isError && (
              <p className={`mt-1.5 ${errorText}`} role="alert">{probe.error.message} Check the IP address and CLI credentials, or switch to Manual.</p>
            )}
          </div>
        )}
      </div>
      {/* Mode otomatis: isian ini menampung hasil deteksi, bukan isian
          wajib manual. Bintang wajib dan label "(hasil deteksi)"
          mengikuti mode supaya operator tidak disuruh mengisi manual
          padahal deteksi berjalan saat Simpan (tangkapan putaran 58).
          Sesudah deteksi operator tetap boleh mengoreksi nilainya. */}
      <Field label={edit ? "SNMP Community (read) (leave empty to keep)" : communityMode === "auto" ? "SNMP Community (read) (detection result)" : "SNMP Community (read)"}
             required={!edit && communityMode === "manual"} error={formState.errors.snmp_community?.message}>
        <PasswordInput label="SNMP Community (read)" value={watch("snmp_community") ?? ""}
                       placeholder={communityMode === "auto" ? (edit ? "Filled in after Detect" : "Filled in on Save or Detect") : undefined}
                       onChange={(v) => setValue("snmp_community", v, { shouldValidate: true, shouldDirty: true })} />
      </Field>
      <Field label={edit ? "SNMP Community (write) (leave empty to keep)" : "SNMP Community (write)"}
             error={formState.errors.snmp_community_rw?.message}>
        <PasswordInput label="SNMP Community (write)" value={watch("snmp_community_rw") ?? ""}
                       placeholder={communityMode === "auto" ? (edit ? "Filled in after Detect" : "Filled in on Save or Detect") : undefined}
                       onChange={(v) => setValue("snmp_community_rw", v, { shouldValidate: true, shouldDirty: true })} />
      </Field>
      {/* Pemilik utama hanya ditampilkan sebagai teks statis, bukan field yang
          bisa diedit. Akses OLT per user diatur Superadmin di
          Settings > User Management (checklist OLT), satu tempat untuk olt_access. */}
      <div className="mb-3.5">
        {/* Label mengikuti gaya label Field (13px semibold tinta, jarak
            6px ke nilai), sama dengan label isian lain di dialog ini. */}
        <p className={`mb-1.5 ${titleSm}`}>Primary Owner</p>
        {/* orDashSr setoken sel Pemilik tabel halaman ini: nama kosong
            tampil strip bersalinan sr-only, bukan baris kosong di
            bawah labelnya (putaran 218). */}
        <p className="text-sm text-ink">{orDashSr(edit ? edit.owner_name : me.full_name, "owner not recorded yet")}</p>
        {/* Vendor tersimpan tampil apa adanya: baris cdata lama
            terbaca ZTE dari label modelnya (putaran 272). */}
        <p className={`mb-1.5 mt-3 ${titleSm}`}>Vendor</p>
        <p className="text-sm text-ink">{edit ? edit.vendor : "zte"}</p>
      </div>
      {/* Aktif sebagai isian terakhir seperti drawer ONU Types dan
          Speed Profile, bukan urutan ketiga sesudah Lokasi. */}
      {edit && (
        <CheckField label="Active (sync running)">
          <input type="checkbox" className={checkboxClass} {...register("is_active")} />
        </CheckField>
      )}
      <div className={wrapCenterRow}>
        {/* Terhalang, bukan mati diam: klik tanpa community menandai
            isian community dengan sebabnya (pola Deteksi di atas). */}
        <Button blocked={!!vendorBlock || !isOltHost(watch("host")) || !watch("snmp_community")} aria-describedby={!watch("snmp_community") ? "olt-test-hint" : undefined} disabled={test.isPending} busy={test.isPending}
                onClick={async () => {
                  if (vendorBlock) { setError("model", { message: vendorBlock }); focusFirstInvalid(); return; }
                  if (!isOltHost(getValues("host"))) { setError("host", { message: "The connection test needs a valid IPv4 address; this saved host is not IPv4." }); focusFirstInvalid(); return; }
                  /* Community spasi-saja/berkontrol ditolak
                     clean_community backend: nilai di skema
                     dinilai dulu supaya galatnya di isian,
                     bukan 422 umum (putaran 270). */
                  if (!getValues("snmp_community").trim()) {
                    setError("snmp_community", { message: communityMode === "auto" ? "Detect the community first to check the connection." : "Enter the SNMP community (read) to check the connection." });
                    focusFirstInvalid();
                    return;
                  }
                  if (!(await trigger(["snmp_community"]))) {
                    focusFirstInvalid();
                    return;
                  }
                  /* Host/port tidak sah dinilai skema dulu seperti
                     Deteksi: cek koneksi lama mengirim Number(port)
                     apa adanya (port kosong menjadi 0) menjadi
                     galat umum (putaran 266). */
                  if (!(await trigger(["host", "snmp_port", "model"]))) {
                    focusFirstInvalid();
                    return;
                  }
                  test.mutate();
                }}>
          {test.isPending ? "Checking…" : "Check connection"}
        </Button>
        {!watch("snmp_community") && (
          <span id="olt-test-hint" className={mutedTextXs}>{communityMode === "auto" ? "Detect the community first to check the connection" : "Enter the SNMP community (read) to check the connection"}</span>
        )}
        {test.data && (
          <span className={`text-sm ${test.data.success ? "text-up" : "text-down"}`} role={test.data.success ? "status" : "alert"}>{test.data.message}</span>
        )}
        {test.isError && <span className={errorText} role="alert">{test.error.message}</span>}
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
      title={`Delete ${olt.name}?`}
      body={needsName
        ? `${nf.format(olt.onu_count)} ${pluralUnit("ONU", olt.onu_count)} will also be deactivated in the application; the device is not touched.`
        : "The OLT will be deleted from the application; the device is not touched."}
      action="Delete" dirty={needsName && typed !== ""}
      onConfirm={() => del.mutate()}
      onClose={onClose}
      error={del.isError ? del.error.message : undefined}
      busy={del.isPending}
      disabled={needsName && typed !== olt.name}
      disabledReason={needsName && typed !== olt.name ? `Type "${olt.name}" exactly to enable the Delete button.` : undefined}
    >
      {needsName && (
        <div className="mt-4">
          {/* Tombol Hapus mati sampai nama sama persis: sebabnya
              dinyatakan di isian, bukan dibiarkan operator menebak
              kenapa tombolnya tidak bisa diklik. */}
          <Field label="Type the OLT name" required
                 hint={typed === "" ? `Type "${olt.name}" exactly to enable the Delete button.` : undefined}
                 error={typed !== "" && typed !== olt.name ? "The name does not exactly match the OLT name yet." : undefined}>
            {/* Sans setoken isian Nama drawer dan tampilan nama
                OLT di tabel: nama OLT adalah nama sans di semua
                permukaan, mono di sini membuatnya satu-satunya
                isian nama OLT bermono (putaran 154). */}
            <input
              className={input}
              autoFocus={shouldAutoFocus()}
              autoComplete="off"
              value={typed}
              onChange={(e) => { if (del.isError) del.reset(); setTyped(e.target.value); }}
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
    recheckTarget === o.id && recheck.isPending ? "Checking…" : "Check connection";
  /* OLT nonaktif ditolak backend untuk antre job manual
     (get_olt_for_action): tombolnya terhalang beralasan, bukan
     mengirim job yang pasti konflik (putaran 266). */
  const recheckAria = (o: OltRow) => !o.is_active
    ? `Check connection for ${o.name} (OLT is inactive; enable it first)`
    : recheck.isPending && recheckTarget !== o.id
      ? `Check connection for ${o.name} (waiting for another OLT connection check to finish)`
      : `Check connection for ${o.name}`;
  // Lebar persen total 100 seperti tabel lain (audit 2026-12-03): layout
  // auto membuat kolom renggang mengikuti isi terpanjang. Pemilik hanya
  // untuk superadmin, jadi lebar Nama OLT menyesuaikan.
  const columns = [
    { label: "OLT Name", className: isSuper ? "w-[8%] 2xl:w-[7%]" : "w-[10%] xl:w-[9%]" },
    { label: "IP Address", className: isSuper ? "w-[10%] text-right" : "w-[11%] text-right" },
    { label: "Type", className: isSuper ? "hidden w-[8%] xl:table-cell 2xl:w-[7%]" : "hidden w-[10%] xl:table-cell 2xl:w-[9%]" },
    ...(isSuper ? [{ label: "Owner", className: "w-[9%] xl:w-[8%] 2xl:w-[7%]" }] : []),
    /* Connection Status 12/13% tanpa nowrap (putaran 248):
       kepala Inggris "CONNECTION STATUS" butuh ±129px teks +
       28px bantalan sel = ±157px satu baris; nowrap lama hanya
       muat mulai tabel ±1424px (11% = 157px) sehingga di lg
       (kolom tampil berskala ±133px) dan xl (130px) teks
       rata tengahnya meluber melewati bantalan sel ke kepala
       tetangga. Tanpa nowrap kata terpanjangnya CONNECTION
       (±76px + 28px = ±104px) muat satu kata per baris di lg,
       dan 1% tambahan dari Actions memberi ruang napas
       kata itu; di 2xl frasanya kembali satu baris. */
    { label: "Connection Status", className: isSuper ? "w-[12%] text-center" : "w-[13%] text-center" },
    /* ONU online 14/16%: bar + "1883/2056" + "24 LOS" butuh ±168px;
       hitungan 4 digit pada 13% lama meluber keluar sel fixed-layout
       (probe putaran 63). Satu persen diambil dari Aksi; segmen LOS
       tetap bisa turun baris (flex-wrap di sel) pada lebar lg sempit
       alih-alih terpotong. Di 2xl kolom melebar ke 18/19% (ruangnya
       dari Nama dan Aksi, pola penyeimbangan 2xl tabel settings
       lain): hitungan berformat ribuan "1.885/2.061" + bar 36px +
       "31 LOS" butuh ±185px isi, dan pada 14% layar 1600px segmen
       LOS OLT terbesar selalu turun baris sendiri rata kanan
       sehingga tinggi baris antar-OLT tidak seragam (tangkapan
       putaran 134). Di 2xl kini 15/16% (putaran 274): tabel
       ±1356px pada layar 1600px memberi ±203/217px, tetap di
       atas kebutuhan isi ±185px, dan 1%nya membiayai Actions
       2xl 20% di bawah. */
    { label: "ONUs Online", className: isSuper ? "w-[14%] text-right 2xl:w-[15%]" : "w-[16%] text-right 2xl:w-[16%]" },
    /* Temperature 10% mulai xl (putaran 244): kepala "TEMPERATURE"
       11px uppercase ber-tracking butuh ±83px teks + 28px bantalan
       sel = ±111px; 6/7% lama (±76-85px pada tabel 1264-1424px)
       membuat kepala satu kata itu meluber ke kiri menempel kepala
       ONU online dan terpotong (probe clip tangkapan 244). 10%
       memberi ±126-142px sehingga kepala utuh satu baris dengan
       ruang napas ke kepala Sinkron terakhir. Ruangnya dari Tipe
       dan Pemilik superadmin mulai xl (isi keduanya pendek atau
       membungkus), Nama admin mulai xl, dan Aksi (di bawah). Di 2xl
       turun ke 9% (putaran 252): tabel ±1356px memberi ±122px,
       tetap di atas kebutuhan kepala ±111px, dan 1%nya membiayai
       Last Sync satu baris di bawah. */
    { label: "Temperature", className: "hidden w-[10%] text-right whitespace-nowrap xl:table-cell 2xl:w-[9%]" },
    /* Last Sync 13% di 2xl (putaran 252): tanggal PairedTime
       "10 Dec 2026, 01:11" 18 karakter mono butuh ±141px isi +
       28px bantalan sel = ±169px satu baris seperti kolom Time
       Logs dan Last Login Users. 11/12% lama di 2xl (±149-163px
       pada tabel ±1356px) membungkusnya sesudah koma menjadi
       "10 Dec 2026," / "01:11" di desktop 1600px (tangkapan
       sebelum 252) sehingga selnya tiga baris dan tidak sejajar
       tabel tanggal lain. 13% memberi ±176px. Dananya dari
       Temperature 2xl 9% di atas dan Type superadmin 2xl 7%
       (±95px, isi "ZTE C320" ±62px + bantalan tetap muat);
       ONUs Online dan Actions 2xl diseimbangkan lagi pada
       putaran 274 (lihat komentar Actions) tanpa mengubah
       lebar sel ini.
       Di xl ke bawah tanggal tetap membungkus sesudah koma
       secara jujur (PairedTime memang dirancang patah di sana),
       karena 15% yang dibutuhkan tabel ±1200px hanya bisa
       diambil dari ONUs Online sampai bar dan hitungannya ikut
       turun baris. Jumlah 2xl tetap 100% kedua peran. */
    { label: "Last Sync", className: isSuper ? "w-[12%] text-right 2xl:w-[13%]" : "w-[13%] text-right" },
    // Aksi 20% di bawah xl, 18% di xl, 20% di 2xl: tiga
    // tombolnya (Edit, Check connection, Delete) terukur ±270px
    // pada tangkapan sesudah putaran 248, bukan ±210px taksiran
    // putaran 63, sehingga 15% lama di 2xl (±214px) membuat
    // baris aksi nowrap mendorong Edit menimpa Last Sync. 18%
    // 2xl (±244px pada tabel ±1356px layar 1600px) ternyata
    // masih di bawah ±270px sehingga Delete selalu turun baris
    // kedua dan baris tabel meninggi (tangkapan sebelum 274);
    // 20% 2xl (±271px) menampungnya sebaris, dananya dari ONUs
    // Online 2xl −1% (tetap di atas kebutuhan isinya) dan
    // Owner/Tipe 2xl −1% (isi pendek, nama panjang membungkus
    // jujur). Baris aksinya tetap membungkus sebagai penjaga
    // terakhir di xl ke bawah. Tipe dan Temperature tampil
    // mulai xl; di bawah itu ruangnya untuk bar ONU online dan
    // Aksi, nilainya tetap ada di kartu di bawah lg dan di
    // Detail OLT.
    { label: "Actions", className: "w-[20%] text-right xl:w-[18%] 2xl:w-[20%]" },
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
    <Button variant="fiber" data-add-olt onClick={() => setDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add OLT</Button>
  );
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. Pencarian aktif bukan
   * keadaan kosong sungguhan: teks kosong menyatakan tidak ada yang
   * cocok dan tombol judul tetap tampil. */
  const searching = q.trim() !== "";
  const isEmpty = olts.isSuccess && (olts.data ?? []).length === 0 && !searching;
  /* Kosongkan teks isian juga, bukan hanya q hasil debounce
     (putaran 102): satu handler untuk Hapus pencarian di
     toolbar dan di keadaan kosong. Fokus kembali ke isian
     cari karena tombolnya melepas dirinya sendiri. */
  const clearSearch = () => {
    setSearchText(""); setQ("");
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };

  return (
    <>
      {/* Hitungan subjudul bersegmen MetaSegments (putaran 100,
          pola meta VPN): angka mono per segmen dan pemisah tidak
          menggantung saat membungkus di mobile. Tanpa stackBelowSm
          (putaran 166): segmen hitungan ini pendek dan muat
          membungkus sebaris di 390px, penumpukan per segmen lama
          membuat subjudul tiga baris dan mendorong bilah alat
          turun; stackBelowSm tetap untuk segmen bertoken panjang
          (host:port VPN, meta kartu TR-069). */}
      <PageTitle title="OLT Management" icon={<HardDrives size={16} aria-hidden />}
                 meta={olts.isSuccess
                   ? searching
                     ? <><span className="font-mono-num">{nf.format((olts.data ?? []).length)}</span> {pluralUnit("OLT", (olts.data ?? []).length)} {(olts.data ?? []).length === 1 ? "matches" : "match"} the search.</>
                     : <MetaSegments segments={[
                         <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format((olts.data ?? []).length)}</span> {pluralUnit("OLT", (olts.data ?? []).length)} registered</span>,
                         <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(connected)}</span> connected</span>,
                         <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format((olts.data ?? []).length - connected)}</span> not connected</span>,
                       ]} />
                   : "OLTs connected to the application, with their connection status and last sync."}>
        {!isEmpty && addButton}
      </PageTitle>

      {/* gap-y-4 setoken baris bungkus bilah alat rute fokus
          lain: Hapus pencarian yang membungkus ke bawah isian
          cari berjarak 16px, bukan 12px (putaran 226). */}
      <div className={toolbarRowCenter}>
        {/* SearchField bersama (putaran 102): salinan tangan span+ikon
            selebar tetap 288px lama adalah sisa terakhir kelas isian
            cari yang belum mengadopsi komponen bersama berlebar
            maks 384px.
            Nilai tetap searchText berdebounce ke q seperti semula,
            dan pemulihan fokus "Hapus pencarian" di emptyAction
            memakai pemilih input[type=search] yang sama-sama
            dirender SearchField, jadi tidak putus. */}
        {/* Batas search backend /olts/rows 100 karakter: tanpa
            maxLength tempelan panjang menjadi 422 yang mengunci
            daftar di keadaan galat (putaran 272, pola Configured). */}
        <SearchField value={searchText} onChange={setSearchText} maxLength={100}
                     placeholder="Search name, IP, type…" ariaLabel="Search name, IP, type" />
        {/* Reset toolbar saat pencarian aktif dan hasil tidak
            kosong, pola Configured dan Unconfigured (putaran
            122): tanpa ini pencarian hanya bisa dilepas dengan
            menghapus teks isian manual, dan Hapus pencarian di
            keadaan kosong tidak terjangkau selagi hasil ada. */}
        {searching && allRows.length > 0 && (
          <Button variant="quiet" onClick={clearSearch}>Clear search</Button>
        )}
      </div>

      {/* Galat cek koneksi tampil di atas tabel, dekat tombol
          pemicunya di baris OLT: posisi lama di bawah footer
          paginasi membuat kegagalan terbaca jauh dari aksi yang
          gagal dan bisa di luar layar (putaran 122). */}
      {recheck.isError && (
        /* Nama OLT disebut: banner di atas tabel jauh dari baris
           pemicunya, dan tanpa nama kegagalannya tidak menunjuk
           OLT mana yang gagal dicek (putaran 128). */
        <NoticeBanner tone="down" className="mb-6">Connection check for {recheck.variables?.name ?? "OLT"} failed: {recheck.error.message}</NoticeBanner>
      )}

      <TableCard
        caption="OLT List"
        card={(o: OltRow) => (
          <MobileCard key={o.id} onClick={() => navigate(`/olt/${o.id}`)} ariaLabel={`OLT details: ${o.name}`}>
            {/* Kartu sentuhan tidak punya hover: teks terpotong titik-titik
                tidak bisa dipulihkan, jadi nama dan galat membungkus
                dua baris alih-alih truncate satu baris. */}
            {/* Kepala kartu MobileCardHead bersama (putaran 234):
                judul 15px + kapsul status, gap-3 putaran 136. */}
            <MobileCardHead title={o.name}>
              <StatusBadge status={o.status} withLabel />
              {!o.is_active && <ActivePill active={false} />}
            </MobileCardHead>
            {/* Meta kartu memakai MetaSegments bersama (putaran 93):
                bentuk lama menulis pemisah "·" sebagai teks lepas di
                dalam span mono penuh dan host patah di sembarang
                titik, menyimpang dari pola kartu lain (kata sans,
                kode mono per segmen, pemisah aria-hidden). Ritme
                meta pola putaran 92: judul ke meta 8px, antar meta
                4px, leading-relaxed. */}
            <p className={cardMetaFirst}>
              <MetaSegments segments={[
                <span key="host" className={monoNowrap}>{o.host}</span>,
                <span key="model" className="whitespace-nowrap">{vendorLabel(o.vendor)} <span className="font-mono-num">{orDashSr(o.model, "model not read yet")}</span></span>,
              ]} />
            </p>
            <p className={cardMetaNext}>
              <MetaSegments segments={o.status !== "online" ? [
                /* Penyebutnya disebut sr-only (putaran 210): sel
                   desktop halaman ini sudah membawa salinan sr
                   penuhnya, kartu mobile ini hanya "—/N" polos
                   sehingga pembaca layar tidak tahu N itu
                   hitungan apa. */
                <span key="count" className={monoNowrap}>—/{nf.format(o.onu_count)}<span className="sr-only"> {pluralUnit("ONU", o.onu_count)} registered</span></span>,
                <span key="state" className="whitespace-nowrap">status unknown</span>,
              ] : [
                <span key="count" className="whitespace-nowrap"><span className="font-mono-num">{nf.format(o.onu_online)}/{nf.format(o.onu_count)}</span> online</span>,
                /* LOS merah semibold seperti sel ONU online desktop
                   halaman ini: segmen redup polos lama membuat
                   hitungan serat putus terbaca meta biasa di kartu
                   mobile (putaran 164). */
                ...(o.onu_los > 0 ? [<span key="los" className="font-semibold whitespace-nowrap text-down"><span className="font-mono-num">{nf.format(o.onu_los)}</span> LOS</span>] : []),
                ...(o.temperature_c !== null ? [<TempValue key="temp" value={o.temperature_c} />] : []),
              ]} />
            </p>
            {/* Waktu sinkron baris meta sendiri berpasangan absolut +
                relatif (putaran 95): digabung ke baris hitungan, ia
                membuka baris bungkus dengan pemisah yatim dan
                relatifnya tidak terlihat di sentuh. */}
            <p className={cardMetaNext}>
              <MetaSegments segments={[
                /* Kapital seperti label Sinkron baris Daftar OLT
                   Dashboard untuk data yang sama (putaran 140):
                   baris meta ini berdiri sendiri, huruf kecilnya
                   terbaca awal kalimat yang belum selesai. */
                /* Belum pernah sinkron tampil strip bersalinan
                   sr-only "belum tercatat" seperti PairedTime
                   desktop halaman ini (putaran 210): fmtDateTime
                   polos lama menyisakan strip tanpa makna di
                   segmen ini. */
                <span key="sync" className="whitespace-nowrap">Sync {o.last_sync_at ? <span className="font-mono-num">{fmtDateTime(o.last_sync_at)}</span> : dashSr("not recorded yet")}</span>,
                ...(o.last_sync_at ? [<span key="ago" className={monoNowrap}>{fmtAgo(o.last_sync_at)}</span>] : []),
              ]} />
            </p>
            {o.last_error && <p className={`${cardMetaNext} break-words`}>{o.last_error}</p>}
            <div className={cardActions} onClick={(e) => e.stopPropagation()}>
              <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${o.name}`} onClick={() => setDrawer({ edit: o })}>Edit</Button>
              {/* Cek koneksi bersama menonaktifkan tombol semua
                  baris: baris bukan sasaran menyebut sebab
                  tunggunya di nama aksesibel (putaran 204). */}
              <Button size="sm" variant="secondary" className="w-full" blocked={!o.is_active} title={!o.is_active ? "OLT is inactive; enable it first" : undefined} aria-label={recheckAria(o)} onClick={() => { if (!o.is_active) return; setRecheckTarget(o.id); recheck.mutate(o); }} disabled={recheck.isPending} busy={recheck.isPending && recheckTarget === o.id}>{recheckLabel(o)}</Button>
              <Button size="sm" variant="danger" className="col-span-2 w-full" aria-label={`Delete ${o.name}`} onClick={() => setRemove(o)}>Delete</Button>
            </div>
          </MobileCard>
        )}
        query={{ ...olts, data: pageRows }}
        columns={columns}
        empty={searching ? "No OLTs match the search." : "No OLTs registered yet."}
        emptyIcon={searching ? <MagnifyingGlass size={22} aria-hidden /> : <HardDrives size={22} aria-hidden />}
        emptyAction={searching
          ? <Button variant="fiber" onClick={clearSearch}>Clear search</Button>
          : addButton}
        loadingText="Loading OLTs…"
        /* Baris OLT dua baris (PairedTime absolut + relatif) dan
           bertombol aksi sm 40px: skeleton bar 63px + celah 4px
           mencerminkan pitch baris asli 67px (terukur putaran
           156, pola tallRows putaran 114). */
        tallRows
        /* Kepala tabel asli setinggi 59px pada lebar sempit
           karena kepala Sinkron terakhir membungkus dua baris
           (terukur putaran 182: superadmin 59px pada 1024 dan
           1100, satu baris 43px mulai 1130, kembali 59px pada
           1280 dan 1310 saat xl menambah kolom Tipe dan Temperature,
           lalu 43px mulai 1330; admin 59px pada 1024 dan 43px
           mulai 1050). Kepala skeleton bawaan satu baris 43px
           membuat isi melompat 16px saat data tiba di lebar
           itu, jadi cerminnya mengikuti peran dan lebar
           seperti kepala skeleton Port PON/Uplink. */
        skeletonHeadClass={isSuper ? "h-[59px] min-[1130px]:h-[43px] xl:h-[59px] min-[1330px]:h-[43px]" : "h-[59px] min-[1050px]:h-[43px]"}
        /* Kartu mobile terukur 251px (putaran 156, blok aksi
           mt-4 putaran 170): bantalan 42 +
           judul 22 + tiga meta 75 + tiga tombol dua baris 112. */
        skeletonRowClass="h-[63px]"
        cardSkeletonHeight={251}
        row={(o: OltRow) => (
          <Fragment key={o.id}>
          <tr className="cursor-pointer" data-kb-row onClick={() => navigate(`/olt/${o.id}`)}>
            <td className={strongBreak}>
              {/* Area klik diperluas ke bantalan sel (-my/py) seperti tautan
                  nama di tabel TR-069: teks 18px saja terlalu kecil untuk
                  target klik/fokus, baris tidak ikut meninggi. */}
              {/* Nama tinta, cobalt saat hover: pola tautan nama
                  Configured dan Logs (putaran 124), cobalt permanen
                  di deretan nama menghabiskan satu aksen sebagai
                  warna teks massal (putaran 154). */}
              <Link to={`/olt/${o.id}`} className={`-my-2.5 inline-flex min-h-11 items-center py-2.5 text-ink ${hoverTransition} hover:text-brand-text hover:underline motion-reduce:transition-none active:scale-[0.98] lg:min-h-10`} onClick={(e) => e.stopPropagation()}>{o.name}</Link>
            </td>
            <td className={monoRight}>{o.host}</td>
            {/* Model kode mono seperti segmen model kartu mobile
                halaman ini: sans desktop membuat C320/C300 terbaca
                kata, padahal ia kode model device (putaran 148). */}
            <td className="hidden xl:table-cell">{vendorLabel(o.vendor)} <span className="font-mono-num">{orDashSr(o.model, "model not read yet")}</span></td>
            {isSuper && <td className="break-words">{orDashSr(o.owner_name, "owner not recorded yet")}</td>}
            <td className="text-center">
              <StatusBadge status={o.status} withLabel />
              {!o.is_active && <span className="mt-0.5 block"><ActivePill active={false} /></span>}
              {/* Galat terakhir membungkus penuh seperti kartu
                  mobile halaman ini: truncate + title menyembunyikan
                  sebab kegagalan sinkron dari pengguna keyboard dan
                  sentuh pada lebar tablet yang masih memakai tabel,
                  padahal sebab itu alasan baris ini perlu perhatian
                  (putaran 134). */}
              {/* leading-relaxed seperti kembaran kartu mobile-nya:
                  sebab galat ini prosa yang membungkus beberapa
                  baris di kolom 224px, lh bawaan text-xs lama
                  lebih rapat dari prosa meta lain (putaran 172). */}
              {/* mt-0.5 setoken subbaris di bawah pill Users
                  (putaran 160): pill 22px + celah 2px + teks
                  16px = 40px setinggi tombol aksi, jadi galat
                  satu baris tidak meninggikan pitch barisnya
                  2px di atas baris lain; mt-1 lama satu-satunya
                  subbaris pill tabel beritme 4px (putaran 180). */}
              {o.last_error && <span className="mx-auto mt-0.5 block max-w-56 text-xs leading-relaxed break-words text-muted">{o.last_error}</span>}
            </td>
            <td className="text-right">
              {o.status !== "online" ? (
                /* Strip berarti jumlah online belum diketahui, bukan
                   nol: kalimat penuhnya di title seperti sel online
                   di bawahnya menyebut persennya (putaran 93).
                   Salinannya sr-only seperti persen cabang online
                   di bawah dan teks "status belum diketahui" kartu
                   mobile halaman ini: title tidak diumumkan pembaca
                   layar, jadi "—/269" saja terbaca tanpa makna
                   (putaran 206). */
                <span className="font-mono-num text-muted" title={`${nf.format(o.onu_count)} ${pluralUnit("ONU", o.onu_count)} registered, online status unknown`}>—/{nf.format(o.onu_count)}<span className="sr-only"> {pluralUnit("ONU", o.onu_count)} registered, online status unknown</span></span>
              ) : (
                /* flex-wrap: pada lebar lg sempit segmen LOS turun ke
                   baris kedua rata kanan, bukan meluber keluar sel
                   fixed-layout (probe putaran 63: "1883/2056 24 LOS"
                   terpotong). Judul sel menyebut persennya, angka yang
                   tidak muat disebut di sel tanpa memadatkannya. */
                <span className="flex flex-wrap items-center justify-end gap-x-2 gap-y-0.5 font-mono-num"
                      title={`${nf.format(o.onu_online)} of ${nf.format(o.onu_count)} ${pluralUnit("ONU", o.onu_count)} online${o.onu_count > 0 ? ` (${fmt1((o.onu_online / o.onu_count) * 100)}%)` : ""}${o.onu_los > 0 ? ` · ${nf.format(o.onu_los)} LOS` : ""}`}>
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
            {/* Temperature lewat TempValue bersama juga saat belum
                terbaca: cabang null komponen itu tampil strip
                redup yang sama plus salinan sr-only "belum
                terbaca", sedangkan Dash polos lama membuang
                salinan itu (putaran 208). */}
            <td className="hidden text-right xl:table-cell"><TempValue value={o.temperature_c} /></td>
            {/* Waktu berpasangan seperti tabel Log (putaran 95):
                relatif terlihat di bawah absolutnya. */}
            <td className="text-right">
              <PairedTime iso={o.last_sync_at} />
            </td>
            <td className="text-right">
              {/* Tanpa tautan "Detail OLT" terpisah: nama OLT dan klik
                  baris sudah membuka detail yang sama. */}
              {/* Baris aksi OLT boleh membungkus (bukan rowActions
                  nowrap): tiga tombolnya (Edit, Check connection,
                  Delete) butuh ±270px, lebih lebar dari kolom
                  Actions di xl-2xl, sehingga flex nowrap
                  justify-end lama mendorong tombol Edit meluber
                  ke kiri menimpa jam Last Sync (tangkapan sesudah
                  putaran 248). Membungkus menurunkan tombol
                  pertama ke baris kedua rata kanan alih-alih
                  menimpa sel tetangga; lebar 2xl Actions naik
                  15% menjadi 18% dari ONUs Online dan Last Sync
                  supaya di layar lebar ketiganya tetap sebaris. */}
              <div className="flex flex-wrap items-center justify-end gap-x-1 gap-y-2" onClick={(e) => e.stopPropagation()}>
                <Button size="sm" variant="quiet" aria-label={`Edit ${o.name}`} onClick={() => setDrawer({ edit: o })}>Edit</Button>
                <Button size="sm" variant="quiet" blocked={!o.is_active} title={!o.is_active ? "OLT is inactive; enable it first" : undefined} aria-label={recheckAria(o)} onClick={() => { if (!o.is_active) return; setRecheckTarget(o.id); recheck.mutate(o); }} disabled={recheck.isPending} busy={recheck.isPending && recheckTarget === o.id}>
                  {recheckLabel(o)}
                </Button>
                <Button size="sm" variant="dangerQuiet" aria-label={`Delete ${o.name}`} onClick={() => setRemove(o)}>Delete</Button>
              </div>
            </td>
          </tr>
          {/* Progres sinkron otomatis: baris ini hilang sendiri kalau tidak ada yang jalan. */}
          <OltSyncProgressRow oltId={o.id} colSpan={columns.length} />
          </Fragment>
        )}
      />

      {/* Footer hitungan tampil juga untuk satu halaman seperti
          halaman Settings lain: hitungan terbaca tanpa membuka
          PageTitle, Pagination hanya bila lebih dari satu halaman. */}
      {olts.data && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={allRows.length} unit="OLT">
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="OLT list pagination" />}
        </PageFooter>
      )}

      {drawer && <OltDrawer edit={drawer.edit} onClose={() => setDrawer(null)} />}
      {remove && <DeleteDialog olt={remove} onClose={() => setRemove(null)} />}
    </>
  );
}
